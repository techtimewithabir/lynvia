"""Windows audio via PyAudioWPatch (WASAPI): phone mic -> virtual cable /
monitor output; PC output loopback -> phone. Full duplex: both directions
run at the same time on independent streams, converters and locks.

v1.0.2 audit fixes (real test: "sound ashena", mic+speaker together,
"built in connect kno thake"):
1. Mic stream format: v1.0.1 opened every output as 48000 Hz MONO,
   including the stereo CABLE Input endpoint whose WASAPI mix format is
   its own rate/channels. A mono stream on a stereo endpoint can fail
   to open, or land on one channel / silence. Now every stream opens in
   the endpoint's native rate/channels and the phone's 48 kHz mono PCM
   is converted (resample + mono->stereo) properly.
2. Stale enumeration: a PyAudio instance snapshots devices at creation.
   v1.0.1 created it once, so a cable installed while the host ran (or
   endpoints recreated by an Audiosrv restart) NEVER appeared until the
   host restarted — silent "not installed" forever. Now the MMDevices
   registry is compared every second and PyAudio is re-initialised when
   endpoints appear/disappear or a stream dies.
3. Swallowed errors: v1.0.1 overwrote "Could not open ..." with the
   healthy routing text one second later. Errors are now persistent,
   retried with backoff, logged, and shown as an impossible-to-miss
   alert until the stream really opens.
4. Speaker loopback followed the Windows default output even when that
   was CABLE Input (capturing silence / the phone mic itself). The
   loopback source is now always a REAL output device, never a virtual
   cable, and follows default-device changes.
5. Default-device protection: if a virtual cable is the Windows
   default PLAYBACK device, the UI warns loudly and offers a one-click
   fix (lynvia_windefault); the driver setup snapshots and restores
   both defaults around installation. (v1.0.3: a virtual RECORDING
   default — e.g. "Virtual Mic for AudioRelay" — never banners and is
   never auto-changed; it is the user's choice and does not affect PC
   sound. v1.0.2 falsely bannered it while everything worked.)
6. "Test microphone" self-check: a coded test tone is played INTO
   CABLE Input and read back from CABLE Output, proving the whole
   path apps will use. PASS/FAIL in the UI and the log.
7. Every routing decision (device names, formats, errors) is logged to
   %APPDATA%\\Lynvia\\lynvia.log when it changes.

On non-Windows or missing library it reports unavailable instead of
faking. The conversion / routing / tone logic is pure and unit-tested.
"""
import json, math, os, threading, time
from array import array

from lynvia_vmic import (detect_virtual_mic, is_vb_cable_kind,
                         is_virtual_endpoint_name, read_result,
                         registry_endpoints, request_install_elevated,
                         resolve_routing, EXIT_REBOOT)

PHONE_RATE = 48000          # protocol: mic 48 kHz mono, speaker 48 kHz stereo
TEST_TONE_HZ = 1320.0
_AUTO_INSTALL_MIN_GAP = 6 * 3600    # periodic driver-install retry, not nagging
_AUTO_INSTALL_GRACE = 30            # seconds after start before first retry


# ---------------- pure format / conversion logic ----------------

def negotiate_format(device):
    """(rate, channels) to open an endpoint with: its native WASAPI mix
    rate and channel count (capped at stereo; WASAPI shared mode upmixes
    stereo to wider endpoints). Never force 48 kHz mono onto a stereo
    cable endpoint again."""
    device = device or {}
    rate = int(device.get("rate") or PHONE_RATE)
    if rate < 8000 or rate > 192000:
        rate = PHONE_RATE
    channels = int(device.get("channels") or 2)
    channels = max(1, min(2, channels))
    return rate, channels


class _Resampler(object):
    """Streaming linear-interpolation resampler for interleaved int16.
    Keeps phase + tail across calls so 10 ms callbacks don't click."""

    def __init__(self, in_rate, out_rate, channels):
        self.in_rate, self.out_rate, self.channels = in_rate, out_rate, channels
        self._tail = array("h")     # unconsumed input samples (interleaved)
        self._phase = 0.0           # next output frame pos in input frames

    def convert(self, pcm):
        if self.in_rate == self.out_rate:
            return pcm
        data = array("h")
        data.frombytes(pcm[: len(pcm) // 2 * 2])
        buf = self._tail + data
        frames = len(buf) // self.channels
        if frames < 2:
            self._tail = buf
            return b""
        step = float(self.in_rate) / float(self.out_rate)
        out = array("h")
        pos = self._phase
        while pos < frames - 1:
            i = int(pos)
            frac = pos - i
            base = i * self.channels
            for c in range(self.channels):
                a = buf[base + c]
                b = buf[base + self.channels + c]
                out.append(int(a + (b - a) * frac))
            pos += step
        consumed = int(pos)
        self._tail = buf[consumed * self.channels:]
        self._phase = pos - consumed
        return out.tobytes()


class MicConverter(object):
    """Phone mic (48 kHz mono int16) -> one output endpoint's native
    format, exactly frame_count frames per callback."""

    def __init__(self, rate, channels):
        self.rate, self.channels = rate, channels
        self._resampler = _Resampler(PHONE_RATE, rate, 1)
        self._buffer = bytearray()      # converted, endpoint-format bytes
        self._pull_acc = 0.0

    def pull_samples(self, frame_count):
        """Mono 48 kHz samples to pull from the jitter buffer for this
        callback (fractional-accurate so the buffer neither drains nor
        grows over time at 44.1 kHz etc.)."""
        self._pull_acc += frame_count * float(PHONE_RATE) / float(self.rate)
        n = int(self._pull_acc)
        self._pull_acc -= n
        return max(1, n)

    def convert(self, mono_pcm, frame_count):
        mono = self._resampler.convert(mono_pcm)
        if self.channels == 1:
            self._buffer += mono
        else:
            a = array("h"); a.frombytes(mono[: len(mono) // 2 * 2])
            out = array("h", bytes(4 * len(a)))
            for i, v in enumerate(a):
                out[2 * i] = v
                out[2 * i + 1] = v
            self._buffer += out.tobytes()
        need = frame_count * self.channels * 2
        if len(self._buffer) < need:
            self._buffer += b"\x00" * (need - len(self._buffer))
        result = bytes(self._buffer[:need])
        del self._buffer[:need]
        # Cap drift: if the endpoint clock runs slow, drop the oldest
        # excess instead of growing latency without bound.
        cap = need * 8
        if len(self._buffer) > cap:
            del self._buffer[: len(self._buffer) - cap]
        return result


class SpeakerConverter(object):
    """Captured loopback PCM (endpoint rate/channels) -> protocol
    48 kHz stereo int16."""

    def __init__(self, rate, channels):
        self.rate, self.channels = rate, channels
        self._resampler = _Resampler(rate, PHONE_RATE, 2)

    def convert(self, pcm):
        a = array("h"); a.frombytes(pcm[: len(pcm) // 2 * 2])
        if self.channels == 1:
            stereo = array("h", bytes(4 * len(a)))
            for i, v in enumerate(a):
                stereo[2 * i] = v
                stereo[2 * i + 1] = v
        elif self.channels == 2:
            stereo = a
        else:   # >2ch endpoint: take front L/R (never left-only mono)
            frames = len(a) // self.channels
            stereo = array("h", bytes(4 * frames))
            for i in range(frames):
                stereo[2 * i] = a[i * self.channels]
                stereo[2 * i + 1] = a[i * self.channels + 1]
        return self._resampler.convert(stereo.tobytes())


class MicFanout(object):
    """Fan-out of the phone mic PCM to the secondary monitor stream.
    The primary (cable) callback pulls from the host jitter buffer and
    pushes here; the monitor callback consumes independently at its own
    endpoint rate. Independent lock: neither direction stalls the other."""

    def __init__(self, cap_bytes=PHONE_RATE * 2 // 2):
        self._buf = bytearray()
        self._cap = cap_bytes
        self._lock = threading.Lock()

    def push(self, pcm):
        with self._lock:
            self._buf += pcm
            if len(self._buf) > self._cap:
                del self._buf[: len(self._buf) - self._cap]

    def pull(self, nbytes):
        with self._lock:
            out = bytes(self._buf[:nbytes])
            del self._buf[:nbytes]
        if len(out) < nbytes:
            out += b"\x00" * (nbytes - len(out))
        return out

    def clear(self):
        with self._lock:
            del self._buf[:]


# ---------------- pure speaker-source routing ----------------

def _base_name(name):
    return str(name or "").replace(" [Loopback]", "").strip()


def resolve_speaker_source(settings, loopbacks, default_output_name=""):
    """(device|None, status) for PC sound -> phone. The loopback source
    is ALWAYS a real output device: capturing a virtual cable means
    silence (or the phone's own mic fed back), which is how v1.0.1
    behaved when CABLE Input had become the Windows default. A stale
    explicit selection falls back to a real device instead of silence."""
    settings = settings or {}
    loopbacks = list(loopbacks or [])
    real = [d for d in loopbacks
            if not is_virtual_endpoint_name(_base_name(d.get("name")))]
    note = ""
    src = settings.get("speaker_source", "auto")
    if src.startswith("device:"):
        name = src[7:]
        dev = next((d for d in loopbacks if d.get("name") == name), None)
        if dev is not None and dev in real:
            return dev, "Capturing %s" % _base_name(name)
        if dev is not None:
            note = ("Selected source %r is a virtual cable — capturing it "
                    "would send silence/your own mic to the phone. "
                    % _base_name(name))
        else:
            note = "Selected source %r is not present. " % _base_name(name)
    if not real:
        if loopbacks:
            return None, (note + "Only virtual-cable outputs exist — no "
                          "real speaker/headset output to capture PC sound "
                          "from. Connect speakers/headphones.")
        return None, note + "No WASAPI loopback device found"
    default_virtual = bool(default_output_name) and \
        is_virtual_endpoint_name(default_output_name)
    if default_output_name and not default_virtual:
        dev = next((d for d in real
                    if _base_name(d.get("name")) == default_output_name),
                   None)
        if dev is not None:
            return dev, note + "Capturing default output (%s)" % default_output_name
    # Prefer obvious real outputs; enumeration order otherwise.
    def score(d):
        low = _base_name(d.get("name")).lower()
        for i, hint in enumerate(("speakers", "headphones", "headset",
                                  "earbuds", "realtek")):
            if hint in low:
                return i
        return 10 + (5 if "microphone" in low else 0)
    dev = sorted(real, key=score)[0]
    if default_virtual:
        return dev, (note + "WARNING: Windows default playback is the "
                     "virtual cable %r, so PC sound is going into the "
                     "cable instead of your speakers. Capturing %s for "
                     "the phone — press “Fix default device” to restore "
                     "your speakers." % (default_output_name,
                                         _base_name(dev.get("name"))))
    return dev, note + "Capturing %s" % _base_name(dev.get("name"))


# ---------------- re-enumeration decision (pure) ----------------

def _names_match(a, b):
    a, b = str(a or "").lower(), str(b or "").lower()
    return bool(a and b and (a in b or b in a))


def reenumeration_needed(registry_renders, registry_captures,
                         pa_outputs, pa_inputs, stream_dead=False):
    """True when the PyAudio snapshot disagrees with the live MMDevices
    registry (driver installed / Audiosrv restarted / device plugged
    while the host was running) or a stream died. v1.0.1 never
    re-enumerated, so new endpoints were invisible until host restart."""
    if stream_dead:
        return True
    for reg, pa in ((registry_renders, pa_outputs),
                    (registry_captures, pa_inputs)):
        if not reg:
            continue    # registry unavailable: don't churn
        for ep in reg:
            if not any(_names_match(ep.get("name"), d.get("name"))
                       or _names_match(ep.get("desc"), d.get("name"))
                       for d in (pa or [])):
                return True
    return False


# ---------------- microphone self-test tone (pure + mocked I/O) ----------------

def make_test_tone(rate, channels, freq=TEST_TONE_HZ, amplitude=0.35):
    """Coded pattern: silence / tone x3. Returns (pcm, duration_s).
    The on/off pattern lets the analyser distinguish our tone from
    voice/room noise already present on the cable."""
    pattern = [(0.15, False), (0.25, True), (0.15, False),
               (0.25, True), (0.15, False), (0.25, True), (0.15, False)]
    out = array("h")
    phase = 0.0
    for seconds, on in pattern:
        for _ in range(int(rate * seconds)):
            v = int(32767 * amplitude * math.sin(phase)) if on else 0
            phase += 2 * math.pi * freq / rate
            for _c in range(channels):
                out.append(v)
    return out.tobytes(), sum(s for s, _ in pattern)


def _goertzel_amplitude(samples, rate, freq):
    """Amplitude (0..1 full scale) of `freq` in mono int16 samples."""
    if not samples:
        return 0.0
    w = 2 * math.pi * freq / rate
    coeff = 2 * math.cos(w)
    s1 = s2 = 0.0
    for v in samples:
        s0 = v / 32768.0 + coeff * s1 - s2
        s2, s1 = s1, s0
    power = s1 * s1 + s2 * s2 - coeff * s1 * s2
    return 2.0 * math.sqrt(max(0.0, power)) / len(samples)


def analyze_test_capture(pcm, rate, channels, freq=TEST_TONE_HZ):
    """Decide PASS/FAIL from captured CABLE Output PCM. PASS needs the
    coded pattern: several 50 ms windows with strong tone energy AND
    several quiet windows between bursts. Silence, a dead endpoint, or
    unrelated audio all FAIL — honestly."""
    a = array("h"); a.frombytes(pcm[: len(pcm) // 2 * 2])
    frames = len(a) // max(1, channels)
    mono = [sum(a[i * channels + c] for c in range(channels)) / channels
            for i in range(frames)]
    win = max(64, int(rate * 0.05))
    hop = max(32, int(rate * 0.025))
    amps = []
    start = 0
    while start + win <= len(mono):
        amps.append(_goertzel_amplitude(mono[start:start + win], rate, freq))
        start += hop
    if not amps:
        return {"pass": False, "peak": 0.0, "tone_windows": 0,
                "quiet_windows": 0, "reason": "no audio captured"}
    peak = max(amps)
    tone_windows = sum(1 for x in amps if x > max(0.02, peak * 0.5))
    quiet_windows = sum(1 for x in amps if x < peak * 0.25)
    ok = peak > 0.02 and tone_windows >= 4 and quiet_windows >= 3
    if ok:
        reason = "test tone heard on the capture endpoint (peak %.3f)" % peak
    elif peak <= 0.02:
        reason = ("silence on the capture endpoint (peak %.3f) — the "
                  "render->capture cable path is not carrying audio" % peak)
    else:
        reason = ("tone pattern not recognised (peak %.3f, tone windows "
                  "%d, quiet windows %d)" % (peak, tone_windows, quiet_windows))
    return {"pass": ok, "peak": peak, "tone_windows": tone_windows,
            "quiet_windows": quiet_windows, "reason": reason}


def run_tone_loopback_test(render_stream, capture_stream,
                           render_rate, render_channels,
                           capture_rate, capture_channels,
                           freq=TEST_TONE_HZ):
    """Play the coded tone into the cable render endpoint while reading
    the capture endpoint; return analyze_test_capture() result.
    Streams are duck-typed (write(bytes) / read(nbytes)->bytes) so the
    logic is unit-tested with a fake cable."""
    tone, duration = make_test_tone(render_rate, render_channels, freq)
    capture_seconds = duration + 1.0
    target = int(capture_rate * capture_seconds) * capture_channels * 2
    captured = bytearray()
    errors = []

    def reader():
        try:
            while len(captured) < target:
                chunk = capture_stream.read(
                    max(1024, capture_rate // 50 * capture_channels * 2))
                if not chunk:
                    break
                captured.extend(chunk)
        except Exception as e:      # surfaced in the result, not hidden
            errors.append("capture read failed: %s" % e)

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    try:
        step = max(1024, render_rate // 50 * render_channels * 2)
        for i in range(0, len(tone), step):
            render_stream.write(tone[i:i + step])
    except Exception as e:
        errors.append("tone write failed: %s" % e)
    t.join(timeout=capture_seconds + 5)
    result = analyze_test_capture(bytes(captured), capture_rate,
                                  capture_channels, freq)
    result["captured_bytes"] = len(captured)
    if errors:
        result["pass"] = False
        result["reason"] = "; ".join(errors + [result["reason"]])
    return result


# ---------------- alert construction (pure) ----------------

def recording_default_note(status):
    """Quiet info line for the Microphone page (never a banner): a
    virtual recording default is fine and often deliberate."""
    if status.get("default_input_virtual"):
        return ("Recording default is the virtual microphone %s — "
                "that's fine: apps using the Windows default microphone "
                "will hear your phone. Lynvia never changes your "
                "recording default." % (status.get("default_input") or ""))
    return ""


def build_alert(status):
    """Impossible-to-miss alert dict {kind, severity, text, action} or
    None. Priority: playback-default hijack, no VB-CABLE (silence),
    stream error, reboot needed, failed self-test.

    v1.0.3: ONLY a virtual PLAYBACK default banners. A virtual
    recording default (CABLE Output / Virtual Mic for AudioRelay)
    never banners — it does not stop PC sound and may be exactly what
    the user wants (see recording_default_note)."""
    if status.get("default_output_virtual"):
        return {"kind": "default_virtual", "severity": "danger",
                "text": ("Windows default playback device is the virtual "
                         "cable %s. PC sound goes into the cable instead "
                         "of your speakers/headset, so you won't hear "
                         "it. Fix it now — your real playback device "
                         "will be restored; your recording default is "
                         "not touched."
                         % (status.get("default_output") or "")),
                "action": "fix_defaults"}
    if not status.get("vb_cable_found"):
        if status.get("cable_found"):
            text = ("VB-CABLE is not installed — only a %s endpoint was "
                    "found, which does not route unless that app runs. "
                    "Apps cannot hear your phone yet. Install the "
                    "virtual microphone (automatic)."
                    % status.get("vmic_kind"))
        else:
            text = ("Virtual microphone (VB-CABLE) is NOT installed — "
                    "muse.ai/Discord/Zoom cannot hear your phone, and "
                    "with speaker monitor off you will hear nothing on "
                    "the PC either. Install it now (automatic, one click).")
        return {"kind": "no_cable", "severity": "danger", "text": text,
                "action": "install_vmic"}
    if status.get("mic_error"):
        return {"kind": "mic_error", "severity": "danger",
                "text": "Microphone stream problem: %s" % status["mic_error"],
                "action": "check_again"}
    if status.get("vmic_state") == "reboot":
        return {"kind": "reboot", "severity": "warning",
                "text": ("VB-CABLE was installed but its endpoints are "
                         "not visible yet — restart the PC once to "
                         "finalize the driver, then select microphone: "
                         "CABLE Output in your app."),
                "action": "check_again"}
    test = status.get("mic_test") or {}
    if test.get("state") == "fail":
        return {"kind": "test_fail", "severity": "danger",
                "text": ("Microphone self-test FAILED: %s. Apps selecting "
                         "%s will hear silence. Press Check again, or "
                         "restart the PC if the driver was just installed."
                         % (test.get("message", ""),
                            status.get("capture_name") or "CABLE Output")),
                "action": "test_mic"}
    if status.get("speaker_error"):
        return {"kind": "speaker_error", "severity": "warning",
                "text": "Speaker capture problem: %s" % status["speaker_error"],
                "action": "check_again"}
    return None


class AlertGate(object):
    """Banner show/dismiss state (pure, unit-tested; the UI renders
    whatever update() returns).

    - An alert shows until it resolves (update(None) -> None, i.e.
      auto-clears immediately) or the user dismisses it with the X.
    - Dismissal is keyed to the exact alert (kind + text): the same
      alert stays hidden, but a different/new alert shows again.
    - Once an alert has resolved, a later recurrence shows again even
      if it was dismissed before resolving."""

    def __init__(self):
        self._dismissed_key = None
        self._current_key = None

    @staticmethod
    def _key(alert):
        if not alert:
            return None
        return (alert.get("kind", ""), alert.get("text", ""))

    def update(self, alert):
        """Alert to display now, or None (healthy or dismissed)."""
        key = self._key(alert)
        if key is None:
            self._current_key = None
            self._dismissed_key = None    # resolved: recurrence re-shows
            return None
        self._current_key = key
        if key == self._dismissed_key:
            return None
        return alert

    def dismiss(self):
        """User pressed the banner X: hide the current alert."""
        if self._current_key is not None:
            self._dismissed_key = self._current_key

    @property
    def dismissed(self):
        return self._dismissed_key is not None and \
            self._dismissed_key == self._current_key


# ---------------- manager ----------------

class AudioManager:
    def __init__(self, host):
        self.host = host
        self.pa = None
        self.pyaudio = None
        self.mic_stream = None
        self.monitor_stream = None
        self.spk_stream = None
        self._mic_key = None
        self._monitor_key = None
        self._spk_key = None
        self._mic_converter = None
        self._monitor_converter = None
        self._spk_converter = None
        self._fanout = MicFanout()
        self._pa_lock = threading.Lock()
        self._test_running = False
        self._errors = {}               # stream attr -> (message, next_retry, delay)
        self._last_decision = {}
        self._registry_fingerprint = None
        self._last_rebuild_at = 0.0
        self._rebuild_attempts = {}
        self._cable_signature = None
        self._tested_signature = None
        self._started_at = time.time()
        self._cb_error_at = {}
        self.running = False
        if os.name == "nt":
            self._create_pa()
        else:
            host.audio_status["mic_route"] = "Windows audio only (test mode)"
            host.audio_status["speaker_source"] = "Windows audio only (test mode)"

    # ---- PyAudio lifecycle / re-enumeration ----
    def _create_pa(self):
        try:
            import pyaudiowpatch as pyaudio
            self.pyaudio = pyaudio
            self.pa = pyaudio.PyAudio()
            self.host.log("audio engine started (PyAudioWPatch/WASAPI)")
            return True
        except Exception as e:
            self.pa = None
            self.host.log("PyAudioWPatch unavailable: %s" % e)
            self.host.audio_status["mic_route"] = \
                "Audio engine unavailable: %s" % e
            self.host.audio_status["speaker_source"] = "Audio engine unavailable"
            self.host.audio_status["mic_error"] = \
                "Audio engine unavailable: %s" % e
            return False

    def _rebuild_pa(self, reason):
        """Re-initialise PyAudio so endpoints created after host start
        (driver install, Audiosrv restart, Bluetooth reconnect) become
        visible. Caller holds _pa_lock."""
        self.host.log("re-enumerating audio devices (%s)" % reason)
        for attr in ("mic_stream", "monitor_stream", "spk_stream"):
            self._close(attr)
        self._mic_key = self._monitor_key = self._spk_key = None
        self._errors.clear()
        self._fanout.clear()
        if self.pa:
            try:
                self.pa.terminate()
            except Exception as e:
                self.host.log("PyAudio terminate failed: %s" % e)
            self.pa = None
        self._last_rebuild_at = time.time()
        return self._create_pa()

    def _wasapi_index(self):
        for i in range(self.pa.get_host_api_count()):
            info = self.pa.get_host_api_info_by_index(i)
            if "wasapi" in info["name"].lower():
                return i
        return None

    def _log_decision(self, key, message):
        """Log every routing decision — when it changes, not every poll."""
        if self._last_decision.get(key) != message:
            self._last_decision[key] = message
            self.host.log(message)

    def refresh_devices(self):
        st = self.host.audio_status
        if not self.pa:
            return st
        outputs, inputs, loopbacks = [], [], []
        default_out = default_in = None
        try:
            wasapi = self._wasapi_index()
            if wasapi is not None:
                api = self.pa.get_host_api_info_by_index(wasapi)
                # WASAPI defaults specifically. v1.0.1 used
                # get_default_output_device_info() = PortAudio's global
                # (MME) default, whose index/name do not match the
                # WASAPI list — monitor/default logic silently misfired.
                default_out = api.get("defaultOutputDevice")
                default_in = api.get("defaultInputDevice")
            for i in range(self.pa.get_device_count()):
                d = self.pa.get_device_info_by_index(i)
                if wasapi is not None and d["hostApi"] != wasapi:
                    continue
                if d.get("isLoopbackDevice"):
                    loopbacks.append({"index": i, "name": d["name"],
                                      "rate": int(d["defaultSampleRate"]),
                                      "channels": int(d["maxInputChannels"])})
                elif d["maxOutputChannels"] > 0:
                    outputs.append({"index": i, "name": d["name"],
                                    "rate": int(d["defaultSampleRate"]),
                                    "channels": int(d["maxOutputChannels"])})
                if not d.get("isLoopbackDevice") and d["maxInputChannels"] > 0:
                    inputs.append({"index": i, "name": d["name"],
                                   "rate": int(d["defaultSampleRate"]),
                                   "channels": int(d["maxInputChannels"])})
        except Exception as e:
            self.host.log("device enumeration failed: %s" % e)
        st["outputs"], st["inputs"], st["loopbacks"] = outputs, inputs, loopbacks
        out_dev = next((o for o in outputs if o["index"] == default_out), None)
        in_dev = next((o for o in inputs if o["index"] == default_in), None)
        st["default_output"] = out_dev["name"] if out_dev else ""
        st["default_input"] = in_dev["name"] if in_dev else ""
        st["default_output_virtual"] = bool(out_dev) and \
            is_virtual_endpoint_name(out_dev["name"])
        st["default_input_virtual"] = bool(in_dev) and \
            is_virtual_endpoint_name(in_dev["name"])
        self._log_decision(
            "defaults",
            "Windows defaults: playback=%r%s recording=%r%s"
            % (st["default_output"] or "unknown",
               " (VIRTUAL CABLE - must fix)" if st["default_output_virtual"] else "",
               st["default_input"] or "unknown",
               " (VIRTUAL CABLE - must fix)" if st["default_input_virtual"] else ""))
        cable = detect_virtual_mic(outputs, inputs)
        st["cable_found"] = bool(cable)
        st["vb_cable_found"] = bool(cable and cable.get("is_vb_cable"))
        st["cable_name"] = cable["render_name"] if cable else ""
        st["capture_name"] = cable["capture_name"] if cable else ""
        st["vmic_kind"] = cable["kind"] if cable else ""
        self._log_decision(
            "devices",
            "audio devices: outputs=%s inputs=%s loopbacks=%s cable=%s"
            % ([o["name"] for o in outputs], [o["name"] for o in inputs],
               [o["name"] for o in loopbacks],
               ("%s (%s) -> %s" % (cable["render_name"], cable["kind"],
                                   cable["capture_name"])) if cable else "NONE"))
        # Driver-setup state persisted by the helper (installer or in-app):
        # reboot-needed / offline must be visible, not silent.
        result = read_result(os.path.join(self.host.data_dir,
                                          "vmic_install_result.json"))
        if result and not st["vb_cable_found"]:
            st["vmic_state"] = "reboot" if result.get("code") == EXIT_REBOOT \
                else "install_failed"
        elif st["vb_cable_found"]:
            st["vmic_state"] = "installed"
        else:
            st["vmic_state"] = "missing"
        return st

    def _default_output_device(self):
        st = self.host.audio_status
        return next((o for o in st["outputs"]
                     if o["name"] == st.get("default_output")), None)

    # ---- stream plumbing ----
    def _close(self, which):
        stream = getattr(self, which)
        if stream:
            try:
                stream.stop_stream()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
            setattr(self, which, None)

    def _stream_dead(self, which):
        stream = getattr(self, which)
        if stream is None:
            return False
        try:
            return not stream.is_active()
        except Exception:
            return True

    def _cb_error(self, key, exc):
        now = time.time()
        if now - self._cb_error_at.get(key, 0) > 5:
            self._cb_error_at[key] = now
            self.host.log("%s callback failed: %s" % (key, exc))

    def _mic_callback(self, in_data, frame_count, time_info, status):
        try:
            conv = self._mic_converter
            pcm = self.host.pull_mic_pcm(conv.pull_samples(frame_count) * 2)
            self._fanout.push(pcm)      # monitor consumes independently
            return (conv.convert(pcm, frame_count), self.pyaudio.paContinue)
        except Exception as e:
            self._cb_error("mic", e)
            ch = self._mic_converter.channels if self._mic_converter else 2
            return (b"\x00" * frame_count * ch * 2, self.pyaudio.paContinue)

    def _monitor_callback(self, in_data, frame_count, time_info, status):
        try:
            conv = self._monitor_converter
            n = conv.pull_samples(frame_count) * 2
            if self.mic_stream is not None:
                pcm = self._fanout.pull(n)
            else:
                # Primary (cable) stream is down: monitor must still
                # work for the user who explicitly opted in.
                pcm = self.host.pull_mic_pcm(n)
            return (conv.convert(pcm, frame_count), self.pyaudio.paContinue)
        except Exception as e:
            self._cb_error("monitor", e)
            ch = self._monitor_converter.channels \
                if self._monitor_converter else 2
            return (b"\x00" * frame_count * ch * 2, self.pyaudio.paContinue)

    def _spk_callback(self, in_data, frame_count, time_info, status):
        try:
            pcm = self._spk_converter.convert(in_data)
            if pcm:
                self.host.send_speaker_pcm(pcm)
        except Exception as e:
            self._cb_error("speaker", e)
        return (None, self.pyaudio.paContinue)

    def _open_output(self, attr, key_attr, item, callback, converter_attr):
        """Open/reopen one mic playback stream in the endpoint's native
        format. Persistent error + backoff on failure (never overwritten
        by healthy text, never hammered every second)."""
        st = self.host.audio_status
        dev = item[0] if item else None
        role = item[1] if item else ""
        rate, channels = negotiate_format(dev) if dev else (PHONE_RATE, 2)
        key = (dev["index"], dev["name"], rate, channels, role) if dev else None
        if key == getattr(self, key_attr) and not self._stream_dead(attr):
            return
        if key != getattr(self, key_attr):
            self._close(attr)
            setattr(self, key_attr, key)
            self._errors.pop(attr, None)
        if not dev:
            return
        err = self._errors.get(attr)
        if err and time.time() < err[1]:
            return                      # backing off; error stays visible
        self._close(attr)               # dead stream being reopened
        setattr(self, converter_attr, MicConverter(rate, channels))
        try:
            stream = self.pa.open(
                format=self.pyaudio.paInt16, channels=channels, rate=rate,
                output=True, output_device_index=dev["index"],
                frames_per_buffer=max(64, rate // 100),
                stream_callback=callback)
            stream.start_stream()
            setattr(self, attr, stream)
            self._errors.pop(attr, None)
            msg = ("mic playback (%s) -> %s [%d Hz, %d ch, WASAPI shared]"
                   % (role, dev["name"], rate, channels))
            self.host.log(msg)
            if attr == "mic_stream":
                st["mic_stream"] = msg
                st["mic_error"] = ""
        except Exception as e:
            delay = min(10.0, (err[2] * 2) if err else 1.0)
            message = ("Could not open %s at %d Hz/%d ch: %s "
                       "(retrying every %ds)" % (dev["name"], rate, channels,
                                                 e, int(delay)))
            self._errors[attr] = (message, time.time() + delay, delay)
            self.host.log(message)
            if attr == "mic_stream":
                st["mic_error"] = message
                st["mic_stream"] = ""

    def _sync_streams(self):
        st = self.refresh_devices()
        # --- re-enumeration: registry vs PyAudio snapshot ---
        renders, captures = registry_endpoints()
        fingerprint = (tuple(sorted(e["name"] for e in renders)),
                       tuple(sorted(e["name"] for e in captures)))
        dead = any(self._stream_dead(a) for a in
                   ("mic_stream", "monitor_stream", "spk_stream"))
        registry_changed = self._registry_fingerprint is not None and \
            fingerprint != self._registry_fingerprint
        mismatch = reenumeration_needed(renders, captures, st["outputs"],
                                        st["inputs"], stream_dead=dead)
        self._registry_fingerprint = fingerprint
        if registry_changed or mismatch:
            attempts = self._rebuild_attempts.get(fingerprint, 0)
            if time.time() - self._last_rebuild_at >= 5 and attempts < 3:
                self._rebuild_attempts = {fingerprint: attempts + 1}
                reason = ("endpoints changed in registry" if registry_changed
                          else "stream died" if dead else
                          "registry/PyAudio device mismatch")
                if self._rebuild_pa(reason):
                    st = self.refresh_devices()
                    self._registry_fingerprint = fingerprint
        # --- mic playback (primary cable/device + optional monitor) ---
        r = resolve_routing(self.host.settings, st["outputs"],
                            st.get("inputs"), self._default_output_device())
        st["mic_mode"] = r["mode"]
        st["monitor_on"] = any(role == "monitor" for _, role in r["targets"])
        self._log_decision("mic_route", "mic routing: mode=%s targets=%s :: %s"
                           % (r["mode"],
                              [(d["name"], role) for d, role in r["targets"]],
                              r["status"]))
        primary = r["targets"][0] if r["targets"] else None
        secondary = r["targets"][1] if len(r["targets"]) > 1 else None
        self._open_output("mic_stream", "_mic_key", primary,
                          self._mic_callback, "_mic_converter")
        self._open_output("monitor_stream", "_monitor_key", secondary,
                          self._monitor_callback, "_monitor_converter")
        if primary is None:
            st["mic_stream"] = ""
            st["mic_error"] = ""        # alert covers no-cable/off state
        st["mic_route"] = r["status"]
        if st.get("mic_error"):
            st["mic_route"] = r["status"] + " | ERROR: " + st["mic_error"]
        # --- speaker loopback (real output only, full duplex) ---
        want = bool(self.host.session and self.host.state["speaker"])
        dev2, text2 = resolve_speaker_source(
            self.host.settings, st["loopbacks"], st.get("default_output", ""))
        self._log_decision("speaker_source",
                           "speaker routing: %s (want=%s)" % (text2, want))
        st["speaker_source"] = text2 if want else \
            ("Ready — starts when a phone connects (%s)" % text2)
        rate2, channels2 = negotiate_format(dev2) if dev2 else (PHONE_RATE, 2)
        # Loopback capture opens at the endpoint mix format; channels
        # from the loopback device (may exceed 2: converter downmixes).
        if dev2:
            channels2 = max(1, int(dev2.get("channels") or 2))
        key2 = (dev2["index"], dev2["name"], rate2, channels2) \
            if (dev2 and want) else None
        if key2 != self._spk_key or (key2 and self._stream_dead("spk_stream")):
            if key2 != self._spk_key:
                self._close("spk_stream")
                self._spk_key = key2
                self._errors.pop("spk_stream", None)
            if dev2 and want:
                err = self._errors.get("spk_stream")
                if not err or time.time() >= err[1]:
                    self._close("spk_stream")   # dead stream being reopened
                    self._spk_converter = SpeakerConverter(rate2, channels2)
                    try:
                        self.spk_stream = self.pa.open(
                            format=self.pyaudio.paInt16, channels=channels2,
                            rate=rate2, input=True,
                            input_device_index=dev2["index"],
                            frames_per_buffer=max(64, rate2 // 100),
                            stream_callback=self._spk_callback)
                        self.spk_stream.start_stream()
                        self._errors.pop("spk_stream", None)
                        st["speaker_error"] = ""
                        self.host.log(
                            "speaker loopback <- %s [%d Hz, %d ch]"
                            % (dev2["name"], rate2, channels2))
                    except Exception as e:
                        delay = min(10.0, (err[2] * 2) if err else 1.0)
                        message = ("Could not capture %s at %d Hz/%d ch: %s "
                                   "(retrying every %ds)"
                                   % (dev2["name"], rate2, channels2, e,
                                      int(delay)))
                        self._errors["spk_stream"] = \
                            (message, time.time() + delay, delay)
                        st["speaker_error"] = message
                        self.host.log(message)
        if want and dev2 is None:
            st["speaker_error"] = text2
        elif not want:
            st["speaker_error"] = ""
        # --- cable transition: prove the path automatically ---
        signature = (st["cable_name"], st["capture_name"]) \
            if st["vb_cable_found"] else None
        if signature and signature != self._cable_signature:
            self.host.log("VB-CABLE endpoints present: %s -> %s"
                          % signature)
            if signature != self._tested_signature and \
                    not self.host.session:
                self._tested_signature = signature
                threading.Thread(target=self.test_microphone,
                                 daemon=True).start()
        self._cable_signature = signature
        # --- periodic driver-install retry (enumeration is every sync;
        # install itself needs UAC, so at most once per 6 h) ---
        self._maybe_auto_install(st)
        st["alert"] = build_alert(st)
        return st

    def _maybe_auto_install(self, st):
        if os.name != "nt" or st.get("vb_cable_found"):
            return
        if st.get("vmic_state") == "reboot":
            return      # installed, awaiting reboot: reinstalling won't help
        if time.time() - self._started_at < _AUTO_INSTALL_GRACE:
            return
        marker = os.path.join(self.host.data_dir, "vmic_auto_attempt.json")
        last = 0
        try:
            with open(marker, encoding="utf-8") as f:
                last = float(json.load(f).get("ts", 0))
        except (OSError, ValueError, AttributeError):
            pass
        if time.time() - last < _AUTO_INSTALL_MIN_GAP:
            return
        try:
            with open(marker, "w", encoding="utf-8") as f:
                json.dump({"ts": time.time()}, f)
        except OSError:
            pass
        self.host.log("VB-CABLE missing: auto-retrying virtual microphone "
                      "install (approve the Windows administrator prompt; "
                      "next retry in %d h if declined)"
                      % (_AUTO_INSTALL_MIN_GAP // 3600))
        result = os.path.join(self.host.data_dir, "vmic_install_result.json")
        threading.Thread(
            target=lambda: request_install_elevated(result, self.host.log),
            daemon=True).start()

    # ---- public actions (UI buttons) ----
    def start(self):
        if not self.pa:
            return
        self.running = True

        def loop():
            while self.running:
                if self._pa_lock.acquire(blocking=False):
                    try:
                        if self.pa:
                            self._sync_streams()
                    except Exception as e:
                        self.host.log("audio sync failed: %s" % e)
                    finally:
                        self._pa_lock.release()
                time.sleep(1.0)
        threading.Thread(target=loop, daemon=True).start()

    def check_again(self):
        """Force re-enumeration (new driver/endpoints) and resync."""
        if os.name == "nt":
            with self._pa_lock:
                self._registry_fingerprint = None
                self._rebuild_attempts = {}
                self._rebuild_pa("user pressed Check again")
                if self.pa:
                    self._sync_streams()
        return self.host.audio_status

    def fix_default_devices(self):
        """One-click fix (v1.0.3, PLAYBACK ONLY): restore a real
        default playback device when a virtual cable hijacked it.
        The user's recording default is never touched. Returns
        (ok, messages). Runs COM; call off UI thread."""
        if os.name != "nt":
            return False, ["Default-device fix is Windows-only."]
        from lynvia_windefault import DefaultDeviceGuard
        guard = DefaultDeviceGuard(log=self.host.log,
                                   data_dir=self.host.data_dir)
        ok, messages, _after = guard.enforce_real_defaults()
        self.host.log("fix default devices: ok=%s %s" % (ok, messages))
        # Default changed: re-enumerate so routing/loopback follow it.
        self.check_again()
        return ok, messages

    def fix_default_devices_async(self, done=None):
        def work():
            ok, messages = self.fix_default_devices()
            if done:
                done(ok, messages)
        threading.Thread(target=work, daemon=True).start()

    def test_microphone(self):
        """Self-check: coded tone INTO the cable render endpoint, read
        back from the capture endpoint apps select. Blocking; run in a
        thread. Result lands in audio_status["mic_test"] + log."""
        st = self.host.audio_status
        if os.name != "nt" or not self.pa:
            st["mic_test"] = {"state": "fail", "at": time.time(),
                              "message": "Windows audio unavailable"}
            return st["mic_test"]
        with self._pa_lock:
            self._test_running = True
            st["mic_test"] = {"state": "running", "at": time.time(),
                              "message": "Playing test tone into %s and "
                                         "listening on %s…"
                                         % (st.get("cable_name") or "cable",
                                            st.get("capture_name")
                                            or "CABLE Output")}
            render = capture = None
            try:
                self.refresh_devices()
                cable = detect_virtual_mic(st["outputs"], st["inputs"])
                if not cable:
                    raise RuntimeError(
                        "no virtual cable endpoint found — install the "
                        "virtual microphone first")
                if not cable.get("capture"):
                    raise RuntimeError(
                        "capture endpoint %r not found in device list"
                        % cable["capture_name"])
                r_rate, r_ch = negotiate_format(cable["render"])
                c_rate, c_ch = negotiate_format(cable["capture"])
                self.host.log(
                    "microphone self-test: tone -> %s [%d Hz/%d ch], "
                    "capture <- %s [%d Hz/%d ch]"
                    % (cable["render_name"], r_rate, r_ch,
                       cable["capture_name"], c_rate, c_ch))
                capture = self.pa.open(
                    format=self.pyaudio.paInt16, channels=c_ch, rate=c_rate,
                    input=True,
                    input_device_index=cable["capture"]["index"],
                    frames_per_buffer=max(64, c_rate // 100))
                capture.start_stream()
                render = self.pa.open(
                    format=self.pyaudio.paInt16, channels=r_ch, rate=r_rate,
                    output=True,
                    output_device_index=cable["render"]["index"],
                    frames_per_buffer=max(64, r_rate // 100))
                render.start_stream()

                class _Render(object):
                    def write(self, data):
                        render.write(data)

                class _Capture(object):
                    def read(self, nbytes):
                        frames = max(1, nbytes // (c_ch * 2))
                        return capture.read(frames,
                                            exception_on_overflow=False)
                result = run_tone_loopback_test(
                    _Render(), _Capture(), r_rate, r_ch, c_rate, c_ch)
                state = "pass" if result["pass"] else "fail"
                message = ("%s (%s -> %s)"
                           % (result["reason"], cable["render_name"],
                              cable["capture_name"]))
                st["mic_test"] = {"state": state, "at": time.time(),
                                  "message": message}
                self.host.log("microphone self-test %s: %s"
                              % (state.upper(), message))
            except Exception as e:
                st["mic_test"] = {"state": "fail", "at": time.time(),
                                  "message": str(e)}
                self.host.log("microphone self-test FAIL: %s" % e)
            finally:
                for stream in (render, capture):
                    if stream:
                        try:
                            stream.stop_stream(); stream.close()
                        except Exception:
                            pass
                self._test_running = False
                if self.pa:
                    try:
                        self._sync_streams()
                    except Exception as e:
                        self.host.log("post-test sync failed: %s" % e)
            return st["mic_test"]

    def test_microphone_async(self):
        threading.Thread(target=self.test_microphone, daemon=True).start()

    def stop(self):
        self.running = False
        with self._pa_lock:
            self._close("mic_stream")
            self._close("monitor_stream")
            self._close("spk_stream")
            if self.pa:
                try:
                    self.pa.terminate()
                except Exception:
                    pass
                self.pa = None
