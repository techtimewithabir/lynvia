# Lynvia Android v1.0.3

Framework-only Java + WebView UI (no Kotlin/Gradle/AndroidX), package
`com.lynvia.app`, min API 26, target 34. Implements
`../protocol/PROTOCOL.md` exactly (ports 47810-47814).

## Build
`./build_manual.sh` — uses JDK 17 + SDK platform 34 + build-tools 34.0.0
from `$LYNVIA_TOOLCHAIN` (a folder containing `jdk17/` and `sdk/`).
Signing uses your own `lynvia.keystore` (never committed) with the
password supplied via the `LYNVIA_KEYSTORE_PASS` environment variable.
Output: `../release/Lynvia-Android-v1.0.3.apk`.

## Layout
- `Engine.java` — discovery, pairing, control TCP, mic/speaker UDP audio,
  input, ping/latency, auto-reconnect.
- `LynviaService.java` — microphone+mediaPlayback foreground service.
- `MainActivity.java` — WebView + JSON bridge (`Native.cmd`).
- `QrScanActivity.java` — Camera2 + bundled ZXing core 3.5.3 (`libs/`).
- `assets/ui/index.html` — preview-matching UI (Inter bundled).

## Notes / honest limits
- Audio header is 12 bytes: `LY | stream | pad | seq u32BE | ts u32BE`;
  payload length comes from the datagram (spec arithmetic leaves no room
  for a payload_len field inside 12 bytes).
- Quick actions Lock/Desktop/Capture/Paste send keycode `L/D/S/V` with
  win/shift/ctrl modifiers — letter keycodes are a small extension beyond
  the protocol's named-key list; the Windows host must map them (VK_L etc).
- Scroll `dy` is positive when fingers move down; host chooses wheel sign.
- Android 14+ may refuse a microphone FGS started from boot before the app
  is opened once; the app then posts a "tap to resume" notification instead
  of pretending. Mic capture also restarts when the UI returns to foreground
  (background-silence workaround).

## v1.0.1 (protocol v1.1, multi-candidate connect)
Fixes real-device pairing failures where the PC announced a single
unreachable address (VirtualBox host-only 192.168.56.1, or only its
Tailscale 100.x address) and the phone tried exactly that one IP.
- Discovery packet SOURCE IP is the primary candidate for a device
  (that path provably works); announced `ips` are fallbacks after it.
- Pair (QR `ips` list / manual entered-first / nearby), one-tap connect
  and auto-reconnect all walk the candidate list in order
  (LAN > Tailscale > other; fresh source first) until one answers.
- Specific full-text errors (timeout vs refused vs wrong code) listing
  every address tried; toasts wrap, errors stay ~6s.
- Settings > Connection diagnostic: per-address via/origin/result
  (seen-from vs announced vs stored) + Test connection probe
  (TCP connect+close; host only adopts a session after auth).
- Phone announce carries ordered `ips`; after pairing it also announces
  unicast to paired-PC candidates (broadcast doesn't cross Tailscale).
- Tests: `tests/IpCandidatesTest.java` (plain JVM) and
  `tests/ui_static_test.py`.

## v1.0.2 (full duplex + audio route/diagnostic)
Fixes the v1.0.1 real-device failure: PC sound did not come out of the
phone while the mic was on, with a Bluetooth headset connected.
- Capture no longer uses VOICE_COMMUNICATION (which can engage the call
  audio path / earpiece / Bluetooth SCO on Samsung); it tries
  VOICE_RECOGNITION, then MIC, then VOICE_COMMUNICATION last. Lynvia
  never sets MODE_IN_COMMUNICATION. Playback stays MEDIA/MUSIC stereo
  48 kHz on the loudspeaker. Mic and speaker toggles are independent;
  both ON together is the normal state.
- "Phone speaker & mic" (default ON): both streams pinned to the
  built-in speaker/mic via setPreferredDevice, re-applied when a
  Bluetooth headset connects mid-session, so Bluetooth cannot silently
  steal either direction. Turn it off to use the system route.
- Media audio focus held only while PC sound is actually arriving;
  focus loss (call/other app) is shown in the UI.
- Dead-output recovery: AudioTrack/AudioRecord state and write/read
  errors are checked and the stream is rebuilt instead of silently
  consuming frames. Speaker seq-restart resync; sparse bursts prime
  after 80 ms instead of sitting unprimed.
- Live self-diagnosis on the Mic and Speaker screens: frames/s sent and
  received, actual route (loudspeaker/earpiece/Bluetooth), buffer,
  media-volume-0 and channel-off-while-PC-sends warnings, silent-mic
  detection, honest errors. PC-side channel on/off changes are
  announced, never silent.
- Tests: `tests/IpCandidatesTest.java`, `tests/AudioLogicTest.java`
  (plain JVM) and `tests/ui_static_test.py`.

## v1.0.3 (UI motion + pill chips + device dedupe)
UI/presentation only — audio, pairing, discovery and protocol logic are
unchanged from the real-device-proven v1.0.2.
- Smooth professional motion in the WebView UI: directional tab fade/slide
  with card entrance stagger, toggle snap (springy overshoot knob, synced
  track colour, knob stretch while pressed), button/nav press feedback,
  connected-status pulse ring, waveform on transform scaleY, toast and
  pair-sheet slide/fade. Transform/opacity only; prefers-reduced-motion
  disables it. Layout matches the approved preview.
- All chips/badges are fully rounded pills (border-radius:999px, soft
  tinted background); buttons/inputs/cards audited for square corners.
- Nearby/paired device list dedupes to one row per physical device
  (stable id, else name + shared address, else paired-vs-connected same
  name); connected state wins, Connect still uses the paired id.
- No build/office marketing text in the UI; clean version label.
- Speaker icon tap mutes/unmutes phone sound (slash icon, "Speaker
  muted", honest diagnostic); mic icon keeps the same mute pattern.
  Mute is zero playback gain only — stream/connection stay up, volume
  is kept and restored on unmute, raising the volume slider unmutes.
  Synced with the PC as `speaker_muted` in the state message.
- Inter everywhere (bundled font in WebView UI + QR scanner hint).
