"""Lynvia Host entry point. Modes:
  (default)        desktop window + tray
  --hidden         start in tray only (Windows autostart)
  --headless       core only, no window (protocol tests)
  --data-dir DIR   settings/log location (default %APPDATA%\\Lynvia)
  --screenshot DIR render every page to PNG and exit (layout proof)
  --install-vmic   download VB-CABLE from vb-audio.com + silent admin install
                   (installer / in-app one-click helper; exit 0 ok,
                   2 reboot needed, 3 download failed, 4 failed;
                   snapshots + restores Windows default devices)
  --test-microphone  tone into CABLE Input, read back CABLE Output;
                   exit 0 PASS, 1 FAIL (support self-check)
  --fix-defaults   restore a real Windows default PLAYBACK device if
                   a virtual cable took over (recording default is
                   never touched); exit 0 ok
Exit code 0 = clean quit (launcher stops); nonzero = crash (launcher restarts)."""
import os, socket, sys, threading, time, traceback

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

from lynvia_core import Host, VERSION, arch_label
from lynvia_input import InputApplier
from lynvia_audio import AudioManager

INSTANCE_PORT = 47819

def set_autostart(enabled, log=lambda m: None):
    if os.name != "nt":
        return
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Run",
                             0, winreg.KEY_SET_VALUE)
        if enabled:
            exe = os.path.join(os.path.dirname(APP_DIR), "Lynvia.exe")
            winreg.SetValueEx(key, "Lynvia", 0, winreg.REG_SZ,
                              '"%s" --hidden' % exe)
        else:
            try: winreg.DeleteValue(key, "Lynvia")
            except FileNotFoundError: pass
        winreg.CloseKey(key)
    except OSError as e:
        log("autostart update failed: %s" % e)

def single_instance(on_show):
    """Returns True if we are the first instance. A second launch asks the
    first to show its window, then exits cleanly."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        srv.bind(("127.0.0.1", INSTANCE_PORT)); srv.listen(2)
    except OSError:
        try:
            c = socket.create_connection(("127.0.0.1", INSTANCE_PORT), timeout=2)
            c.sendall(b"show"); c.close()
        except OSError:
            pass
        return False
    def loop():
        while True:
            try:
                conn, _ = srv.accept(); conn.recv(64); conn.close(); on_show()
            except OSError:
                return
    threading.Thread(target=loop, daemon=True).start()
    return True

def main(argv):
    args = argv[1:]
    if "--install-vmic" in args:
        from lynvia_vmic import helper_main
        return helper_main(args, log=lambda m: print(m, flush=True))
    data_dir = None
    if "--data-dir" in args:
        data_dir = args[args.index("--data-dir") + 1]
    applier = InputApplier()
    host = Host(data_dir=data_dir, input_applier=applier)
    applier.log = host.log
    audio = AudioManager(host)
    if "--fix-defaults" in args:
        ok, messages = audio.fix_default_devices()
        for m in messages:
            print(m, flush=True)
        print("default devices %s" % ("OK" if ok else "STILL WRONG"),
              flush=True)
        audio.stop()
        return 0 if ok else 1
    if "--test-microphone" in args:
        result = audio.test_microphone()
        print("microphone self-test %s: %s"
              % (result["state"].upper(), result["message"]), flush=True)
        audio.stop()
        return 0 if result["state"] == "pass" else 1
    host.start(); audio.start()
    if host.settings.get("start_with_windows"):
        set_autostart(True, host.log)

    if "--headless" in args:
        host.log("headless mode; pair code %s" % host.pair_code)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        audio.stop(); host.stop()
        return 0

    # Qt plugin path inside the packaged runtime
    for cand in (os.path.join(sys.prefix, "Lib", "site-packages", "PyQt5", "Qt5",
                              "plugins"),
                 os.path.join(APP_DIR, "..", "runtime", "Lib", "site-packages",
                              "PyQt5", "Qt5", "plugins")):
        if os.path.isdir(cand):
            os.environ.setdefault("QT_PLUGIN_PATH", os.path.abspath(cand))
            break
    from PyQt5.QtWidgets import QApplication
    from PyQt5.QtCore import QTimer
    from lynvia_ui import MainWindow, load_inter
    app = QApplication(argv)
    app.setApplicationName("Lynvia Host")
    app.setQuitOnLastWindowClosed(False)
    load_inter(APP_DIR)

    holder = {}
    def show():
        w = holder.get("win")
        if w:
            QTimer.singleShot(0, w.show_window)
    if "--screenshot" not in args and not single_instance(show):
        host.log("another instance is running; asked it to show")
        audio.stop(); host.stop()
        return 0

    def quit_app():
        holder["win"]._quitting = True
        audio.stop(); host.stop(); app.quit()
    win = MainWindow(host, audio, quit_app,
                     lambda v: set_autostart(v, host.log))
    holder["win"] = win
    if "--hidden" in args:
        win.hide()
    else:
        win.show()

    if "--screenshot" in args:
        out = args[args.index("--screenshot") + 1]
        os.makedirs(out, exist_ok=True)
        delay = 500
        if "--screenshot-delay" in args:
            delay = int(args[args.index("--screenshot-delay") + 1]) * 1000
        pages = ["overview", "mic", "speaker", "touchpad", "devices", "settings"]
        def shoot(i=0):
            if i >= len(pages):
                quit_app(); return
            win.select_page(pages[i]); win.refresh()
            QTimer.singleShot(800, lambda: (
                win.grab().save(os.path.join(out, pages[i] + ".png")), shoot(i + 1)))
        QTimer.singleShot(delay, shoot)
    return app.exec_()

if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Exception:
        try:
            from lynvia_core import default_data_dir
            d = default_data_dir(); os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "crash.log"), "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S\n"))
                traceback.print_exc(file=f)
        except Exception:
            pass
        raise
