"""Virtual microphone (VB-CABLE) detection, routing and automatic setup.

Licensing (verified 2027-01-01 from vb-audio.com/Services/licensing.htm and
the VB-CABLE package readme): the licensing page only grants bundling /
silent-install rights for Voicemeeter Standard/Banana; the VB-CABLE readme
allows copying the package AS IS but forbids integrating it into another
software installation procedure without the author's agreement. Lynvia
therefore NEVER bundles VB-CABLE binaries. Instead it downloads the official
package from VB-Audio at install time (or on one click in the app), verifies
its pinned SHA-256, and runs VB-Audio's own setup silently as administrator.
VB-CABLE is donationware by VB-Audio (Vincent Burel) — attribution and the
donation page are shown in the installer and in the app.

Endpoint naming: we deliberately do NOT rename "CABLE Output" to
"Lynvia Microphone". The MMDevices FriendlyName registry override needs
admin, is reverted by driver reinstall/update, can desync from the device
description other apps/support see, and would hide VB-Audio's attribution.
The UI instead tells the user exactly which microphone name to select.
"""
import hashlib, json, os, struct, subprocess, sys, tempfile, time, zipfile
from urllib.parse import urlparse

VB_CABLE_URL = ("https://download.vb-audio.com/Download_CABLE/"
                "VBCABLE_Driver_Pack46.zip")
VB_CABLE_PACK = "VBCABLE_Driver_Pack46.zip (VB-CABLE Driver Pack 46)"
# SHA-256 of the official zip, fetched from download.vb-audio.com and pinned
# 2027-01-01 (1,324,680 bytes). A mismatch aborts the install: never run a
# driver setup whose bytes are not exactly what VB-Audio published.
VB_CABLE_SHA256 = ("bc44e8974191a5a2427d6c979e2dab08dbb09925f3f435dfa2f0ba"
                   "3e45b6eb90")
VB_CABLE_PAGE = "https://vb-audio.com/Cable/"
ATTRIBUTION = ("Virtual microphone by VB-CABLE, donationware by VB-Audio "
               "(Vincent Burel). Lynvia downloads it from vb-audio.com — "
               "it is not bundled. Please consider donating: " + VB_CABLE_PAGE)

# Exit codes of the --install-vmic helper (installer + in-app button).
EXIT_OK = 0            # already present, or installed and endpoints visible
EXIT_REBOOT = 2        # installed, endpoints not visible yet: reboot needed
EXIT_DOWNLOAD = 3      # download/verify failed (offline etc.): retry later
EXIT_FAILED = 4        # setup ran but failed

# Ordered virtual-cable endpoint patterns: (render-name hints, capture name
# shown to the user, kind). The phone mic is played into the RENDER endpoint;
# apps record from the matching CAPTURE endpoint. Standard VB-CABLE first.
ENDPOINT_PATTERNS = (
    (("cable input",), "CABLE Output", "vb-cable"),
    (("cable-a input",), "CABLE-A Output", "vb-cable-a"),
    (("cable-b input",), "CABLE-B Output", "vb-cable-b"),
    (("cable-c input",), "CABLE-C Output", "vb-cable-c"),
    (("cable-d input",), "CABLE-D Output", "vb-cable-d"),
    (("voicemeeter aux input", "voicemeeter vaio3 input",
      "voicemeeter input", "voicemeeter vaio"), "VoiceMeeter Output",
     "voicemeeter"),
    (("virtual speakers for audiorelay", "audiorelay virtual",
      "virtual mic for audiorelay"), "Virtual Mic for AudioRelay",
     "audiorelay"),
    (("virtual audio cable", "vb-audio virtual cable"), "CABLE Output",
     "virtual-cable"),
)

# Name fragments that mark an endpoint as a virtual cable. Such an
# endpoint must never be the Windows default playback/recording device
# (all PC sound would vanish into the cable) and must never be the
# WASAPI loopback source for "PC sound -> phone" (it would capture
# silence, or the phone's own microphone fed back).
VIRTUAL_NAME_HINTS = (
    "cable input", "cable output", "cable-a", "cable-b", "cable-c",
    "cable-d", "cable in ", "voicemeeter", "audiorelay",
    "virtual audio cable", "vb-audio", "virtual speakers",
    "virtual mic", "virtual microphone",
)

def is_virtual_endpoint_name(name):
    low = str(name or "").lower().replace(" [loopback]", "").strip()
    return any(h in low for h in VIRTUAL_NAME_HINTS)

def is_vb_cable_kind(kind):
    """True for a real VB-CABLE endpoint (standard or A-D). Only this
    satisfies Lynvia's virtual-microphone requirement: an AudioRelay /
    VoiceMeeter endpoint left over from another app does NOT — on the
    real v1.0.1 test PC, AudioRelay's endpoint made the installer skip
    VB-CABLE entirely and the phone mic played into a dead endpoint
    whose routing app was not running (silent failure)."""
    return str(kind or "").startswith("vb-cable")

def is_official_url(url):
    """Only ever download the driver from VB-Audio's own hosts over HTTPS."""
    try:
        u = urlparse(url)
    except ValueError:
        return False
    return (u.scheme == "https"
            and u.hostname in ("download.vb-audio.com", "vb-audio.com",
                               "www.vb-audio.com")
            and u.path.endswith(".zip"))

def _name(dev):
    return dev["name"] if isinstance(dev, dict) else str(dev)

def detect_virtual_mic(outputs, inputs=None):
    """Find a usable virtual-cable render endpoint in a device list.

    outputs/inputs: dicts with at least {"name": ...} (inputs optional; when
    given, the capture name is matched to the real recording endpoint so the
    UI shows exactly what muse.ai/Discord/Zoom will list).
    Returns {"render": dev, "render_name": str, "capture_name": str,
    "kind": str} or None."""
    outs = list(outputs or [])
    for hints, capture, kind in ENDPOINT_PATTERNS:
        for dev in outs:
            low = _name(dev).lower()
            if any(h in low for h in hints):
                # "CABLE-A Input" must not satisfy the standard pattern and
                # vice versa: hints above are already mutually exclusive,
                # except generic fallbacks which run last on purpose.
                cap = capture
                cap_dev = None
                if inputs:
                    want = capture.lower()
                    match = next((d for d in inputs
                                  if want in _name(d).lower()), None)
                    if match is not None:
                        cap = _name(match)
                        cap_dev = match
                return {"render": dev, "render_name": _name(dev),
                        "capture": cap_dev, "capture_name": cap,
                        "kind": kind,
                        "is_vb_cable": is_vb_cable_kind(kind)}
    return None

def resolve_routing(settings, outputs, inputs=None, default_output=None):
    """Pure mic-routing decision. Returns dict:
    targets: [(device_dict, role)] role in {"cable","monitor","device"}
    mode: "cable"|"cable+monitor"|"monitor"|"device"|"off"|"none"
    cable: detect_virtual_mic() result or None
    status: honest one-line text for the UI.

    Rules (v1.0.1, real-device complaint): automatic routing plays the phone
    mic ONLY into the virtual cable. PC speakers are used only when the user
    explicitly turned monitor on in v1.0.1 (monitor_speakers opt-in) or
    explicitly picked that device. No cable + monitor off = silence on the
    speakers (level meter still moves), never a surprise blast."""
    settings = settings or {}
    route = settings.get("mic_route", "auto")
    cable = detect_virtual_mic(outputs, inputs)
    monitor = bool(settings.get("monitor_speakers")) and \
        bool(settings.get("monitor_optin_v101"))
    if route == "off":
        return {"targets": [], "mode": "off", "cable": cable,
                "status": "Mic output off — phone mic is received but not "
                          "played anywhere"}
    stale_note = ""
    if route.startswith("device:"):
        name = route[7:]
        dev = next((o for o in (outputs or []) if _name(o) == name), None)
        if dev is not None:
            return {"targets": [(dev, "device")], "mode": "device",
                    "cable": cable, "status": "Phone mic → %s" % name}
        # A stale picked device (renamed Bluetooth headset, unplugged
        # speakers) must not silently swallow the microphone: fall back
        # to automatic virtual-microphone routing and say so.
        stale_note = ("Selected output %r is not present — using automatic "
                      "routing instead. " % name)
    # automatic
    targets = []
    if cable:
        targets.append((cable["render"], "cable"))
    if monitor:
        # Monitor plays on a REAL output only. If the Windows default
        # playback device is the virtual cable itself (the v1.0.1
        # "sound ashena" state), monitoring into it would duplicate the
        # mic into the cable and still be inaudible: pick the first
        # real output instead.
        dev = None
        if default_output is not None and \
                not is_virtual_endpoint_name(_name(default_output)):
            dname = _name(default_output)
            dev = next((o for o in (outputs or []) if _name(o) == dname),
                       None)
        if dev is None:
            dev = next((o for o in (outputs or [])
                        if not is_virtual_endpoint_name(_name(o))), None)
        if dev is not None and (not cable
                                or _name(dev) != cable["render_name"]):
            targets.append((dev, "monitor"))
    if cable and len(targets) > 1:
        mode = "cable+monitor"
        status = ("Phone mic → %s · In muse.ai / Discord / Zoom select "
                  "microphone: %s · speaker monitor ON (you will hear "
                  "yourself)" % (cable["render_name"], cable["capture_name"]))
    elif cable:
        mode = "cable"
        status = ("Phone mic → %s · In muse.ai / Discord / Zoom select "
                  "microphone: %s"
                  % (cable["render_name"], cable["capture_name"]))
    elif targets:
        mode = "monitor"
        status = ("Speaker monitor ON (%s) — virtual microphone not "
                  "installed, so muse.ai/Discord/Zoom cannot hear the phone "
                  "yet. Install it from the Microphone page."
                  % _name(targets[0][0]))
    else:
        mode = "none"
        status = ("Virtual microphone not installed — phone mic is NOT "
                  "played on your speakers. Press “Install virtual "
                  "microphone” below (automatic, one click).")
    if cable and not cable.get("is_vb_cable"):
        # Fallback endpoint from another app (AudioRelay/VoiceMeeter):
        # it only routes while that app/driver path is alive, which is
        # exactly how v1.0.1 failed silently. Use it for now, but say
        # plainly that VB-CABLE is still required and being installed.
        status = ("WARNING: only a %s endpoint (%s) was found — it does "
                  "not route unless that app is running. Lynvia still "
                  "needs VB-CABLE: press “Install virtual microphone”. %s"
                  % (cable["kind"], cable["render_name"], status))
    return {"targets": targets, "mode": mode, "cable": cable,
            "status": stale_note + status}

# ---------- Windows endpoint detection via registry (no PyAudio needed) ----------
_MMDEVICES = (r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio")
# DEVPKEY_Device_DeviceDesc (,2) is e.g. "CABLE Input"; the FriendlyName
# (,14) is "CABLE Input (VB-Audio Virtual Cable)" — the name PyAudio /
# muse.ai / Discord show. Read both; prefer the friendly name.
_DESC = "{a45c254e-df1c-4efd-8020-67d146a850e0},2"
_FRIENDLY = "{a45c254e-df1c-4efd-8020-67d146a850e0},14"

def _registry_names(flow):
    """Active endpoints of one flow as {"id", "name", "desc"} dicts.
    The full WASAPI endpoint ID is {0.0.<0 render|1 capture>.00000000}
    .{guid} where guid is the MMDevices subkey name — exactly what
    IPolicyConfig.SetDefaultEndpoint needs."""
    names = []
    try:
        import winreg
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                              _MMDEVICES + "\\" + flow)
    except (ImportError, OSError):
        return names
    flow_digit = "0" if flow == "Render" else "1"
    try:
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(root, i); i += 1
            except OSError:
                break
            try:
                key = winreg.OpenKey(root, sub)
                state, _ = winreg.QueryValueEx(key, "DeviceState")
                if state != 1:  # 1 = active
                    continue
                props = winreg.OpenKey(key, "Properties")
                def _prop(prop):
                    try:
                        value, _ = winreg.QueryValueEx(props, prop)
                        return str(value) if value else ""
                    except OSError:
                        return ""
                desc = _prop(_DESC)
                name = _prop(_FRIENDLY) or desc
                if name:
                    names.append({
                        "id": "{0.0.%s.00000000}.%s" % (flow_digit, sub),
                        "name": name, "desc": desc})
            except OSError:
                continue
    finally:
        root.Close()
    return names

def registry_endpoints():
    """({"id","name","desc"} render list, capture list) from MMDevices;
    ([], []) off Windows. This sees endpoints the moment the driver /
    Audiosrv creates them, even when a long-running PyAudio instance
    still holds its startup snapshot — the host compares the two and
    re-enumerates PyAudio when they disagree."""
    if os.name != "nt":
        return [], []
    return _registry_names("Render"), _registry_names("Capture")

def cable_present_registry():
    renders, captures = registry_endpoints()
    return detect_virtual_mic(renders, captures)

# ---------- download + silent install (admin) ----------
def is_admin():
    if os.name != "nt":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False

def setup_exe_name(bits=None):
    bits = bits or (64 if struct.calcsize("P") == 8 else 32)
    return "VBCABLE_Setup_x64.exe" if bits == 64 else "VBCABLE_Setup.exe"

def download_package(dest_zip, log=lambda m: None, url=VB_CABLE_URL,
                     opener=None):
    """Download the official zip and verify the pinned SHA-256.
    Raises ValueError/OSError on any problem; never returns unverified."""
    if not is_official_url(url):
        raise ValueError("refusing non-official VB-CABLE URL: %s" % url)
    log("downloading %s from %s" % (VB_CABLE_PACK, url))
    if opener is None:
        import urllib.request
        req = urllib.request.Request(
            url, headers={"User-Agent": "Lynvia/1.0.3 (+https://vb-audio.com/Cable/)"})
        opener = lambda: urllib.request.urlopen(req, timeout=60)
    h = hashlib.sha256(); total = 0
    with opener() as resp, open(dest_zip, "wb") as f:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            h.update(chunk); total += len(chunk); f.write(chunk)
    digest = h.hexdigest()
    log("downloaded %d bytes, sha256 %s" % (total, digest))
    if digest != VB_CABLE_SHA256:
        raise ValueError("SHA-256 mismatch (got %s, pinned %s) — refusing "
                         "to run an unverified driver setup; get VB-CABLE "
                         "from %s" % (digest, VB_CABLE_SHA256, VB_CABLE_PAGE))
    return digest

def verify_signer(exe_path, log=lambda m: None, runner=None):
    """Best-effort Authenticode check via PowerShell: the setup must be
    signed by VB-Audio / Vincent Burel. Returns True/False/None(unknown).
    The pinned zip hash is the hard gate; this is defence in depth."""
    if os.name != "nt":
        return None
    runner = runner or subprocess.run
    ps = ("$s=Get-AuthenticodeSignature -LiteralPath '%s';"
          "Write-Output ($s.Status.ToString()+'|'+$s.SignerCertificate.Subject)"
          % exe_path.replace("'", "''"))
    try:
        out = runner(["powershell.exe", "-NoProfile", "-ExecutionPolicy",
                      "Bypass", "-Command", ps],
                     capture_output=True, text=True, timeout=60)
        text = (out.stdout or "").strip()
    except Exception as e:
        log("signer check unavailable: %s" % e)
        return None
    log("setup signature: %s" % text)
    low = text.lower()
    if "valid" in low and ("vb-audio" in low or "burel" in low):
        return True
    if text:
        return False
    return None

def restart_audio_service(log=lambda m: None, runner=None):
    runner = runner or subprocess.run
    for cmd in (["net", "stop", "Audiosrv", "/y"],
                ["net", "start", "Audiosrv"]):
        try:
            r = runner(cmd, capture_output=True, text=True, timeout=60)
            log("%s -> %s" % (" ".join(cmd), (r.stdout or r.stderr or "")
                              .strip()[:200]))
        except Exception as e:
            log("audio service restart step failed: %s" % e)

def install_virtual_mic(log=lambda m: None, bits=None, workdir=None,
                        detect=None, downloader=None, runner=None,
                        signer_check=None, restart=None, sleep=time.sleep,
                        default_guard=None, data_dir=None):
    """Full automatic setup. Returns (exit_code, message). Assumes admin
    (installer is elevated; the in-app button relaunches elevated).
    Skips the download only when a real VB-CABLE endpoint exists — an
    AudioRelay/VoiceMeeter leftover does NOT skip it (v1.0.1 silent
    failure: AudioRelay present, VB-CABLE never installed, phone mic
    played into a dead endpoint).

    Default-device protection: the user's default playback/recording
    endpoints are snapshotted before VB-Audio's setup runs and restored
    afterwards, so CABLE Input/Output can never become the Windows
    default and swallow all PC sound."""
    detect = detect or cable_present_registry
    if default_guard is None and os.name == "nt":
        try:
            from lynvia_windefault import DefaultDeviceGuard
            default_guard = DefaultDeviceGuard(log=log, data_dir=data_dir)
        except Exception as e:
            log("default-device guard unavailable: %s" % e)
    found = detect()
    if found and is_vb_cable_kind(found.get("kind")):
        msg = ("Virtual microphone already installed: %s → select "
               "microphone: %s" % (found["render_name"],
                                    found["capture_name"]))
        log(msg)
        if default_guard is not None:
            # Upgrade path: a previous install may already have left a
            # virtual cable as the Windows default. Fix it now.
            try:
                ok, notes, _after = default_guard.enforce_real_defaults()
                if notes:
                    msg += " " + " ".join(notes)
                if not ok:
                    log("default-device enforcement incomplete: %s" % notes)
            except Exception as e:
                log("default-device enforcement failed: %s" % e)
        return EXIT_OK, msg
    if found:
        log("only a %s endpoint (%s) is present — that does not satisfy "
            "Lynvia (it routes only while that app runs); installing "
            "VB-CABLE anyway" % (found.get("kind"), found.get("render_name")))
    before_defaults = None
    if default_guard is not None:
        try:
            before_defaults = default_guard.snapshot()
        except Exception as e:
            log("default-device snapshot failed: %s" % e)
    workdir = workdir or tempfile.mkdtemp(prefix="lynvia-vbcable-")
    os.makedirs(workdir, exist_ok=True)
    zip_path = os.path.join(workdir, VB_CABLE_PACK.split(" ")[0])
    try:
        (downloader or (lambda dest: download_package(dest, log)))(zip_path)
    except Exception as e:
        msg = ("Could not download VB-CABLE from vb-audio.com (%s). Lynvia "
               "is installed; press “Install virtual microphone” in the "
               "Microphone page when you are online." % e)
        log(msg)
        return EXIT_DOWNLOAD, msg
    try:
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(workdir)
    except Exception as e:
        msg = "Downloaded VB-CABLE package could not be extracted: %s" % e
        log(msg)
        return EXIT_FAILED, msg
    exe = os.path.join(workdir, setup_exe_name(bits))
    if not os.path.isfile(exe):
        msg = "VB-CABLE setup not found in package: %s" % exe
        log(msg)
        return EXIT_FAILED, msg
    signed = (signer_check or (lambda p: verify_signer(p, log)))(exe)
    if signed is False:
        msg = ("VB-CABLE setup signature is not VB-Audio's — refusing to "
               "run it. Get VB-CABLE from %s" % VB_CABLE_PAGE)
        log(msg)
        return EXIT_FAILED, msg
    # VB-Audio's own silent install flags: -i install, -h hidden.
    log("running %s -i -h (silent, administrator)" % os.path.basename(exe))
    runner = runner or subprocess.run
    try:
        r = runner([exe, "-i", "-h"], capture_output=True, text=True,
                   timeout=300)
        log("VB-CABLE setup exit code %s" % r.returncode)
    except Exception as e:
        msg = "VB-CABLE setup could not run: %s" % e
        log(msg)
        return EXIT_FAILED, msg
    (restart or (lambda: restart_audio_service(log)))()
    # Restore the user's default playback/recording devices NOW: the
    # driver install + Audiosrv restart is exactly when Windows can
    # promote CABLE Input/Output to default and kill all PC sound.
    default_notes = []
    if default_guard is not None:
        try:
            _ok, default_notes = default_guard.restore(before_defaults or {})
        except Exception as e:
            log("default-device restore failed: %s" % e)
            default_notes = ["Default-device restore failed (%s) — check "
                             "Windows Sound settings: a virtual cable "
                             "must not be the default device." % e]
    for _ in range(15):  # endpoints can take a few seconds to appear
        found = detect()
        if found and is_vb_cable_kind(found.get("kind")):
            msg = ("Virtual microphone installed: %s → in muse.ai / "
                   "Discord / Zoom select microphone: %s. Your default "
                   "playback/recording devices were kept unchanged."
                   % (found["render_name"], found["capture_name"]))
            if default_notes:
                msg += " " + " ".join(default_notes)
            log(msg)
            return EXIT_OK, msg
        sleep(1.0)
    msg = ("VB-CABLE installed. VB-Audio says a reboot finalizes the "
           "driver — restart the PC, then in muse.ai / Discord / Zoom "
           "select microphone: CABLE Output. Your default "
           "playback/recording devices were kept unchanged.")
    if default_notes:
        msg += " " + " ".join(default_notes)
    log(msg)
    return EXIT_REBOOT, msg

def write_result(path, code, message):
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"code": code, "message": message, "ts": time.time()}, f)
    except OSError:
        pass

def read_result(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None

def request_install_elevated(result_path, log=lambda m: None):
    """In-app one-click path: relaunch this app's helper elevated (UAC).
    Returns True if the elevated helper was started."""
    if os.name != "nt":
        log("virtual mic install is Windows-only")
        return False
    app_dir = os.path.dirname(os.path.abspath(__file__))
    main = os.path.join(app_dir, "main.pyw")
    pythonw = os.path.join(os.path.dirname(app_dir), "runtime", "pythonw.exe")
    if not os.path.isfile(pythonw):
        pythonw = sys.executable
    params = '"%s" --install-vmic --result-file "%s"' % (main, result_path)
    try:
        import ctypes
        rc = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", pythonw, params, app_dir, 0)  # SW_HIDE
        log("elevated virtual-mic helper launch rc=%s" % rc)
        return rc > 32
    except Exception as e:
        log("could not start elevated helper: %s" % e)
        return False

def default_data_dir():
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")),
                            "Lynvia")
    return os.path.join(os.path.expanduser("~"), ".lynvia")

def helper_main(argv, log=lambda m: None):
    """--install-vmic entry (installer, already elevated / UAC helper).
    Every step is appended to %APPDATA%\\Lynvia\\lynvia.log and the result
    is ALSO written to %APPDATA%\\Lynvia\\vmic_install_result.json, so the
    host can show reboot-needed / offline / failed state honestly even
    when the installer ran the helper (its $TEMP result was invisible
    to the app in v1.0.1)."""
    result_path = None
    if "--result-file" in argv:
        result_path = argv[argv.index("--result-file") + 1]
    data_dir = default_data_dir()
    if "--data-dir" in argv:
        data_dir = argv[argv.index("--data-dir") + 1]
    def file_log(msg):
        log(msg)
        try:
            os.makedirs(data_dir, exist_ok=True)
            with open(os.path.join(data_dir, "lynvia.log"), "a",
                      encoding="utf-8") as f:
                f.write("%s [vmic-helper] %s\n"
                        % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
        except OSError:
            pass
    def finish(code, msg):
        write_result(result_path, code, msg)
        write_result(os.path.join(data_dir, "vmic_install_result.json"),
                     code, msg)
        return code
    if os.name != "nt":
        msg = "Virtual microphone setup is Windows-only."
        file_log(msg)
        return finish(EXIT_FAILED, msg)
    if not is_admin():
        msg = "Virtual microphone setup needs administrator rights."
        file_log(msg)
        return finish(EXIT_FAILED, msg)
    code, msg = install_virtual_mic(log=file_log, data_dir=data_dir)
    return finish(code, msg)
