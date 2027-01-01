<p align="center">
  <img src="docs/logo.svg" width="96" height="96" alt="Lynvia logo">
</p>

<h1 align="center">Lynvia</h1>

<p align="center">
  <b>Your Android phone as a wireless microphone, speaker and touchpad for your PC — all at the same time, 24/7.</b>
</p>

<p align="center">
  <a href="https://github.com/techtimewithabir/lynvia/releases/tag/v1.0.3"><b>⬇ Download v1.0.3</b></a>
  ·
  <a href="#-app-preview">App preview</a>
  ·
  <a href="#-install">Install</a>
  ·
  <a href="#-how-pairing-works">How pairing works</a>
</p>

---

Lynvia turns the phone already in your pocket into three PC devices at once over
your home Wi-Fi:

- 🎙️ **Microphone** — your phone mic becomes a real virtual microphone on the PC,
  selectable in Discord, Zoom, Google Meet and any other app.
- 🔊 **Speaker** — PC sound plays on your phone speaker or headphones, in stereo,
  while the microphone keeps working (full duplex).
- 🖱️ **Touchpad & remote** — move, click, scroll and drag the PC cursor from your
  phone, plus a full keyboard and media remote.

Once paired, it stays connected: the PC host starts with Windows, lives in the
system tray, and the phone reconnects by itself after a restart, a Wi-Fi drop or
screen-off. No taps, no re-pairing.

## 📱 App preview

### Windows host

![Lynvia Host — Overview](docs/screenshots/windows-overview.png)

| Microphone | Speaker |
|---|---|
| ![Microphone page](docs/screenshots/windows-microphone.png) | ![Speaker page](docs/screenshots/windows-speaker.png) |

| Touchpad | Devices & pairing |
|---|---|
| ![Touchpad page](docs/screenshots/windows-touchpad.png) | ![Devices page](docs/screenshots/windows-devices.png) |

### Android app

![Lynvia Android — touchpad, remote, devices and settings](docs/screenshots/android-screens.png)

## ✨ Features

- **Three channels, one link** — microphone, speaker and touchpad/keyboard/media
  remote all live at the same time, independently switchable and mutable.
- **24/7 always-on** — host auto-starts with Windows; phone auto-reconnects
  without manual taps, even after PC restart or Wi-Fi drops.
- **Works on old PCs too** — separate installers for **32-bit and 64-bit
  Windows**. No Electron, no WebView2 — Lynvia runs where modern tools refuse to.
- **Real virtual microphone** — apps see a proper mic input (via VB-CABLE,
  fetched automatically from the official VB-Audio site during install).
  Your voice never plays out of the PC speakers unless you turn the monitor on.
- **Easy pairing** — scan a QR code, tap your PC in the nearby list, or type a
  6-digit code. Pair once; after that it just reconnects.
- **Smart connection** — finds the reachable address automatically (real LAN
  first), so VirtualBox/Tailscale adapters on the PC don't break pairing.
- **Live diagnostics** — latency, audio format, frame counters and honest
  error messages on both phone and PC when something is wrong.
- **Noise suppression** and microphone gain / speaker volume controls on the phone.

## ⬇ Download

Latest release: **[v1.0.3](https://github.com/techtimewithabir/lynvia/releases/tag/v1.0.3)**

| File | For |
|---|---|
| [Lynvia-Android-v1.0.3.apk](https://github.com/techtimewithabir/lynvia/releases/download/v1.0.3/Lynvia-Android-v1.0.3.apk) | Android phone (Android 8.0+) |
| [Lynvia-Setup-v1.0.3-64bit.exe](https://github.com/techtimewithabir/lynvia/releases/download/v1.0.3/Lynvia-Setup-v1.0.3-64bit.exe) | 64-bit Windows PC (most PCs) |
| [Lynvia-Setup-v1.0.3-32bit.exe](https://github.com/techtimewithabir/lynvia/releases/download/v1.0.3/Lynvia-Setup-v1.0.3-32bit.exe) | 32-bit Windows PC (older/office PCs) |

> Not sure which Windows you have? Settings → System → About → "System type".

## 🚀 Install

**On the PC**

1. Download the Setup EXE for your Windows (32-bit or 64-bit) and run it.
   The installer asks for administrator permission (it installs to Program
   Files and adds firewall rules for Lynvia's ports).
2. The installer is not code-signed, so Windows SmartScreen may warn you.
   Click **More info → Run anyway**.
3. During install, Lynvia downloads the **VB-CABLE** virtual audio driver from
   the official VB-Audio website and installs it silently — this is what makes
   your phone appear as a microphone in other apps. Windows may ask for one
   reboot to finish the driver install.
4. Lynvia Host starts automatically and lives in the system tray.
   "Start with Windows" is on by default.

**On the phone**

1. Download and install the APK (allow "install from this source" if Android asks).
2. Open Lynvia and allow microphone and notification permissions.
3. Make sure the phone and PC are on the **same Wi-Fi / LAN**.

**Pair them**

Open **Devices** in Lynvia Host on the PC, then on the phone either scan the QR
code, tap your PC in the nearby list, or type the 6-digit code. That's it —
from now on the phone reconnects by itself.

**Use the phone as your microphone**

In Discord / Zoom / Meet / your browser, open the microphone settings and select
**CABLE Output**. Speak into the phone — that's your PC microphone now.
Lynvia's Microphone page shows the exact device name for your PC and has a
"Test microphone" button that proves the whole path end to end.

## 🔗 How pairing works

- The PC host and phone discover each other on the local network
  (UDP announce, ports 47810–47814) — no account, no cloud server.
- Pairing (QR / nearby tap / 6-digit code) exchanges a per-device token once;
  later connections authenticate with that token automatically.
- Audio streams over UDP at 48 kHz; control and input run over a local TCP link.
- If the PC has several network adapters (Ethernet, VirtualBox, Tailscale…),
  Lynvia tries the reachable addresses in order until one answers.

Full wire protocol: [`protocol/PROTOCOL.md`](protocol/PROTOCOL.md)

## ✅ Requirements

- Windows PC — 32-bit **or** 64-bit Windows
- Android phone — Android 8.0 (API 26) or newer
- Phone and PC on the same Wi-Fi / LAN for pairing and streaming
- Administrator permission once, for the PC installer and the VB-CABLE driver

## 📝 Notes

- **Unsigned installer:** the Setup EXEs are not code-signed, so SmartScreen
  shows "Windows protected your PC" — click **More info → Run anyway**.
- **VB-CABLE:** the virtual microphone driver is donationware by VB-Audio
  (Vincent Burel) and is **not bundled** with Lynvia. Lynvia downloads it from
  the official source at install time and verifies it before installing.
  If it helps you, consider donating: https://vb-audio.com/Cable/
- **Your default devices stay yours:** driver setup records and restores your
  Windows default playback/recording devices, and Lynvia warns you with a
  one-click fix if a virtual cable ever becomes the default playback device.
- **No surprise speaker blast:** hearing yourself on the PC speakers
  ("monitor") is OFF by default.

## 🛠️ Build from source

- **Windows host** (`windows/`): Python 3.11 + PyQt5 + WASAPI loopback +
  native launcher + NSIS installer. `python3 windows/build.py` assembles the
  32-bit and 64-bit packages into `release/`. Details: [`windows/README.md`](windows/README.md)
- **Android app** (`android/`): framework-only Java + WebView UI, no Gradle.
  `./android/build_manual.sh` with JDK 17 + Android SDK 34 in
  `$LYNVIA_TOOLCHAIN`, signing with your own keystore
  (`LYNVIA_KEYSTORE_PASS` environment variable). Details: [`android/README.md`](android/README.md)
- **Protocol** (`protocol/`): the shared wire protocol both sides implement.

## 👨‍💻 Developer

**Developed by AbirBhaii** — follow TechTime With Abir for daily tech tips and
free tools: https://www.facebook.com/techtimewithabir/

⭐ If Lynvia helps you, a star on this repo means a lot.
