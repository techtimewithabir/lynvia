"""Virtual-microphone tests: routing/monitor/migration (fake device lists),
official-download validation, mocked install flow, installer static checks
and package audit (NO bundled VB-CABLE binaries). No Windows needed."""
import hashlib, io, json, os, sys, tempfile, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
WIN = os.path.join(HERE, "..")
APP = os.path.join(WIN, "src", "app")
sys.path.insert(0, APP)

results = []
def check(name, ok, detail=""):
    results.append(bool(ok))
    print("%s %s %s" % ("PASS" if ok else "FAIL", name, detail))

from lynvia_vmic import (VB_CABLE_URL, VB_CABLE_SHA256, ATTRIBUTION,
                         detect_virtual_mic, resolve_routing, is_official_url,
                         download_package, install_virtual_mic,
                         setup_exe_name, EXIT_OK, EXIT_REBOOT, EXIT_DOWNLOAD)
from lynvia_core import Host, DEFAULT_SETTINGS

SPEAKERS = {"index": 1, "name": "Speakers (Realtek(R) Audio)"}
CABLE_IN = {"index": 2, "name": "CABLE Input (VB-Audio Virtual Cable)"}
CABLE_OUT = {"index": 3, "name": "CABLE Output (VB-Audio Virtual Cable)"}
AUTO = {"mic_route": "auto", "monitor_speakers": False,
        "monitor_optin_v101": False}

def routing_part():
    check("default settings: monitor OFF, no opt-in",
          DEFAULT_SETTINGS["monitor_speakers"] is False
          and DEFAULT_SETTINGS["monitor_optin_v101"] is False)
    r = resolve_routing(AUTO, [SPEAKERS, CABLE_IN], [CABLE_OUT], SPEAKERS)
    check("cable present: routes ONLY to cable, capture name exact",
          r["mode"] == "cable" and [d["name"] for d, _ in r["targets"]]
          == [CABLE_IN["name"]]
          and "select microphone: CABLE Output" in r["status"], r["status"])
    r = resolve_routing(AUTO, [SPEAKERS], [], SPEAKERS)
    check("no cable + monitor off: NO speaker target (silence, not blast)",
          r["targets"] == [] and r["mode"] == "none"
          and "NOT" in r["status"] and "Install virtual" in r["status"],
          r["status"])
    legacy = dict(AUTO, monitor_speakers=True)  # v1.0.0-style, no opt-in
    r = resolve_routing(legacy, [SPEAKERS], [], SPEAKERS)
    check("legacy monitor=True without v1.0.1 opt-in: still no speakers",
          r["targets"] == [], r["status"])
    optin = dict(AUTO, monitor_speakers=True, monitor_optin_v101=True)
    r = resolve_routing(optin, [SPEAKERS], [], SPEAKERS)
    check("explicit monitor opt-in, no cable: speakers (user asked)",
          r["mode"] == "monitor"
          and r["targets"][0][0]["name"] == SPEAKERS["name"], r["status"])
    r = resolve_routing(optin, [SPEAKERS, CABLE_IN], [CABLE_OUT], SPEAKERS)
    check("monitor opt-in + cable: cable primary, monitor secondary",
          r["mode"] == "cable+monitor"
          and [role for _, role in r["targets"]] == ["cable", "monitor"])
    r = resolve_routing(dict(AUTO, mic_route="off"),
                        [SPEAKERS, CABLE_IN], [CABLE_OUT], SPEAKERS)
    check("route off: nowhere", r["targets"] == [] and r["mode"] == "off")
    r = resolve_routing(dict(AUTO, mic_route="device:" + SPEAKERS["name"]),
                        [SPEAKERS], [], SPEAKERS)
    check("explicitly picked device honoured",
          r["mode"] == "device" and len(r["targets"]) == 1)
    # fallback endpoints, in priority order
    for render, capture in (
            ("CABLE-A Input (VB-Audio Cable A)", "CABLE-A Output"),
            ("CABLE-D Input (VB-Audio Cable D)", "CABLE-D Output"),
            ("VoiceMeeter Input (VB-Audio VoiceMeeter VAIO)",
             "VoiceMeeter Output"),
            ("VoiceMeeter Aux Input (VB-Audio VoiceMeeter AUX)",
             "VoiceMeeter Output"),
            ("Virtual Speakers for AudioRelay", "Virtual Mic for AudioRelay")):
        d = detect_virtual_mic([SPEAKERS, {"index": 9, "name": render}], [])
        check("fallback endpoint: %s" % render,
              bool(d) and d["capture_name"] == capture, str(d))
    d = detect_virtual_mic([SPEAKERS,
                            {"index": 8, "name": "CABLE-A Input (VB-Audio Cable A)"},
                            CABLE_IN], [CABLE_OUT])
    check("standard CABLE beats CABLE-A when both present",
          d["render_name"] == CABLE_IN["name"])
    check("speakers alone are not a virtual mic",
          detect_virtual_mic([SPEAKERS], []) is None)

def migration_part():
    d = tempfile.mkdtemp(prefix="lynvia-mig-")
    with open(os.path.join(d, "settings.json"), "w") as f:
        json.dump({"id": "x", "monitor_speakers": True,
                   "mic_route": "device:Speakers (Realtek(R) Audio)"}, f)
    h = Host(data_dir=d)
    check("upgrade migration: monitor forced off, speaker route -> auto",
          h.settings["monitor_speakers"] is False
          and h.settings["mic_route"] == "auto", str(h.settings.get("mic_route")))
    h.set_setting("monitor_speakers", True)
    h2 = Host(data_dir=d)
    check("user toggles monitor in v1.0.1: opt-in recorded, survives restart",
          h2.settings["monitor_speakers"] is True
          and h2.settings["monitor_optin_v101"] is True)
    d2 = tempfile.mkdtemp(prefix="lynvia-mig2-")
    with open(os.path.join(d2, "settings.json"), "w") as f:
        json.dump({"id": "y",
                   "mic_route": "device:CABLE Input (VB-Audio Virtual Cable)"}, f)
    h3 = Host(data_dir=d2)
    check("legacy route pinned to cable is kept",
          h3.settings["mic_route"].startswith("device:CABLE"))

def download_part():
    check("pinned URL is official VB-Audio HTTPS zip",
          is_official_url(VB_CABLE_URL)
          and VB_CABLE_URL.startswith("https://download.vb-audio.com/"))
    for bad in ("http://download.vb-audio.com/Download_CABLE/x.zip",
                "https://evil.example/VBCABLE_Driver_Pack46.zip",
                "https://download.vb-audio.com.evil.example/x.zip",
                "https://download.vb-audio.com/setup.exe"):
        check("refuses non-official URL %s" % bad, not is_official_url(bad))
    check("pinned SHA-256 shape", len(VB_CABLE_SHA256) == 64
          and all(c in "0123456789abcdef" for c in VB_CABLE_SHA256))
    # hash gate: feed wrong bytes through a fake opener
    dest = os.path.join(tempfile.mkdtemp(), "x.zip")
    try:
        download_package(dest, opener=lambda: io.BytesIO(b"not the driver"))
        check("hash mismatch aborts download", False)
    except ValueError as e:
        check("hash mismatch aborts download", "SHA-256 mismatch" in str(e))
    check("setup exe per bitness",
          setup_exe_name(32) == "VBCABLE_Setup.exe"
          and setup_exe_name(64) == "VBCABLE_Setup_x64.exe")
    check("attribution names VB-Audio + donation page",
          "VB-Audio" in ATTRIBUTION and "vb-audio.com/Cable" in ATTRIBUTION
          and "not bundled" in ATTRIBUTION)

def _fake_zip(dest, bits=64):
    with zipfile.ZipFile(dest, "w") as z:
        z.writestr(setup_exe_name(bits), b"fake-setup")
        z.writestr("readme.txt", b"fake")

def install_flow_part():
    calls = []
    class R: returncode = 0; stdout = ""; stderr = ""
    def runner(cmd, **kw):
        calls.append(cmd); return R()
    # already installed: no download at all
    code, msg = install_virtual_mic(
        detect=lambda: {"render_name": CABLE_IN["name"], "kind": "vb-cable",
                        "capture_name": "CABLE Output"},
        downloader=lambda dest: (_ for _ in ()).throw(AssertionError("dl!")))
    check("already installed: skip download, exit ok", code == EXIT_OK, msg)
    # offline: download fails -> EXIT_DOWNLOAD, Lynvia still fine
    def boom(dest): raise OSError("no internet")
    code, msg = install_virtual_mic(detect=lambda: None, downloader=boom)
    check("offline download failure: exit 3 + in-app retry message",
          code == EXIT_DOWNLOAD and "Install virtual microphone" in msg, msg)
    # full flow, endpoints appear after setup
    state = {"installed": False}
    def detect():
        return ({"render_name": CABLE_IN["name"], "kind": "vb-cable",
                 "capture_name": "CABLE Output"} if state["installed"] else None)
    def run_setup(cmd, **kw):
        calls.append(cmd); state["installed"] = True; return R()
    restarted = []
    code, msg = install_virtual_mic(
        detect=detect, downloader=lambda dest: _fake_zip(dest),
        runner=run_setup, signer_check=lambda p: True,
        restart=lambda: restarted.append(True), sleep=lambda s: None,
        workdir=tempfile.mkdtemp())
    check("full flow: silent -i -h setup, audio restart, endpoints found",
          code == EXIT_OK and calls and calls[-1][1:] == ["-i", "-h"]
          and restarted == [True], "%s %s" % (msg, calls))
    # endpoints never appear -> reboot code
    code, msg = install_virtual_mic(
        detect=lambda: None, downloader=lambda dest: _fake_zip(dest),
        runner=runner, signer_check=lambda p: True,
        restart=lambda: None, sleep=lambda s: None,
        workdir=tempfile.mkdtemp())
    check("endpoints absent after install: exit 2 reboot + CABLE Output",
          code == EXIT_REBOOT and "reboot" in msg.lower()
          and "CABLE Output" in msg, msg)
    # wrong signer -> refuse to run
    calls.clear()
    code, msg = install_virtual_mic(
        detect=lambda: None, downloader=lambda dest: _fake_zip(dest),
        runner=runner, signer_check=lambda p: False,
        restart=lambda: None, sleep=lambda s: None,
        workdir=tempfile.mkdtemp())
    check("non-VB-Audio signer: setup never runs",
          code != EXIT_OK and calls == [], msg)

def v102_routing_part():
    """v1.0.2: AudioRelay alone must not skip VB-CABLE; stale devices
    fall back instead of silence; monitor never targets the cable."""
    from lynvia_vmic import is_virtual_endpoint_name, is_vb_cable_kind
    check("virtual endpoint names recognised (cable/voicemeeter/audiorelay)",
          all(is_virtual_endpoint_name(n) for n in (
              "CABLE Input (VB-Audio Virtual Cable)",
              "CABLE Output (VB-Audio Virtual Cable)",
              "CABLE-A Input (VB-Audio Cable A)",
              "VoiceMeeter Input (VB-Audio VoiceMeeter VAIO)",
              "Virtual Speakers for AudioRelay",
              "Virtual Mic for AudioRelay",
              "CABLE Input (VB-Audio Virtual Cable) [Loopback]"))
          and not is_virtual_endpoint_name("Speakers (Realtek(R) Audio)")
          and not is_virtual_endpoint_name("Headphones (CA-6928)"))
    check("only VB-CABLE kind satisfies install",
          is_vb_cable_kind("vb-cable") and is_vb_cable_kind("vb-cable-a")
          and not is_vb_cable_kind("audiorelay")
          and not is_vb_cable_kind("voicemeeter")
          and not is_vb_cable_kind(None))
    # AudioRelay-only PC (the real v1.0.1 failure): installer must NOT skip
    state = {"installed": False}
    def detect():
        if state["installed"]:
            return {"render_name": CABLE_IN["name"], "kind": "vb-cable",
                    "capture_name": "CABLE Output"}
        return {"render_name": "Virtual Speakers for AudioRelay",
                "kind": "audiorelay",
                "capture_name": "Virtual Mic for AudioRelay"}
    class R: returncode = 0; stdout = ""; stderr = ""
    downloads = []
    def dl(dest):
        downloads.append(dest); _fake_zip(dest)
    def run_setup(cmd, **kw):
        state["installed"] = True; return R()
    code, msg = install_virtual_mic(
        detect=detect, downloader=dl, runner=run_setup,
        signer_check=lambda p: True, restart=lambda: None,
        sleep=lambda s: None, workdir=tempfile.mkdtemp(),
        default_guard=_FakeGuard())
    check("AudioRelay-only: VB-CABLE still downloaded+installed",
          code == EXIT_OK and len(downloads) == 1
          and "CABLE Output" in msg, msg)
    # routing with only AudioRelay: used temporarily but loudly warned
    ar = {"index": 5, "name": "Virtual Speakers for AudioRelay"}
    r = resolve_routing(AUTO, [SPEAKERS, ar], [], SPEAKERS)
    check("AudioRelay-only routing warns VB-CABLE still required",
          "WARNING" in r["status"] and "VB-CABLE" in r["status"], r["status"])
    # stale explicitly-picked device -> automatic cable, not silence
    r = resolve_routing(dict(AUTO, mic_route="device:Headphones (Gone)"),
                        [SPEAKERS, CABLE_IN], [CABLE_OUT], SPEAKERS)
    check("stale picked mic device falls back to cable (no silence)",
          r["mode"] == "cable" and "not present" in r["status"], r["status"])
    # monitor opt-in while Windows default IS the cable: monitor must
    # go to real speakers, never duplicate into the cable
    optin = dict(AUTO, monitor_speakers=True, monitor_optin_v101=True)
    r = resolve_routing(optin, [SPEAKERS, CABLE_IN], [CABLE_OUT], CABLE_IN)
    check("monitor targets real speakers when default is the cable",
          [d["name"] for d, _ in r["targets"]]
          == [CABLE_IN["name"], SPEAKERS["name"]], str(r["targets"]))

class _FakeGuard:
    """Records snapshot/restore/enforce calls for install-flow tests."""
    def __init__(self):
        self.calls = []
    def snapshot(self):
        self.calls.append("snapshot")
        return {"render": {"id": "spk", "name": "Speakers"},
                "capture": {"id": "mic", "name": "Microphone"}}
    def restore(self, before):
        self.calls.append(("restore", before))
        return True, ["Default playback restored to Speakers"]
    def enforce_real_defaults(self):
        self.calls.append("enforce")
        return True, [], {}

def default_device_part():
    from lynvia_windefault import (choose_real_endpoint, plan_restore,
                                   plan_fix_playback, DefaultDeviceGuard,
                                   is_virtual_default)
    spk = {"id": "{0.0.0.00000000}.{spk}", "name": "Speakers (Realtek(R) Audio)"}
    bt = {"id": "{0.0.0.00000000}.{bt}", "name": "Headphones (CA-6928)"}
    cable_in = {"id": "{0.0.0.00000000}.{ci}",
                "name": "CABLE Input (VB-Audio Virtual Cable)"}
    mic = {"id": "{0.0.1.00000000}.{mic}", "name": "Microphone (Realtek(R) Audio)"}
    cable_out = {"id": "{0.0.1.00000000}.{co}",
                 "name": "CABLE Output (VB-Audio Virtual Cable)"}
    eps = {"render": [cable_in, spk, bt], "capture": [cable_out, mic]}
    check("virtual default detection",
          is_virtual_default(cable_in) and is_virtual_default(cable_out)
          and not is_virtual_default(spk) and not is_virtual_default(None))
    check("choose_real_endpoint: saved original wins, cable never chosen",
          choose_real_endpoint(eps["render"], bt["id"])["id"] == bt["id"]
          and choose_real_endpoint(eps["render"])["id"] == spk["id"]
          and choose_real_endpoint([cable_in]) is None)
    # installer hijacked both defaults -> restore both originals
    actions = plan_restore({"render": spk, "capture": mic},
                           {"render": cable_in, "capture": cable_out}, eps)
    check("plan_restore: cable defaults restored to originals",
          [(f, e["id"]) for f, e, _ in actions]
          == [("render", spk["id"]), ("capture", mic["id"])], str(actions))
    # unchanged real defaults -> no action
    check("plan_restore: unchanged real defaults untouched",
          plan_restore({"render": spk, "capture": mic},
                       {"render": spk, "capture": mic}, eps) == [])
    # installer changed default to another real device -> restore original
    actions = plan_restore({"render": bt, "capture": mic},
                           {"render": spk, "capture": mic}, eps)
    check("plan_restore: changed real default restored to original",
          [(f, e["id"]) for f, e, _ in actions] == [("render", bt["id"])])
    # already broken before install (cable default, no original): fix to real
    actions = plan_restore({"render": cable_in, "capture": cable_out},
                           {"render": cable_in, "capture": cable_out}, eps)
    check("plan_restore: pre-broken cable defaults fixed to real devices",
          [(f, e["id"]) for f, e, _ in actions]
          == [("render", spk["id"]), ("capture", mic["id"])], str(actions))
    # v1.0.3 in-app fix: PLAYBACK ONLY. Recording virtual (user's
    # choice) is never planned, even alongside a playback hijack.
    ar_mic = {"id": "{0.0.1.00000000}.{ar}",
              "name": "Virtual Mic (Virtual Mic for AudioRelay)"}
    eps_ar = {"render": eps["render"], "capture": [ar_mic, mic]}
    check("plan_fix_playback: recording virtual alone -> no action",
          plan_fix_playback({}, {"render": spk, "capture": ar_mic},
                            eps_ar) == [])
    actions = plan_fix_playback(
        {"render": bt, "capture": mic},
        {"render": cable_in, "capture": ar_mic}, eps_ar)
    check("plan_fix_playback: hijack -> render only, saved original, "
          "capture untouched",
          [(f, e["id"]) for f, e, _ in actions] == [("render", bt["id"])],
          str(actions))
    check("plan_fix_playback: real playback default -> no action "
          "(never second-guesses the user)",
          plan_fix_playback({"render": bt}, {"render": spk,
                                             "capture": ar_mic},
                            eps_ar) == [])
    # guard end-to-end with faked COM + registry
    state = {"render": spk["id"], "capture": mic["id"]}
    def get_id(flow):
        return state[flow]
    def set_default(eid):
        flow = "render" if ".0.00000000" in eid else "capture"
        state[flow] = eid
        return True
    guard = DefaultDeviceGuard(
        log=lambda m: None, data_dir=tempfile.mkdtemp(),
        get_default_id=get_id, set_default=set_default,
        endpoints=lambda: (eps["render"], eps["capture"]))
    before = guard.snapshot()
    state["render"], state["capture"] = cable_in["id"], cable_out["id"]
    ok, notes = guard.restore(before)
    check("guard: snapshot->hijack->restore returns real defaults",
          ok and state == {"render": spk["id"], "capture": mic["id"]},
          "%s %s" % (state, notes))
    # one-click fix with no snapshot knowledge; recording default is
    # the user's virtual mic and must survive the fix untouched
    state["render"] = cable_in["id"]
    state["capture"] = cable_out["id"]
    guard2 = DefaultDeviceGuard(
        log=lambda m: None, data_dir=tempfile.mkdtemp(),
        get_default_id=get_id, set_default=set_default,
        endpoints=lambda: (eps["render"], eps["capture"]))
    ok, notes, after = guard2.enforce_real_defaults()
    check("guard enforce: playback hijack fixed, recording default "
          "NOT touched",
          ok and state["render"] == spk["id"]
          and state["capture"] == cable_out["id"]
          and after["render"]["name"] == spk["name"], str(after))
    # install flow calls snapshot before setup and restore after
    guard3 = _FakeGuard()
    state2 = {"installed": False}
    class R: returncode = 0; stdout = ""; stderr = ""
    def detect2():
        return ({"render_name": CABLE_IN["name"], "kind": "vb-cable",
                 "capture_name": "CABLE Output"}
                if state2["installed"] else None)
    def run2(cmd, **kw):
        guard3.calls.append("setup"); state2["installed"] = True; return R()
    code, msg = install_virtual_mic(
        detect=detect2, downloader=lambda d: _fake_zip(d), runner=run2,
        signer_check=lambda p: True, restart=lambda: None,
        sleep=lambda s: None, workdir=tempfile.mkdtemp(),
        default_guard=guard3)
    kinds = [c[0] if isinstance(c, tuple) else c for c in guard3.calls]
    check("install flow: snapshot -> setup -> restore defaults",
          code == EXIT_OK and kinds == ["snapshot", "setup", "restore"],
          str(guard3.calls))

def audio_format_part():
    import math
    from array import array
    from lynvia_audio import (negotiate_format, MicConverter,
                              SpeakerConverter, MicFanout,
                              resolve_speaker_source,
                              reenumeration_needed, build_alert)
    check("negotiate: cable stereo native format kept",
          negotiate_format({"rate": 48000, "channels": 2}) == (48000, 2)
          and negotiate_format({"rate": 44100, "channels": 2}) == (44100, 2)
          and negotiate_format({"rate": 48000, "channels": 1}) == (48000, 1)
          and negotiate_format({"rate": 0, "channels": 0}) == (48000, 2)
          and negotiate_format({"rate": 48000, "channels": 8}) == (48000, 2))
    # mono 48k -> stereo 48k: duplicated, exact frames
    conv = MicConverter(48000, 2)
    mono = array("h", [1000, -2000, 3000] * 160).tobytes()
    out = conv.convert(mono, 480)
    a = array("h"); a.frombytes(out)
    check("mic convert mono->stereo exact frames, both channels",
          len(out) == 480 * 4 and a[0] == a[1] == 1000 and a[2] == a[3] == -2000)
    # mono 48k -> stereo 44.1k endpoint: exact callback size every time,
    # signal present in both channels, no drift over 100 callbacks
    conv = MicConverter(44100, 2)
    total_pull = 0
    ok = True
    for n in range(100):
        frames = 441
        pull = conv.pull_samples(frames)
        total_pull += pull
        src = array("h", [int(9000 * math.sin(2 * math.pi * 440 * i / 48000))
                          for i in range(pull)]).tobytes()
        out = conv.convert(src, frames)
        ok = ok and len(out) == frames * 4
    a = array("h"); a.frombytes(out)
    check("mic convert 48k mono -> 44.1k stereo: exact size, signal, no drift",
          ok and max(abs(v) for v in a) > 4000
          and abs(total_pull - 100 * 480) <= 2,
          "pulled=%d" % total_pull)
    # speaker: 44.1k stereo -> 48k stereo; mono headset -> stereo; 6ch -> L/R
    sc = SpeakerConverter(44100, 2)
    out = b""
    for _ in range(10):
        out += sc.convert(array("h", [5000, -5000] * 441).tobytes())
    check("speaker convert 44.1k->48k stereo length ~4800 frames",
          abs(len(out) // 4 - 4800) <= 4, str(len(out) // 4))
    sc = SpeakerConverter(48000, 1)
    out = sc.convert(array("h", [7000] * 480).tobytes())
    a = array("h"); a.frombytes(out)
    check("speaker mono->stereo duplicated",
          len(out) == 480 * 4 and a[0] == a[1] == 7000)
    sc = SpeakerConverter(48000, 6)
    out = sc.convert(array("h", [100, 200, 300, 400, 500, 600] * 10).tobytes())
    a = array("h"); a.frombytes(out)
    check("speaker 6ch takes front L/R", a[0] == 100 and a[1] == 200)
    # fanout independence
    fan = MicFanout(cap_bytes=100)
    fan.push(b"\x01\x00" * 30)
    check("fanout pull exact + silence pad",
          fan.pull(20) == b"\x01\x00" * 10
          and fan.pull(100)[40:] == b"\x00" * 60)
    # speaker source: never virtual, follows real default, stale fallback
    lbs = [{"index": 1, "name": "CABLE Input (VB-Audio Virtual Cable) [Loopback]"},
           {"index": 2, "name": "Speakers (Realtek(R) Audio) [Loopback]"},
           {"index": 3, "name": "Headphones (CA-6928) [Loopback]"}]
    dev, text = resolve_speaker_source(
        {"speaker_source": "auto"}, lbs, "Headphones (CA-6928)")
    check("speaker source follows real default (BT headset)",
          dev["index"] == 3, text)
    dev, text = resolve_speaker_source(
        {"speaker_source": "auto"}, lbs,
        "CABLE Input (VB-Audio Virtual Cable)")
    check("speaker source refuses cable default, captures real + warns",
          dev["index"] == 2 and "WARNING" in text
          and "Fix default device" in text, text)
    dev, text = resolve_speaker_source(
        {"speaker_source": "device:CABLE Input (VB-Audio Virtual Cable) [Loopback]"},
        lbs, "Speakers (Realtek(R) Audio)")
    check("explicit virtual loopback refused, real fallback",
          dev["index"] == 2 and "virtual cable" in text, text)
    dev, text = resolve_speaker_source(
        {"speaker_source": "device:Gone [Loopback]"}, lbs,
        "Speakers (Realtek(R) Audio)")
    check("stale speaker source falls back to real default",
          dev["index"] == 2 and "not present" in text, text)
    dev, text = resolve_speaker_source({"speaker_source": "auto"},
                                       lbs[:1], "CABLE Input")
    check("only virtual outputs: honest None, no silence capture",
          dev is None and "Only virtual" in text, text)
    # re-enumeration decision
    reg_r = [{"name": "Speakers (Realtek(R) Audio)", "desc": "Speakers"},
             {"name": "CABLE Input (VB-Audio Virtual Cable)",
              "desc": "CABLE Input"}]
    reg_c = [{"name": "CABLE Output (VB-Audio Virtual Cable)",
              "desc": "CABLE Output"}]
    pa_out = [{"name": "Speakers (Realtek(R) Audio)"}]
    pa_in = []
    check("reenumeration: cable in registry but not PyAudio -> rebuild",
          reenumeration_needed(reg_r, reg_c, pa_out, pa_in) is True)
    check("reenumeration: matching lists -> no rebuild",
          reenumeration_needed(
              reg_r, reg_c,
              pa_out + [{"name": "CABLE Input (VB-Audio Virtual Cable)"}],
              [{"name": "CABLE Output (VB-Audio Virtual Cable)"}]) is False)
    check("reenumeration: dead stream -> rebuild",
          reenumeration_needed([], [], [], [], stream_dead=True) is True)
    # alert priority
    base = {"vb_cable_found": True, "cable_found": True, "mic_error": "",
            "speaker_error": "", "vmic_state": "installed",
            "mic_test": {"state": "pass", "message": ""},
            "default_output_virtual": False,
            "default_input_virtual": False, "capture_name": "CABLE Output"}
    check("alert: healthy -> none", build_alert(base) is None)
    a = build_alert(dict(base, default_output_virtual=True,
                         default_output="CABLE Input"))
    check("alert: virtual PLAYBACK default first, fix action, accurate text",
          a["kind"] == "default_virtual" and a["action"] == "fix_defaults"
          and "default playback" in a["text"]
          and "recording default is not touched" in a["text"], a["text"])
    # v1.0.3 regression: user's real PC — recording default is
    # "Virtual Mic for AudioRelay", everything works, banner persisted
    # claiming PC sound was lost. Must be NO alert at all.
    check("alert: virtual RECORDING default alone -> NO banner",
          build_alert(dict(
              base, default_input_virtual=True,
              default_input="Virtual Mic (Virtual Mic for AudioRelay)"))
          is None)
    a = build_alert(dict(base, default_output_virtual=True,
                         default_output="CABLE Input (VB-Audio Virtual Cable)",
                         default_input_virtual=True,
                         default_input="Virtual Mic for AudioRelay"))
    check("alert: both virtual -> banner is playback-only, no recording claim",
          a["kind"] == "default_virtual"
          and "CABLE Input" in a["text"]
          and "AudioRelay" not in a["text"], a["text"])
    from lynvia_audio import recording_default_note
    check("recording note: quiet info only when recording default virtual",
          "that's fine" in recording_default_note(
              {"default_input_virtual": True,
               "default_input": "CABLE Output"})
          and recording_default_note(base) == "")
    a = build_alert(dict(base, vb_cable_found=False, cable_found=True,
                         vmic_kind="audiorelay"))
    check("alert: AudioRelay-only is no-cable danger",
          a["kind"] == "no_cable" and a["action"] == "install_vmic")
    a = build_alert(dict(base, mic_test={"state": "fail",
                                         "message": "silence"}))
    check("alert: failed self-test loud", a["kind"] == "test_fail")

def tone_test_part():
    from array import array
    from lynvia_audio import (make_test_tone, analyze_test_capture,
                              run_tone_loopback_test)
    tone, dur = make_test_tone(48000, 2)
    res = analyze_test_capture(tone, 48000, 2)
    check("tone analysis: clean pattern PASS", res["pass"], str(res))
    res = analyze_test_capture(b"\x00" * len(tone), 48000, 2)
    check("tone analysis: silence FAIL (dead cable)",
          not res["pass"] and "silence" in res["reason"], str(res))
    # mocked cable: render writes land in capture with delay + gain,
    # different capture rate (44.1k) like a real VB-CABLE mix-format pair
    class FakeCable:
        """Blocking like a real WASAPI stream: read waits for data
        (with a short timeout that yields silence, as a live capture
        endpoint keeps producing frames after the tone ends)."""
        def __init__(self, gain=0.5, delay_frames=4800):
            import threading
            self.buf = bytearray(b"\x00" * delay_frames * 4)
            self.gain = gain
            self.cond = threading.Condition()
        def write(self, data):
            a = array("h"); a.frombytes(data)
            with self.cond:
                self.buf += array(
                    "h", [int(v * self.gain) for v in a]).tobytes()
                self.cond.notify_all()
        def read(self, nbytes):
            with self.cond:
                if len(self.buf) < nbytes:
                    self.cond.wait(0.2)
                out = bytes(self.buf[:nbytes])
                del self.buf[:nbytes]
            return out + b"\x00" * (nbytes - len(out))
    cable = FakeCable()
    res = run_tone_loopback_test(cable, cable, 48000, 2, 48000, 2)
    check("mocked cable loopback PASS (delay+gain)",
          res["pass"], str(res))
    dead = FakeCable(gain=0.0)
    res = run_tone_loopback_test(dead, dead, 48000, 2, 48000, 2)
    check("mocked dead cable FAIL", not res["pass"], str(res))
    class Broken:
        def write(self, data):
            raise OSError("device gone")
        def read(self, nbytes):
            return b"\x00" * nbytes
    res = run_tone_loopback_test(Broken(), Broken(), 48000, 2, 48000, 2)
    check("mocked write error FAIL with reason",
          not res["pass"] and "device gone" in res["reason"], str(res))

def v103_part():
    """v1.0.3: banner gate (dismiss/auto-clear), device dedupe,
    speaker/mic icon-mute state logic."""
    from lynvia_audio import AlertGate, build_alert
    from lynvia_core import dedupe_devices
    # --- banner gate ---
    gate = AlertGate()
    alert = {"kind": "default_virtual", "severity": "danger",
             "text": "playback hijacked", "action": "fix_defaults"}
    check("gate: alert shows, dismiss hides same alert",
          gate.update(alert) is alert
          and (gate.dismiss(), gate.update(alert))[1] is None
          and gate.dismissed)
    other = dict(alert, kind="no_cable", text="no cable")
    check("gate: a different alert still shows after dismissal",
          gate.update(other) is other)
    check("gate: resolved alert auto-clears immediately",
          gate.update(None) is None)
    gate.dismiss()
    check("gate: recurrence after resolve shows again",
          gate.update(alert) is alert)
    healthy = {"vb_cable_found": True, "cable_found": True,
               "default_output_virtual": False,
               "default_input_virtual": True,
               "default_input": "Virtual Mic for AudioRelay",
               "mic_test": {"state": "pass"}}
    check("gate+alert: recording-virtual healthy PC -> nothing to show",
          AlertGate().update(build_alert(healthy)) is None)
    # --- device dedupe (My Phone twice: connected + stale paired) ---
    connected = {"id": "phone-new", "name": "My Phone", "ip": "192.168.1.20",
                 "ips": ["192.168.1.20"], "battery": 84, "online": True,
                 "paired": True, "connected": True, "last_seen": 2000,
                 "latency": 9, "via": "LAN"}
    stale = {"id": "phone-old", "name": "My Phone", "ip": "192.168.1.20",
             "ips": ["192.168.1.20"], "battery": None, "online": False,
             "paired": True, "connected": False, "last_seen": 1000,
             "latency": None, "via": "LAN"}
    rows = dedupe_devices([stale, connected])
    check("dedupe: connected + stale same phone -> ONE row, connected "
          "wins, both ids kept for Forget",
          len(rows) == 1 and rows[0]["connected"] and rows[0]["paired"]
          and rows[0]["battery"] == 84
          and set(rows[0]["ids"]) == {"phone-new", "phone-old"}, str(rows))
    check("dedupe: same id collapses; distinct phones stay separate",
          len(dedupe_devices([connected, dict(connected)])) == 1
          and len(dedupe_devices(
              [connected, dict(stale, id="p2", ip="192.168.1.49",
                               ips=["192.168.1.49"])])) == 2
          and len(dedupe_devices(
              [connected, dict(stale, id="p3", name="Other")])) == 2)
    # host-level: stale paired record + live connected announce
    import time as _time
    h = Host(data_dir=tempfile.mkdtemp())
    h.settings["paired"] = {
        "phone-old": {"token": "t", "name": "My Phone",
                      "ip": "192.168.1.20", "ips": ["192.168.1.20"],
                      "last_seen": _time.time() - 3600},
        "phone-new": {"token": "t2", "name": "My Phone",
                      "ip": "192.168.1.20", "ips": ["192.168.1.20"],
                      "last_seen": _time.time()}}
    h.devices = {"phone-new": {"id": "phone-new", "name": "My Phone",
                               "type": "phone", "ip": "192.168.1.20",
                               "ips": ["192.168.1.20"], "battery": 84,
                               "last_seen": _time.time(),
                               "latency": 9, "via": "LAN"}}
    h.session = {"id": "phone-new", "name": "My Phone",
                 "ip": "192.168.1.20", "sock": None,
                 "connected_at": _time.time(), "last_hb": _time.time(),
                 "battery": 84}
    rows = h.nearby_devices()
    check("host nearby_devices: My Phone once, connected (Forget hidden "
          "while connected in UI)",
          len(rows) == 1 and rows[0]["connected"]
          and set(rows[0]["ids"]) == {"phone-new", "phone-old"}, str(rows))
    # --- icon mute: speaker_muted state, stream kept, volume kept ---
    class FakeSock:
        def __init__(self): self.sent = []
        def sendto(self, data, addr): self.sent.append(data)
        def sendall(self, data): pass
    h2 = Host(data_dir=tempfile.mkdtemp())
    h2.session = {"id": "p", "name": "My Phone", "ip": "127.0.0.1",
                  "sock": FakeSock(), "connected_at": 0, "last_hb": 0,
                  "battery": None}
    h2._spk_sock = FakeSock()
    loud = b"\x10\x27" * 1920          # stereo frames, non-silent
    h2.set_setting("volume", 0.72)
    sent = h2.send_speaker_pcm(loud)
    check("speaker unmuted: loud PCM sent",
          sent >= 1 and any(b"\x10\x27" in d for d in h2._spk_sock.sent))
    h2._spk_sock.sent.clear()
    h2.set_setting("speaker_muted", True)
    sent = h2.send_speaker_pcm(loud)
    payloads = [d[12:] for d in h2._spk_sock.sent]
    check("speaker muted: stream continues as silence, volume kept, "
          "state syncs speaker_muted",
          sent >= 1 and payloads
          and all(set(p) == {0} for p in payloads)
          and h2.state["volume"] == 0.72
          and h2.state_message()["speaker_muted"] is True)
    h2.set_setting("speaker_muted", False)
    h2._spk_sock.sent.clear()
    h2.send_speaker_pcm(loud)
    check("speaker unmute: sound back at previous volume",
          any(b"\x10\x27" in d for d in h2._spk_sock.sent)
          and h2.state["volume"] == 0.72)
    h2.set_setting("speaker_muted", True)
    h2.set_setting("volume", 0.5)       # slider move unmutes
    check("moving volume slider unmutes sensibly",
          h2.state["speaker_muted"] is False
          and h2.settings["speaker_muted"] is False)
    h2.apply_state({"speaker_muted": True, "muted": True})
    check("phone-side state sync: speaker_muted + mic muted applied",
          h2.state["speaker_muted"] is True and h2.state["muted"] is True
          and h2._process_mic(loud[:100]) == b"\x00" * 100)
    check("default settings: speaker_muted off",
          DEFAULT_SETTINGS["speaker_muted"] is False)

def static_part():
    nsi = open(os.path.join(WIN, "installer.nsi")).read()
    vmic = open(os.path.join(APP, "lynvia_vmic.py")).read()
    ui = open(os.path.join(APP, "lynvia_ui.py")).read()
    audio = open(os.path.join(APP, "lynvia_audio.py")).read()
    check("installer: attribution + donation link on welcome/components",
          nsi.count("vb-audio.com/Cable") >= 3 and "donationware" in nsi
          and "VB-Audio (Vincent Burel)" in nsi)
    check("installer: automatic helper, reboot offer, offline message",
          "--install-vmic" in nsi and "Reboot" in nsi
          and "restart finalizes" in nsi and "no internet" in nsi)
    check("installer: no VB-CABLE binary referenced as bundled file",
          "VBCABLE_Setup" not in nsi and "vbaudio_cable" not in nsi)
    check("helper: silent flags + Audiosrv restart + official URL + hash",
          '"-i", "-h"' in vmic and "Audiosrv" in vmic
          and "download.vb-audio.com" in vmic
          and VB_CABLE_SHA256[:32] in vmic.replace('"', "").replace("\n", "")
          .replace(" ", ""))
    check("UI: install button, exact-name instruction, monitor warning",
          "Install virtual microphone" in ui
          and "select microphone:" in ui and "muse.ai" in ui
          and "feedback/echo risk" in ui and "OFF by default" in ui)
    check("UI: attribution in Mic page + Settings/About",
          ui.count("ATTRIBUTION") >= 3)
    check("audio: no speaker-monitor fallback text/code left",
          "Monitoring on speakers" not in audio
          and "resolve_routing" in audio)
    check("audio v1.0.2: native format, re-enumeration, tone test, alerts",
          "negotiate_format" in audio and "_rebuild_pa" in audio
          and "run_tone_loopback_test" in audio and "build_alert" in audio
          and "channels=1, rate=48000" not in audio)
    check("UI v1.0.2: alert banner, test + fix-default buttons",
          "_alert_banner" in ui and "Test microphone" in ui
          and "Fix default device" in ui and "mic_test_pill" in ui)
    check("installer v1.0.3 + defaults preserved text",
          '"1.0.3"' in nsi and "default playback/recording" in nsi)
    check("UI v1.0.3: no sidebar build text, subtle version, pill chips, "
          "spring motion, dismissible banner, mute icons, Inter",
          "Also ships" not in ui and "for older office" not in ui
          and 'Segmented(["32-bit", "64-bit"]' not in ui
          and "PillLabel" in ui
          and "border-radius:999px;padding" not in ui
          and "OutBack" in ui and "_dismiss_alert" in ui
          and "ChannelIconButton" in ui and "speaker_muted" in ui
          and "AlertGate" in ui and "*{font-family:Inter}" in ui)
    check("package ships lynvia_windefault.py source",
          os.path.isfile(os.path.join(APP, "lynvia_windefault.py")))
    # package audit: built dist trees must contain no VB-CABLE binaries
    for arch in ("dist-win32", "dist-amd64"):
        dist = os.path.join(WIN, "build", arch)
        if not os.path.isdir(dist):
            check("package audit %s (dist missing, build first)" % arch, False)
            continue
        bad = []
        for dp, _dn, fs in os.walk(dist):
            for fn in fs:
                low = fn.lower()
                if (low.startswith("vbcable") or low.startswith("vbaudio")
                        or low.startswith("vbmme")
                        or low.endswith(".sys")):  # python.cat is Python's
                    bad.append(os.path.join(dp, fn))
        check("package audit %s: zero bundled VB-CABLE binaries" % arch,
              bad == [], str(bad[:3]))
        check("package %s ships lynvia_vmic.py" % arch,
              os.path.isfile(os.path.join(dist, "app", "lynvia_vmic.py")))
        check("package %s ships lynvia_windefault.py" % arch,
              os.path.isfile(os.path.join(dist, "app",
                                          "lynvia_windefault.py")))

def main():
    print("== routing / monitor / fallbacks =="); routing_part()
    print("== settings migration =="); migration_part()
    print("== download validation =="); download_part()
    print("== mocked install flow =="); install_flow_part()
    print("== v1.0.2 routing (AudioRelay/stale/monitor) ==")
    v102_routing_part()
    print("== default-device protection =="); default_device_part()
    print("== audio format / speaker source / re-enumeration ==")
    audio_format_part()
    print("== microphone tone self-test (mocked cable) =="); tone_test_part()
    print("== v1.0.3 banner/dedupe/mute =="); v103_part()
    print("== installer/UI static + package audit =="); static_part()
    print("RESULT: %d/%d passed" % (sum(results), len(results)))
    return 0 if all(results) else 1

if __name__ == "__main__":
    sys.exit(main())
