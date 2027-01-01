#!/usr/bin/env python3
"""Assemble Lynvia Windows packages (32-bit + 64-bit) and NSIS installers.
Downloads are cached in build/ (Python 3.11.9 embeddable + wheels).
Output: build/dist-win32, build/dist-amd64,
        release/Lynvia-Setup-v1.0.3-{32,64}bit.exe (override with
        the LYNVIA_RELEASE_DIR environment variable)"""
import os, shutil, struct, subprocess, sys, zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(ROOT, "build")
SRC = os.path.join(ROOT, "src")
OUT = os.environ.get("LYNVIA_RELEASE_DIR",
                     os.path.join(os.path.dirname(ROOT), "release"))
VERSION = "1.0.3"

QT_BIN_KEEP = {"Qt5Core.dll", "Qt5Gui.dll", "Qt5Widgets.dll", "Qt5Svg.dll",
               "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
               "vcruntime140.dll", "concrt140.dll", "libEGL.dll", "libGLESv2.dll",
               "opengl32sw.dll", "d3dcompiler_47.dll"}
PYQT_KEEP_PYD = ("QtCore", "QtGui", "QtWidgets", "sip")
PLUGIN_KEEP = {"platforms/qwindows.dll", "styles/qwindowsvistastyle.dll",
               "imageformats/qico.dll", "imageformats/qjpeg.dll",
               "imageformats/qpng.dll"}

def run(cmd, **kw):
    print("+", " ".join(cmd))
    subprocess.run(cmd, check=True, **kw)

def make_icon(path):
    """Lynvia Via Path logo (option 3, final choice 2027-01-01): navy
    rounded tile, purple S-curve route, white node at each end.
    Geometry matches docs/logo.svg; stroke/nodes
    thickened at <=32 px so the route reads at tray size. PNG-in-ICO,
    used for Lynvia.exe, installer, uninstaller and shortcuts."""
    _pyqt = os.environ.get("PYQT5_LINUX_PATH")
    if _pyqt:
        sys.path.insert(0, _pyqt)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt5.QtWidgets import QApplication
    from PyQt5.QtGui import QPixmap, QPainter, QColor, QPen, QPainterPath
    from PyQt5.QtCore import Qt, QRectF, QBuffer, QIODevice, QPointF
    app = QApplication([])
    entries = []
    for size in (16, 24, 32, 48, 64, 128, 256):
        pm = QPixmap(size, size); pm.fill(Qt.transparent)
        p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing)
        s = size / 100.0
        p.setBrush(QColor("#0e1628")); p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(0, 0, size, size), 24 * s, 24 * s)
        small = size <= 32
        pen = QPen(QColor("#6558e8"), (13 if small else 10) * s)
        pen.setCapStyle(Qt.RoundCap); p.setPen(pen); p.setBrush(Qt.NoBrush)
        route = QPainterPath()
        route.moveTo(28 * s, 74 * s)
        route.cubicTo(28 * s, 50 * s, 72 * s, 50 * s, 72 * s, 26 * s)
        p.drawPath(route)
        r = (10.5 if small else 9) * s
        p.setPen(Qt.NoPen); p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QPointF(28 * s, 74 * s), r, r)
        p.drawEllipse(QPointF(72 * s, 26 * s), r, r)
        p.end()
        buf = QBuffer(); buf.open(QIODevice.WriteOnly)
        pm.save(buf, "PNG"); entries.append((size, bytes(buf.data())))
    with open(path, "wb") as f:
        f.write(struct.pack("<HHH", 0, 1, len(entries)))
        offset = 6 + 16 * len(entries)
        for size, data in entries:
            f.write(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0,
                                1, 32, len(data), offset))
            offset += len(data)
        for _, data in entries:
            f.write(data)
    print("icon:", path, os.path.getsize(path), "bytes")

def extract_wheel(wheel, dest):
    with zipfile.ZipFile(wheel) as z:
        for name in z.namelist():
            if name.endswith("/") or ".dist-info/" in name:
                if "LICENSE" not in name and "METADATA" not in name:
                    continue
            parts = name.replace("\\", "/")
            if parts.startswith("PyQt5/Qt5/qml/") or \
               parts.startswith("PyQt5/Qt5/translations/"):
                continue
            if parts.startswith("PyQt5/Qt5/bin/") and \
               os.path.basename(parts) not in QT_BIN_KEEP:
                continue
            if parts.startswith("PyQt5/Qt5/plugins/") and \
               parts[len("PyQt5/Qt5/plugins/"):] not in PLUGIN_KEEP:
                continue
            if parts.startswith("PyQt5/") and parts.endswith(".pyd") and \
               not os.path.basename(parts).startswith(PYQT_KEEP_PYD):
                continue
            if parts.startswith("PyQt5/uic/") or "/__pycache__/" in parts:
                continue
            target = os.path.join(dest, parts)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(name) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)

def assemble(arch, mingw, bits):
    dist = os.path.join(BUILD, "dist-" + arch)
    if os.path.exists(dist):
        shutil.rmtree(dist)
    runtime = os.path.join(dist, "runtime")
    os.makedirs(runtime)
    with zipfile.ZipFile(os.path.join(BUILD, "py311-%s.zip" % arch)) as z:
        z.extractall(runtime)
    # embeddable ._pth: stdlib zip + site-packages + app folder, site enabled
    with open(os.path.join(runtime, "python311._pth"), "w") as f:
        f.write("python311.zip\n.\nLib\\site-packages\n..\\app\nimport site\n")
    site_packages = os.path.join(runtime, "Lib", "site-packages")
    os.makedirs(site_packages)
    wheels_dir = os.path.join(BUILD, "wheels-" + arch)
    for wheel in sorted(os.listdir(wheels_dir)):
        print("wheel", arch, wheel)
        extract_wheel(os.path.join(wheels_dir, wheel), site_packages)
    # Qt plugin path config next to pythonw
    with open(os.path.join(runtime, "qt.conf"), "w") as f:
        f.write("[Paths]\nPlugins = Lib/site-packages/PyQt5/Qt5/plugins\n")
    # app sources
    app = os.path.join(dist, "app")
    shutil.copytree(os.path.join(SRC, "app"), app,
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(os.path.join(BUILD, "lynvia.ico"), os.path.join(dist, "lynvia.ico"))
    # launcher
    run([mingw, "-O2", "-mwindows", "-municode", "-static", "-static-libgcc",
         "-static-libstdc++", os.path.join(SRC, "launcher.cpp"),
         "-o", os.path.join(dist, "Lynvia.exe"), "-lshell32"])
    # embed icon into launcher via windres would need .rc; NSIS shortcut icon
    # uses lynvia.ico. Also compile resource if windres exists.
    windres = mingw.replace("g++", "windres")
    if shutil.which(windres):
        rc = os.path.join(BUILD, "launcher-%s.rc" % arch)
        with open(rc, "w") as f:
            f.write('1 ICON "%s"\n' % os.path.join(BUILD, "lynvia.ico"))
        obj = os.path.join(BUILD, "launcher-%s-res.o" % arch)
        run([windres, rc, "-O", "coff", "-o", obj])
        run([mingw, "-O2", "-mwindows", "-municode", "-static", "-static-libgcc",
             "-static-libstdc++", os.path.join(SRC, "launcher.cpp"), obj,
             "-o", os.path.join(dist, "Lynvia.exe"), "-lshell32"])
    total = sum(os.path.getsize(os.path.join(dp, f))
                for dp, _, fs in os.walk(dist) for f in fs)
    print("dist-%s: %.1f MB" % (arch, total / 1048576))
    return dist

def nsis(arch, bits):
    dist = os.path.join(BUILD, "dist-" + arch)
    outfile = os.path.join(OUT, "Lynvia-Setup-v%s-%dbit.exe" % (VERSION, bits))
    os.makedirs(OUT, exist_ok=True)
    run(["makensis", "-V2",
         "-DARCH=%s" % arch, "-DBITS=%d" % bits,
         "-DDIST=%s" % dist, "-DOUTFILE=%s" % outfile,
         os.path.join(ROOT, "installer.nsi")])
    print("installer:", outfile, "%.1f MB" % (os.path.getsize(outfile) / 1048576))

if __name__ == "__main__":
    make_icon(os.path.join(BUILD, "lynvia.ico"))
    assemble("win32", "i686-w64-mingw32-g++", 32)
    assemble("amd64", "x86_64-w64-mingw32-g++", 64)
    nsis("win32", 32)
    nsis("amd64", 64)
