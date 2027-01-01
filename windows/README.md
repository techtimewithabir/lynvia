# Lynvia — Windows Host v1.0.3

Phone microphone + PC speaker + touchpad/keyboard/media, all at once, 24/7.
Runs on 32-bit and 64-bit Windows (separate installers).

## Install
- Office/older PC (32-bit Windows): `Lynvia-Setup-v1.0.3-32bit.exe`
- Home PC (64-bit Windows): `Lynvia-Setup-v1.0.3-64bit.exe`
- Installer asks for administrator (Program Files + firewall rules for
  Lynvia ports 47810–47814, profile=any so Public-classified LANs and
  Tailscale work). Unsigned build:
  SmartScreen may warn — "More info" → "Run anyway".
- "Start with Windows" is on by default; the host lives in the system tray.
- Settings/pairings: `%APPDATA%\Lynvia` (kept across upgrade/uninstall).
  Log: `%APPDATA%\Lynvia\lynvia.log` (path copyable in Settings).

## Pair
Open Devices in Lynvia Host, scan the QR with the Lynvia phone app (same
Wi-Fi) or type the 6-digit code. After pairing, the phone reconnects by
itself — no taps, even after PC restart or Wi-Fi drop.

## Use the phone as a microphone in muse.ai/Discord/Zoom
Automatic — no manual download hunt. The installer (and, if you were
offline, the "Install virtual microphone" button in Lynvia → Microphone;
the host also retries automatically every 6 hours while VB-CABLE is
missing) downloads VB-CABLE Driver Pack 46 from vb-audio.com, verifies
its pinned SHA-256, installs it silently as administrator, restarts the
Windows Audio service, and offers the one reboot VB-Audio requires to
finalize the driver. The download is skipped only when VB-CABLE itself
already exists — an AudioRelay/VoiceMeeter endpoint left over from
another app does NOT count (it only routes while that app runs; that
was the v1.0.1 silent failure).
Your Windows default playback/recording devices are recorded before
driver setup and restored after, so the driver install never changes
either default. If a virtual cable ever becomes the default PLAYBACK
device anyway (PC sound would vanish into the cable), Lynvia shows a
dismissible warning with a one-click "Fix default device" button
(Overview/Microphone/Speaker pages) that restores your real playback
device only — your recording default is your own choice (a virtual
microphone there is fine) and is never bannered or changed.
Clicking the speaker icon (Overview/Speaker page) mutes phone sound
without stopping the stream; clicking the mic icon mutes the
microphone. Unmute restores the previous volume.
Mic and speaker work together (full duplex): phone mic → CABLE Input in
the endpoint's native format while PC sound is captured from a real
output device (never the virtual cable) and streamed to the phone.
Press "Test microphone" in Lynvia → Microphone to prove the path: a
test tone is played into CABLE Input and read back from CABLE Output;
PASS/FAIL is shown in the app and written to the log. Devices are
re-enumerated live, so a driver installed while Lynvia is running (or
an audio-service restart) is picked up without restarting Lynvia.
Then in muse.ai / Discord / Zoom select microphone: **CABLE Output**
(the Microphone page shows the exact name for your PC).
Speaker monitor is OFF by default: your voice never plays on the PC
speakers unless you turn "Hear myself on PC speakers (monitor)" on
yourself. No virtual cable + monitor off = silence on speakers (the level
meter still moves), never a surprise blast.
VB-CABLE is donationware by VB-Audio (Vincent Burel) and is NOT bundled
with Lynvia — its licence forbids integrating the package into another
installation procedure without the author's agreement, so Lynvia fetches
it from the official source at install time. Please consider donating:
https://vb-audio.com/Cable/

## Stack / 32-bit justification
Python 3.11.9 embeddable (official win32 + amd64 builds) + PyQt5 5.15.11
(abi3 win32/amd64 wheels, Qt 5.15.2) + PyAudioWPatch 0.2.12.9 (cp311
win32/amd64, WASAPI loopback) + ctypes SendInput + native mingw launcher
(watchdog: restarts host after crash, stops on clean quit) + NSIS installer.
No Electron/WebView2/Qt6 (none of those support 32-bit Windows). Inter font
bundled. QR via segno (pure Python, BSD).

## Protocol notes (matched with Android)
- Audio header 12 bytes: `LY` + stream + pad + seq u32 BE + ts u32 BE;
  payload length from datagram size.
- Letter keycodes (`L/D/S/V` with mods) map to VK_<letter>.
- Scroll: natural by default — finger down (dy>0) gives positive wheel so
  content follows the finger; "Classic" in Touchpad settings inverts.

## Build / test
- `python3 build.py` — downloads cached in `build/`, assembles
  `build/dist-win32|amd64`, writes installers to `../release/`.
- `python3 tests/test_vmic.py` — virtual-mic routing/monitor/migration,
  download validation, mocked install flow, default-device protection,
  native-format conversion, speaker-source routing, re-enumeration,
  mocked tone self-test, package audit (no bundled VB-CABLE binaries).
- `python3 tests/sim_phone.py` — simulated phone: TCP control over real
  loopback; UDP handlers in-process (this VM blocks UDP sendto).
- Screenshots of every page: `../docs/screenshots/`.
