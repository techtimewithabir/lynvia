"""Lynvia Host window — PyQt5 replica of the approved preview:
dark navy sidebar, sliding purple pill nav, floating rounded cards, Inter,
Lucide-style stroke icons, shadcn/Radix tokens. Every control is wired to the
real host core; nothing shows fake connected state or fake meters."""
import math, os, re, sys, time, webbrowser

from PyQt5.QtCore import (Qt, QTimer, QPropertyAnimation, QEasingCurve, QRectF,
                          QPointF, QSize, pyqtProperty, pyqtSignal)
from PyQt5.QtGui import (QColor, QFont, QFontDatabase, QFontMetrics, QIcon,
                         QPainter, QPainterPath, QPen, QPixmap)
from PyQt5.QtWidgets import (QApplication, QComboBox, QFrame,
                             QGraphicsOpacityEffect, QHBoxLayout, QLabel,
                             QLineEdit, QMainWindow, QMenu, QPushButton,
                             QScrollArea, QSizePolicy, QSlider, QStackedWidget,
                             QSystemTrayIcon, QVBoxLayout, QWidget)

from lynvia_audio import AlertGate, recording_default_note
from lynvia_core import VERSION, arch_label, dedupe_devices, via_label
from lynvia_vmic import ATTRIBUTION, VB_CABLE_PAGE

C = {"bg": "#fcfcfd", "card": "#ffffff", "fg": "#101828", "muted": "#667085",
     "faint": "#98a2b3", "border": "#e4e7ec", "border2": "#d0d5dd",
     "navy": "#0e1628", "navy_text": "#aeb9d4", "primary": "#6558e8",
     "primary_hover": "#5648d8", "primary_soft": "#efedfe", "primary_ink": "#4636c9",
     "success": "#12805c", "success_soft": "#e6f4ef", "warning": "#b54708",
     "warning_soft": "#fef3e2", "danger": "#d92d20", "input": "#f9fafb"}

# Lucide-style icon primitives on a 24 grid: ("p", svg-path) ("r",x,y,w,h,rx) ("c",cx,cy,r)
ICONS = {
    # "logo" mark is drawn by logo_pixmap() below (Via Path, chosen
    # 2027-01-01): purple S-curve route between two white nodes on navy.
    "overview": [("r", 3, 3, 7, 9, 1.5), ("r", 14, 3, 7, 5, 1.5),
                 ("r", 14, 12, 7, 9, 1.5), ("r", 3, 16, 7, 5, 1.5)],
    "mic": [("r", 9, 2, 6, 12, 3), ("p", "M5 10c0 3.9 3.1 7 7 7s7-3.1 7-7M12 19v3")],
    "mic_off": [("p", "M2 2l20 20M9 5.5A3 3 0 0 1 15 5v5M9 10v2a3 3 0 0 0 4.9 2.3"
                      "M5 10c0 2.6 1.4 4.9 3.5 6.1M12 19v3")],
    "speaker": [("p", "M11 5 6 9H3v6h3l5 4zM15.5 8.5c1.2 1 1.2 6 0 7M18.5 5.5c2.4 2 2.4 11 0 13")],
    "speaker_off": [("p", "M11 5 6 9H3v6h3l5 4zM16 9.5l5 5M21 9.5l-5 5")],
    "touchpad": [("r", 5, 2.5, 14, 19, 7), ("p", "M12 6v3.5")],
    "phone": [("r", 7, 2, 10, 20, 2.5), ("p", "M11 18.5h2")],
    "settings": [("c", 12, 12, 3.2), ("p", "M12 2.8v3M12 18.2v3M2.8 12h3M18.2 12h3"
                                        "M5.5 5.5l2.1 2.1M16.4 16.4l2.1 2.1M18.5 5.5l-2.1 2.1M7.6 16.4l-2.1 2.1")],
    "check": [("p", "M20 6 9 17l-5-5")],
    "refresh": [("p", "M21 12a9 9 0 1 1-2.6-6.4M21 3v6h-6")],
    "download": [("p", "M12 3v12M6.5 10 12 15.5 17.5 10M4 20h16")],
    "copy": [("r", 9, 9, 12, 12, 2), ("p", "M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1")],
    "folder": [("p", "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z")],
    "trash": [("p", "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6")],
    "plug": [("p", "M9 2v6M15 2v6M6 8h12v3a6 6 0 0 1-12 0zM12 17v5")],
}

def _svg_path(d):
    path = QPainterPath(); tokens = re.findall(r"[MLHVCSQAZmlhvcsqaz]|-?\d*\.?\d+", d)
    i = 0; cmd = None; cur = QPointF(0, 0); start = QPointF(0, 0)
    def num():
        nonlocal i; v = float(tokens[i]); i += 1; return v
    while i < len(tokens):
        if re.match(r"[A-Za-z]", tokens[i]):
            cmd = tokens[i]; i += 1
            if cmd in "Zz":
                path.closeSubpath(); cur = start; continue
        rel = cmd.islower(); c = cmd.upper()
        def pt(x, y):
            return QPointF(cur.x() + x, cur.y() + y) if rel else QPointF(x, y)
        if c == "M":
            cur = pt(num(), num()); path.moveTo(cur); start = cur; cmd = "l" if rel else "L"
        elif c == "L":
            cur = pt(num(), num()); path.lineTo(cur)
        elif c == "H":
            x = num(); cur = QPointF(cur.x() + x if rel else x, cur.y()); path.lineTo(cur)
        elif c == "V":
            y = num(); cur = QPointF(cur.x(), cur.y() + y if rel else y); path.lineTo(cur)
        elif c == "C":
            p1, p2, p3 = pt(num(), num()), pt(num(), num()), pt(num(), num())
            path.cubicTo(p1, p2, p3); cur = p3
        elif c in ("S", "Q"):
            p1, p2 = pt(num(), num()), pt(num(), num())
            path.quadTo(p1, p2); cur = p2
        elif c == "A":
            num(); num(); num(); num(); num(); cur = pt(num(), num()); path.lineTo(cur)
        else:
            break
    return path

def draw_icon(painter, name, rect, color, width=1.8):
    painter.save()
    painter.translate(rect.x(), rect.y())
    s = rect.width() / 24.0; painter.scale(s, s)
    pen = QPen(QColor(color), width / s * (24.0 / rect.width()) * s / s * 1.0)
    pen.setWidthF(width); pen.setCapStyle(Qt.RoundCap); pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen); painter.setBrush(Qt.NoBrush)
    for prim in ICONS.get(name, []):
        if prim[0] == "p":
            painter.drawPath(_svg_path(prim[1]))
        elif prim[0] == "r":
            painter.drawRoundedRect(QRectF(*prim[1:5]), prim[5], prim[5])
        elif prim[0] == "c":
            painter.drawEllipse(QPointF(prim[1], prim[2]), prim[3], prim[3])
    painter.restore()

def icon_pixmap(name, size, color, bg=None, radius=0, inset_ratio=0.22):
    pm = QPixmap(size, size); pm.fill(Qt.transparent)
    p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing)
    if bg:
        p.setBrush(QColor(bg)); p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(0, 0, size, size), radius, radius)
    inset = size * inset_ratio
    draw_icon(p, name, QRectF(inset, inset, size - 2 * inset, size - 2 * inset), color, 2.0)
    p.end(); return pm

def logo_pixmap(size, connected=None):
    """Lynvia Via Path logo (option 3, the developer's final choice): navy
    rounded tile, purple S-curve route, white node at each end.
    Geometry matches logo-concepts/option3-via-path.svg (100 grid:
    M28 74 C28 50 72 50 72 26, stroke 10, nodes r9). At tray sizes
    (<=32 px) stroke/nodes are thickened slightly so the route still
    reads at 16 px. connected=True/False adds a small status badge
    (tray); None = plain logo."""
    pm = QPixmap(size, size); pm.fill(Qt.transparent)
    p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing)
    s = size / 100.0
    p.setBrush(QColor(C["navy"])); p.setPen(Qt.NoPen)
    p.drawRoundedRect(QRectF(0, 0, size, size), 24 * s, 24 * s)
    small = size <= 32
    pen = QPen(QColor(C["primary"]), (13 if small else 10) * s)
    pen.setCapStyle(Qt.RoundCap); p.setPen(pen); p.setBrush(Qt.NoBrush)
    path = QPainterPath()
    path.moveTo(28 * s, 74 * s)
    path.cubicTo(28 * s, 50 * s, 72 * s, 50 * s, 72 * s, 26 * s)
    p.drawPath(path)
    r = (10.5 if small else 9) * s
    p.setPen(Qt.NoPen); p.setBrush(QColor("#ffffff"))
    p.drawEllipse(QPointF(28 * s, 74 * s), r, r)
    p.drawEllipse(QPointF(72 * s, 26 * s), r, r)
    if connected is not None:
        br = 13 * s
        centre = QPointF(size - br - 2 * s, size - br - 2 * s)
        p.setBrush(QColor(C["navy"]))
        p.drawEllipse(centre, br + 3 * s, br + 3 * s)
        p.setBrush(QColor("#32d583" if connected else "#f79009"))
        p.drawEllipse(centre, br, br)
    p.end(); return pm

class IconLabel(QLabel):
    def __init__(self, name, size=18, color="#344054", parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        pm = QPixmap(size * 2, size * 2); pm.fill(Qt.transparent)
        p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing)
        draw_icon(p, name, QRectF(0, 0, size * 2, size * 2), color)
        p.end(); pm.setDevicePixelRatio(2); self.setPixmap(pm)

class Switch(QWidget):
    """On/off toggle with a clean satisfying snap (v1.0.3, after the
    Jitter on/off-toggle reference character + Sayki-style springy
    micro-interaction): ~260 ms spring travel with a small overshoot
    and settle, track colour morph synced to the knob, the knob
    stretches/squashes slightly while travelling, and pressing it
    expands the knob before the snap. Preview colours kept: purple
    on, grey off."""
    toggled = pyqtSignal(bool)
    def __init__(self, checked=False, parent=None):
        super().__init__(parent)
        self.setFixedSize(46, 27); self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("On / off")
        self._checked = checked; self._pos = 1.0 if checked else 0.0
        self._stretch = 0.0; self._press = 0.0; self._hover = False
        self._anim = QPropertyAnimation(self, b"pos", self)
        self._anim.setDuration(260)
        curve = QEasingCurve(QEasingCurve.OutBack)
        curve.setOvershoot(1.35)          # small overshoot, quick settle
        self._anim.setEasingCurve(curve)
        self._press_anim = QPropertyAnimation(self, b"press", self)
        self._press_anim.setDuration(140)
        self._press_anim.setEasingCurve(QEasingCurve.OutCubic)
    def get_pos(self): return self._pos
    def set_pos(self, v):
        # stretch follows travel velocity, decays as the knob settles
        self._stretch = max(-0.22, min(0.22, (v - self._pos) * 2.6))
        self._pos = v; self.update()
    pos = pyqtProperty(float, get_pos, set_pos)
    def get_press(self): return self._press
    def set_press(self, v): self._press = v; self.update()
    press = pyqtProperty(float, get_press, set_press)
    def isChecked(self): return self._checked
    def setChecked(self, v, emit=False):
        if v != self._checked:
            self._checked = v
            self._anim.stop(); self._anim.setStartValue(self._pos)
            self._anim.setEndValue(1.0 if v else 0.0); self._anim.start()
            if emit: self.toggled.emit(v)
    def _animate_press(self, target):
        self._press_anim.stop()
        self._press_anim.setStartValue(self._press)
        self._press_anim.setEndValue(target); self._press_anim.start()
    def mousePressEvent(self, e):
        self._animate_press(1.0)
        self.setChecked(not self._checked, emit=True)
    def mouseReleaseEvent(self, e):
        self._animate_press(0.0)
    def enterEvent(self, e):
        self._hover = True; self.update()
    def leaveEvent(self, e):
        self._hover = False; self._animate_press(0.0); self.update()
    def paintEvent(self, e):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        t = max(0.0, min(1.0, self._pos))     # colour never overshoots
        track = QColor(C["border2"])
        if self._hover and t < 0.5:
            track = QColor("#c3c9d4")
        on = QColor(C["primary"])
        col = QColor(int(track.red() + (on.red() - track.red()) * t),
                     int(track.green() + (on.green() - track.green()) * t),
                     int(track.blue() + (on.blue() - track.blue()) * t))
        p.setBrush(col); p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(0, 0, 46, 27), 13.5, 13.5)
        # knob: centre travels with slight overshoot past the ends,
        # stretches along travel, squashes vertically, grows on press
        cx = 13.5 + 19 * self._pos
        grow = 1.6 * self._press
        kw = 21 + 21 * abs(self._stretch) + grow
        kh = 21 - 7 * abs(self._stretch) + grow
        p.setBrush(QColor(16, 24, 40, 36))   # soft knob shadow
        p.drawEllipse(QRectF(cx - kw / 2, 13.5 - kh / 2 + 1.2, kw, kh))
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QRectF(cx - kw / 2, 13.5 - kh / 2, kw, kh))

class Meter(QWidget):
    """Level bars with smoothed motion: displayed values ease toward
    the live level at ~30 fps instead of jumping every 200 ms refresh.
    The timer only runs while bars are actually moving."""
    def __init__(self, bars=14, parent=None):
        super().__init__(parent)
        self.bars = bars; self.level = 0.0
        self.history = [0.0] * bars
        self._shown = [0.0] * bars
        self.setFixedSize(74, 20)
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._step)
    def set_level(self, v):
        self.level = v
        self.history = self.history[1:] + [v]
        if not self._timer.isActive():
            self._timer.start()
    def _step(self):
        moving = False
        for i, target in enumerate(self.history):
            delta = target - self._shown[i]
            if abs(delta) > 0.004:
                self._shown[i] += delta * 0.38
                moving = True
            else:
                self._shown[i] = target
        self.update()
        if not moving:
            self._timer.stop()
    def paintEvent(self, e):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        w = self.width(); h = self.height(); bw = (w - (self.bars - 1) * 2.5) / self.bars
        for i, v in enumerate(self._shown):
            bh = max(h * 0.18, h * min(1.0, v * 1.6))
            col = C["primary"] if v > 0.02 else C["border2"]
            if v > 0.75: col = "#f79009"
            p.setBrush(QColor(col)); p.setPen(Qt.NoPen)
            r = min(bw / 2, 4)
            p.drawRoundedRect(QRectF(i * (bw + 2.5), h - bh, bw, bh), r, r)

class Segmented(QWidget):
    """Segmented control with a springy sliding indicator pill."""
    changed = pyqtSignal(int)
    def __init__(self, options, index=0, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.buttons = []
        self._pill = QFrame(self)
        self._pill.setStyleSheet("background:#ffffff;border-radius:9px")
        lay = QHBoxLayout(self); lay.setContentsMargins(3, 3, 3, 3); lay.setSpacing(2)
        for i, text in enumerate(options):
            b = QPushButton(text); b.setCheckable(True); b.setCursor(Qt.PointingHandCursor)
            b.setFixedHeight(34)
            b.clicked.connect(lambda _, i=i: self.set_index(i, emit=True))
            self.buttons.append(b); lay.addWidget(b, 1)
        self.setStyleSheet(
            "Segmented{background:#eef0f4;border-radius:12px}"
            "QPushButton{border:0;background:transparent;border-radius:9px;"
            "font-family:Inter;font-size:13px;font-weight:600;color:%s;padding:0 12px}"
            "QPushButton:hover{color:%s}"
            "QPushButton:checked{color:%s}" % (C["muted"], C["fg"], C["fg"]))
        self._anim = QPropertyAnimation(self._pill, b"geometry", self)
        self._anim.setDuration(280)
        curve = QEasingCurve(QEasingCurve.OutBack); curve.setOvershoot(0.7)
        self._anim.setEasingCurve(curve)
        self.set_index(index)
    def set_index(self, i, emit=False):
        self.index = i
        for j, b in enumerate(self.buttons):
            b.setChecked(j == i)
        QTimer.singleShot(0, self._slide_pill)
        if emit: self.changed.emit(i)
    def _slide_pill(self):
        if not self.buttons:
            return
        target = self.buttons[self.index].geometry()
        if target.width() <= 0:
            return
        self._pill.lower()
        if self._pill.geometry().width() <= 0:
            self._pill.setGeometry(target)      # first layout: no slide
            return
        self._anim.stop()
        self._anim.setStartValue(self._pill.geometry())
        self._anim.setEndValue(target); self._anim.start()
    def resizeEvent(self, e):
        super().resizeEvent(e)
        QTimer.singleShot(0, self._slide_pill)

class PillLabel(QLabel):
    """Fully-rounded status chip, custom-painted.

    Qt stylesheets render border-radius:999px on a QLabel as HARD
    SQUARE corners (radius larger than the box is not clamped), which
    is why LAN / Connected / Active looked like sharp squares. Painting
    the pill ourselves with radius = height/2 always renders round."""
    def __init__(self, text="", bg=None, fg=None, parent=None):
        super().__init__(text, parent)
        self._bg = QColor(bg or C["success_soft"])
        self._fg = QColor(fg or C["success"])
        f = QFont("Inter"); f.setPointSizeF(12); f.setWeight(700)
        self.setFont(f)
        self.setFixedHeight(24)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setAlignment(Qt.AlignCenter)
    def set_pill(self, bg, fg):
        self._bg, self._fg = QColor(bg), QColor(fg); self.update()
    def setText(self, text):
        super().setText(text); self.updateGeometry(); self.update()
    def sizeHint(self):
        w = QFontMetrics(self.font()).horizontalAdvance(self.text()) + 22
        return QSize(max(34, w), 24)
    def minimumSizeHint(self):
        return self.sizeHint()
    def paintEvent(self, e):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(self._bg); p.setPen(Qt.NoPen)
        r = self.height() / 2.0
        p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), r, r)
        p.setPen(self._fg)
        p.drawText(self.rect(), Qt.AlignCenter, self.text())

class ChannelIconButton(QWidget):
    """Rounded channel icon tile that is also a mute button (v1.0.3):
    click the speaker/mic icon to mute, click again to unmute. Muted
    state = slashed icon + warning tint; state change pops with a
    small spring scale. The channel on/off toggle stays separate."""
    clicked = pyqtSignal()
    def __init__(self, icon, muted_icon, tooltip, parent=None):
        super().__init__(parent)
        self._icon, self._muted_icon = icon, muted_icon
        self._muted = False; self._scale = 1.0; self._hover = False
        self.setFixedSize(38, 38)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(tooltip)
        self._anim = QPropertyAnimation(self, b"scale", self)
        self._anim.setDuration(300)
        curve = QEasingCurve(QEasingCurve.OutBack); curve.setOvershoot(2.2)
        self._anim.setEasingCurve(curve)
    def get_scale(self): return self._scale
    def set_scale(self, v): self._scale = v; self.update()
    scale = pyqtProperty(float, get_scale, set_scale)
    def is_muted(self): return self._muted
    def set_muted(self, muted, animate=True):
        if muted == self._muted:
            return
        self._muted = muted
        if animate:
            self._anim.stop()
            self._anim.setStartValue(0.72); self._anim.setEndValue(1.0)
            self._anim.start()
        self.update()
    def mousePressEvent(self, e):
        self._anim.stop()
        self._anim.setStartValue(0.86); self._anim.setEndValue(1.0)
        self._anim.start()
        self.clicked.emit()
    def enterEvent(self, e):
        self._hover = True; self.update()
    def leaveEvent(self, e):
        self._hover = False; self.update()
    def paintEvent(self, e):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        p.translate(self.width() / 2.0, self.height() / 2.0)
        p.scale(self._scale, self._scale)
        p.translate(-self.width() / 2.0, -self.height() / 2.0)
        bg = C["warning_soft"] if self._muted else C["primary_soft"]
        if self._hover and not self._muted:
            bg = "#e3e0fd"
        p.setBrush(QColor(bg)); p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(0, 0, 38, 38), 12, 12)
        draw_icon(p, self._muted_icon if self._muted else self._icon,
                  QRectF(9, 9, 20, 20),
                  C["warning"] if self._muted else C["primary_ink"], 1.9)

def label(text, size=14, weight=400, color=None, wrap=False):
    l = QLabel(text); l.setWordWrap(wrap)
    f = QFont("Inter"); f.setPointSizeF(size); f.setWeight(weight)
    l.setFont(f)
    if color: l.setStyleSheet("color:%s;background:transparent" % color)
    else: l.setStyleSheet("background:transparent")
    return l

def card():
    w = QFrame(); w.setObjectName("card")
    w.setStyleSheet("#card{background:%s;border:1px solid %s;border-radius:16px}"
                    % (C["card"], C["border"]))
    return w

def button(text, primary=False, danger=False, icon=None):
    b = QPushButton(text); b.setCursor(Qt.PointingHandCursor); b.setFixedHeight(38)
    if icon:
        b.setIcon(QIcon(icon_pixmap(icon, 32, "#ffffff" if primary else "#344054", inset_ratio=0.04)))
    if primary:
        style = ("background:%s;border:1px solid %s;color:#fff" %
                 (C["primary"], C["primary"]))
        hover, pressed = C["primary_hover"], "#4636c9"
    elif danger:
        style = ("background:%s;border:1px solid %s;color:%s" %
                 (C["card"], C["border2"], C["danger"]))
        hover, pressed = "#fef3f2", "#fee4e2"
    else:
        style = ("background:%s;border:1px solid %s;color:#1d2939" %
                 (C["card"], C["border2"]))
        hover, pressed = C["input"], "#eaecf0"
    b.setStyleSheet(
        "QPushButton{%s;border-radius:12px;padding:0 15px;"
        "font-family:Inter;font-size:13.5px;font-weight:600}"
        "QPushButton:hover{background:%s}"
        "QPushButton:pressed{background:%s;padding-top:2px}"
        "QPushButton:disabled{color:%s;background:%s}"
        % (style, hover, pressed, C["faint"], C["input"]))
    return b

def pill_ok(text):
    return PillLabel("✓  " + text, C["success_soft"], C["success"])

def pill_neutral(text):
    return PillLabel(text, C["primary_soft"], C["primary_ink"])

def pill_warn(text):
    return PillLabel(text, C["warning_soft"], C["warning"])

def address_line(adapters, ips):
    """'LAN 192.168.1.5 · Tailscale 100.64.1.20' — real LAN first, so the
    address a user types manually on the phone is the reachable one."""
    parts = []
    for c in adapters or []:
        label = via_label(c["ip"]) or c.get("name") or "Other"
        if c.get("virtual") and c.get("name"):
            label = c["name"]
        parts.append("%s %s" % (label, c["ip"]))
    if not parts and ips:
        parts = ["%s %s" % (via_label(ip) or "Other", ip) for ip in ips]
    return " · ".join(parts)

def section_title(text):
    l = label(text.upper(), 11, 700, C["faint"])
    l.setStyleSheet(l.styleSheet() + ";letter-spacing:1px")
    return l

SLIDER_QSS = (
    "QSlider::groove:horizontal{height:5px;border-radius:2px;background:#e4e7ec}"
    "QSlider::sub-page:horizontal{background:%s;border-radius:2px}"
    "QSlider::handle:horizontal{width:18px;height:18px;margin:-7px 0;border-radius:9px;"
    "background:#fff;border:1.5px solid %s}" % (C["primary"], C["border2"]))
COMBO_QSS = ("QComboBox{height:40px;border:1px solid %s;border-radius:12px;background:#fff;"
             "padding:0 12px;font-family:Inter;font-size:14px;color:%s}"
             "QComboBox:hover{border-color:%s}"
             "QComboBox::drop-down{border:0;width:28px}"
             "QComboBox QAbstractItemView{border:1px solid %s;border-radius:12px;"
             "background:#fff;font-family:Inter;font-size:14px;outline:0;"
             "selection-background-color:%s;selection-color:%s}"
             % (C["border2"], C["fg"], C["faint"], C["border"],
                C["primary_soft"], C["primary_ink"]))

class QrWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(172, 172); self.matrix = []
    def set_text(self, text):
        if getattr(self, "_text", None) == text:
            return
        self._text = text
        try:
            import segno
            qr = segno.make(text, error="m")
            self.matrix = [list(row) for row in qr.matrix]
        except Exception:
            self.matrix = []
        self.update()
    def paintEvent(self, e):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor("#ffffff")); p.setPen(QPen(QColor(C["border"]), 1))
        p.drawRoundedRect(QRectF(0.5, 0.5, 171, 171), 16, 16)
        if not self.matrix:
            p.setPen(QColor(C["muted"])); p.drawText(self.rect(), Qt.AlignCenter,
                                                      "QR unavailable")
            return
        n = len(self.matrix); quiet = 2
        cell = 148.0 / (n + quiet * 2); off = 12 + quiet * cell
        p.setBrush(QColor(C["fg"])); p.setPen(Qt.NoPen)
        for y, row in enumerate(self.matrix):
            for x, v in enumerate(row):
                if v:
                    p.drawRect(QRectF(off + x * cell, off + y * cell, cell + 0.5, cell + 0.5))

NAV = [("overview", "Overview"), ("mic", "Microphone"), ("speaker", "Speaker"),
       ("touchpad", "Touchpad"), ("devices", "Devices"), ("settings", "Settings")]

class MainWindow(QMainWindow):
    def __init__(self, host, audio, on_quit, autostart_setter):
        super().__init__()
        self.host, self.audio = host, audio
        self.on_quit, self.autostart_setter = on_quit, autostart_setter
        self.ui = {}; self._devices_sig = None; self._combo_sig = None
        self._alert_gate = AlertGate()
        self._banner_shown = {}          # prefix -> bool (slide state)
        self._banner_anims = {}
        self._page_anims = []
        self._current_page = None
        self._pulse_anim = None
        self.setWindowTitle("Lynvia Host")
        self.resize(1120, 740); self.setMinimumSize(980, 640)
        self.setWindowIcon(QIcon(logo_pixmap(64)))
        self.setStyleSheet("QMainWindow{background:%s}"
                           "QWidget{font-family:Inter}"
                           "QToolTip{font-family:Inter;font-size:12px;"
                           "background:#101828;color:#fff;border:0;"
                           "border-radius:8px;padding:6px 9px}"
                           "QScrollArea{border:0;background:%s}"
                           "QScrollBar:vertical{width:10px;background:transparent}"
                           "QScrollBar::handle:vertical{background:#d0d5dd;border-radius:5px}"
                           % (C["bg"], C["bg"]))
        root = QWidget(); lay = QVBoxLayout(root)
        lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(0)
        lay.addWidget(self._header())
        body = QHBoxLayout(); body.setContentsMargins(0, 0, 0, 0); body.setSpacing(0)
        body.addWidget(self._sidebar())
        self.stack = QStackedWidget()
        self.pages = {}
        for name, builder in (("overview", self._page_overview), ("mic", self._page_mic),
                             ("speaker", self._page_speaker),
                             ("touchpad", self._page_touchpad),
                             ("devices", self._page_devices),
                             ("settings", self._page_settings)):
            scroll = QScrollArea(); scroll.setWidgetResizable(True)
            page = builder(); self.pages[name] = page
            scroll.setWidget(page); self.stack.addWidget(scroll)
        body.addWidget(self.stack, 1)
        lay.addLayout(body, 1)
        self.setCentralWidget(root)
        self._setup_tray()
        self.select_page("overview")
        self.timer = QTimer(self); self.timer.timeout.connect(self.refresh)
        self.timer.start(200); self.refresh()

    # ---------- chrome ----------
    def _header(self):
        w = QFrame(); w.setFixedHeight(46)
        w.setStyleSheet("background:#fcfcfd;border-bottom:1px solid %s" % C["border"])
        lay = QHBoxLayout(w); lay.setContentsMargins(16, 0, 16, 0); lay.setSpacing(9)
        logo = QLabel(); logo.setPixmap(logo_pixmap(44))
        logo.setFixedSize(22, 22); logo.setScaledContents(True)
        lay.addWidget(logo)
        lay.addWidget(label("Lynvia Host", 13, 700))
        lay.addStretch(1)
        lay.addWidget(label("v%s · %s" % (VERSION, arch_label()),
                            12, 500, C["faint"]))
        return w

    def _sidebar(self):
        w = QFrame(); w.setFixedWidth(208)
        w.setStyleSheet("background:%s" % C["navy"])
        lay = QVBoxLayout(w); lay.setContentsMargins(12, 18, 12, 14); lay.setSpacing(2)
        self.ui["side_state"] = label("Host running", 13, 700, "#ffffff")
        row = QHBoxLayout(); row.setContentsMargins(10, 0, 0, 0); row.setSpacing(8)
        self.ui["side_dot"] = QLabel("●")
        self.ui["side_dot"].setStyleSheet("color:#32d583;font-size:10px;background:transparent")
        row.addWidget(self.ui["side_dot"]); row.addWidget(self.ui["side_state"])
        row.addStretch(1); lay.addLayout(row)
        self.ui["side_sub"] = label("Starts with Windows.\nYour phone reconnects itself.",
                                     12, 400, C["navy_text"], wrap=True)
        self.ui["side_sub"].setContentsMargins(26, 2, 6, 14)
        lay.addWidget(self.ui["side_sub"])
        nav_wrap = QWidget(); nav_wrap.setStyleSheet("background:transparent")
        nav_lay = QVBoxLayout(nav_wrap); nav_lay.setContentsMargins(0, 0, 0, 0)
        nav_lay.setSpacing(2)
        self.nav_pill = QFrame(nav_wrap)
        self.nav_pill.setStyleSheet("background:%s;border-radius:12px" % C["primary"])
        self.nav_pill.setFixedHeight(40)
        self.nav_buttons = {}
        for name, text in NAV:
            b = QPushButton("      " + text); b.setFixedHeight(40)
            b.setCursor(Qt.PointingHandCursor); b.setCheckable(True)
            b.setIcon(QIcon(icon_pixmap(name if name != "devices" else "phone",
                                         36, "#ffffff", inset_ratio=0.04)))
            b.setIconSize(b.iconSize())
            from PyQt5.QtCore import QSize
            b.setIconSize(QSize(18, 18))
            b.setStyleSheet(
                "QPushButton{background:transparent;border:0;border-radius:12px;"
                "color:%s;font-family:Inter;font-size:14px;font-weight:600;"
                "text-align:left;padding-left:12px}"
                "QPushButton:hover{color:#fff;background:rgba(255,255,255,0.07)}"
                "QPushButton:pressed{padding-left:13px}"
                "QPushButton:checked{color:#fff;background:transparent}"
                % C["navy_text"])
            b.clicked.connect(lambda _, n=name: self.select_page(n))
            self.nav_buttons[name] = b; nav_lay.addWidget(b)
        lay.addWidget(nav_wrap)
        self._nav_wrap = nav_wrap
        lay.addStretch(1)
        self.ui["side_foot"] = label("Lynvia Host v" + VERSION,
                                     11, 500, C["navy_text"])
        self.ui["side_foot"].setContentsMargins(10, 12, 4, 2)
        lay.addWidget(self.ui["side_foot"])
        return w

    def select_page(self, name):
        idx = [n for n, _ in NAV].index(name)
        first = self._current_page is None
        changed = name != self._current_page
        self._current_page = name
        self.stack.setCurrentIndex(idx)
        for n, b in self.nav_buttons.items():
            b.setChecked(n == name)
        # sliding pill: spring from wherever it is now (v1.0.2 set the
        # geometry first, so the "animation" never actually moved)
        width = self._nav_wrap.width() or 184
        target = self.nav_pill.geometry().__class__(0, idx * 42, width, 40)
        if first or self.nav_pill.geometry().width() <= 0:
            self.nav_pill.setGeometry(target)
        else:
            anim = QPropertyAnimation(self.nav_pill, b"geometry", self)
            anim.setDuration(340)
            curve = QEasingCurve(QEasingCurve.OutBack)
            curve.setOvershoot(0.55)      # gentle spring, no jitter
            anim.setEasingCurve(curve)
            anim.setStartValue(self.nav_pill.geometry())
            anim.setEndValue(target); anim.start()
            self._pill_anim = anim
        self.nav_pill.lower()
        for b in self.nav_buttons.values():
            b.raise_()
        if changed and not first:
            self._animate_page_in(name)

    def _animate_page_in(self, name):
        """Page transition: fade + slight slide, then cards stagger in
        (Sayki-style playful-but-professional entrance). Motion only —
        layout is untouched, effects are removed when done."""
        page = self.pages[name]
        scroll = self.stack.currentWidget()
        for anim in self._page_anims:
            anim.stop()
        self._page_anims = []
        effect = QGraphicsOpacityEffect(scroll)
        scroll.setGraphicsEffect(effect)
        fade = QPropertyAnimation(effect, b"opacity", self)
        fade.setDuration(260); fade.setStartValue(0.0); fade.setEndValue(1.0)
        fade.setEasingCurve(QEasingCurve.OutCubic)
        fade.finished.connect(lambda: scroll.setGraphicsEffect(None))
        fade.start(); self._page_anims.append(fade)
        geo = page.geometry()
        if geo.width() > 0:
            slide = QPropertyAnimation(page, b"pos", self)
            slide.setDuration(320)
            curve = QEasingCurve(QEasingCurve.OutCubic)
            slide.setEasingCurve(curve)
            slide.setStartValue(geo.topLeft().__class__(geo.x() + 16, geo.y()))
            slide.setEndValue(geo.topLeft())
            slide.start(); self._page_anims.append(slide)
        # staggered card entrance (top-level cards only, capped)
        cards = [c for c in page.findChildren(QFrame, "card")
                 if c.isVisible()][:6]
        for i, card_w in enumerate(cards):
            def pop(w=card_w):
                eff = QGraphicsOpacityEffect(w)
                w.setGraphicsEffect(eff)
                a = QPropertyAnimation(eff, b"opacity", self)
                a.setDuration(300); a.setStartValue(0.25)
                a.setEndValue(1.0)
                a.setEasingCurve(QEasingCurve.OutCubic)
                a.finished.connect(lambda: w.setGraphicsEffect(None))
                a.start(); self._page_anims.append(a)
            QTimer.singleShot(i * 55, pop)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if getattr(self, "_current_page", None):
            idx = [n for n, _ in NAV].index(self._current_page)
            if not getattr(self, "_pill_anim", None) or \
                    self._pill_anim.state() != QPropertyAnimation.Running:
                self.nav_pill.setGeometry(
                    0, idx * 42, self._nav_wrap.width() or 184, 40)

    def _setup_tray(self):
        self._tray_connected = None
        self.tray = QSystemTrayIcon(QIcon(logo_pixmap(64, connected=False)), self)
        menu = QMenu()
        self.tray_status = menu.addAction("Lynvia Host — waiting for phone")
        self.tray_status.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Open Lynvia", self.show_window)
        menu.addAction("Disconnect phone", self.host.disconnect_user)
        menu.addSeparator()
        menu.addAction("Quit Lynvia", self.quit_app)
        self.tray.setContextMenu(menu)
        self.tray.setToolTip("Lynvia Host")
        self.tray.activated.connect(
            lambda r: self.show_window() if r == QSystemTrayIcon.DoubleClick else None)
        self.tray.show()

    def show_window(self):
        self.show(); self.raise_(); self.activateWindow()

    def quit_app(self):
        self.tray.hide(); self.on_quit()

    def closeEvent(self, e):
        if self.host.settings.get("close_to_tray", True) and not getattr(self, "_quitting", False):
            e.ignore(); self.hide()
            self.tray.showMessage("Lynvia is still running",
                                  "Your phone stays connected. Right-click the tray "
                                  "icon to quit.", QSystemTrayIcon.Information, 3000)
        else:
            e.accept()

    # ---------- row helpers ----------
    def _page(self, title, subtitle, header_widget=None):
        w = QWidget(); w.setStyleSheet("background:%s" % C["bg"])
        lay = QVBoxLayout(w); lay.setContentsMargins(28, 24, 28, 30); lay.setSpacing(0)
        head = QHBoxLayout(); head.setSpacing(16)
        texts = QVBoxLayout(); texts.setSpacing(2)
        texts.addWidget(label(title, 20, 750))
        texts.addWidget(label(subtitle, 13, 400, C["muted"], wrap=True))
        head.addLayout(texts, 1)
        if header_widget is not None:
            head.addWidget(header_widget, 0, Qt.AlignTop)
        lay.addLayout(head); lay.addSpacing(18)
        return w, lay

    def _rows_card(self, lay):
        c = card(); inner = QVBoxLayout(c)
        inner.setContentsMargins(0, 0, 0, 0); inner.setSpacing(0)
        lay.addWidget(c); return inner

    def _row(self, inner, title, subtitle, icon=None, right=None, first=False,
             icon_widget=None):
        row = QWidget(); row.setStyleSheet("background:transparent")
        lay = QHBoxLayout(row); lay.setContentsMargins(18, 14, 18, 14); lay.setSpacing(14)
        if icon_widget is not None:
            lay.addWidget(icon_widget)
        elif icon:
            box = QLabel(); box.setFixedSize(38, 38)
            box.setPixmap(icon_pixmap(icon, 76, C["primary_ink"], C["primary_soft"], 22))
            box.setScaledContents(True); lay.addWidget(box)
        texts = QVBoxLayout(); texts.setSpacing(1)
        texts.addWidget(label(title, 14, 650))
        sub = label(subtitle, 12, 400, C["muted"], wrap=True)
        texts.addWidget(sub); lay.addLayout(texts, 1)
        if right is not None:
            lay.addWidget(right)
        if not first:
            line = QFrame(); line.setFixedHeight(1)
            line.setStyleSheet("background:%s;margin-left:18px" % C["border"])
            inner.addWidget(line)
        inner.addWidget(row)
        return sub

    def _switch_row(self, inner, title, subtitle, key, icon=None, first=False,
                    setting=True, on_change=None):
        sw = Switch(bool(self.host.settings.get(key, False)) if setting
                    else bool(self.host.state.get(key, False)))
        sub = self._row(inner, title, subtitle, icon, sw, first)
        def handler(v):
            if setting:
                self.host.set_setting(key, v)
            else:
                self.host.state[key] = v; self.host.send_state()
            if on_change:
                on_change(v)
        sw.toggled.connect(handler)
        self.ui["sw_" + key] = sw
        return sw, sub

    def _slider_field(self, inner, title, lo, hi, value, fmt, on_change, hint=None,
                      first=False):
        wrap = QWidget(); wrap.setStyleSheet("background:transparent")
        lay = QVBoxLayout(wrap); lay.setContentsMargins(18, 14, 18, 14); lay.setSpacing(6)
        head = QHBoxLayout()
        head.addWidget(label(title, 14, 650)); head.addStretch(1)
        out = label(fmt(value), 12, 600, C["muted"]); head.addWidget(out)
        lay.addLayout(head)
        slider = QSlider(Qt.Horizontal); slider.setRange(lo, hi); slider.setValue(value)
        slider.setStyleSheet(SLIDER_QSS)
        slider.valueChanged.connect(lambda v: (out.setText(fmt(v)), on_change(v)))
        lay.addWidget(slider)
        if hint:
            lay.addWidget(label(hint, 12, 400, C["muted"], wrap=True))
        if not first:
            line = QFrame(); line.setFixedHeight(1)
            line.setStyleSheet("background:%s;margin-left:18px" % C["border"])
            inner.addWidget(line)
        inner.addWidget(wrap)
        return slider, out

    def _combo_field(self, inner, title, hint=None, first=False):
        wrap = QWidget(); wrap.setStyleSheet("background:transparent")
        lay = QVBoxLayout(wrap); lay.setContentsMargins(18, 14, 18, 14); lay.setSpacing(8)
        lay.addWidget(label(title, 14, 650))
        combo = QComboBox(); combo.setStyleSheet(COMBO_QSS)
        lay.addWidget(combo)
        hint_label = None
        if hint:
            hint_label = label(hint, 12, 400, C["muted"], wrap=True)
            lay.addWidget(hint_label)
        if not first:
            line = QFrame(); line.setFixedHeight(1)
            line.setStyleSheet("background:%s;margin-left:18px" % C["border"])
            inner.addWidget(line)
        inner.addWidget(wrap)
        return combo, hint_label

    def _alert_banner(self, lay, prefix):
        """Alert banner: playback-default hijack, no virtual cable,
        stream error, reboot needed or failed self-test. Hidden when
        healthy, dismissible with the X, auto-clears the moment the
        condition resolves, slides in/out. A virtual RECORDING default
        never banners (v1.0.3)."""
        frame = QFrame(); frame.setObjectName("alertBanner")
        frame.setStyleSheet(
            "#alertBanner{background:%s;border:1.5px solid %s;"
            "border-radius:16px}" % (C["warning_soft"], C["warning"]))
        row = QHBoxLayout(frame)
        row.setContentsMargins(18, 14, 12, 14); row.setSpacing(12)
        text = label("", 13.5, 650, C["fg"], wrap=True)
        row.addWidget(text, 1)
        btn = button("Fix now", primary=True)
        btn.clicked.connect(lambda: self._alert_action(prefix))
        row.addWidget(btn)
        close = QPushButton("✕")
        close.setFixedSize(30, 30); close.setCursor(Qt.PointingHandCursor)
        close.setToolTip("Dismiss")
        close.setStyleSheet(
            "QPushButton{background:transparent;border:0;border-radius:15px;"
            "color:%s;font-family:Inter;font-size:14px;font-weight:700}"
            "QPushButton:hover{background:rgba(16,24,40,0.08)}"
            "QPushButton:pressed{background:rgba(16,24,40,0.14)}" % C["muted"])
        close.clicked.connect(self._dismiss_alert)
        row.addWidget(close, 0, Qt.AlignTop)
        frame.setVisible(False)
        lay.addWidget(frame)
        self.ui[prefix + "_alert_frame"] = frame
        self.ui[prefix + "_alert_text"] = text
        self.ui[prefix + "_alert_btn"] = btn
        self.ui[prefix + "_alert_close"] = close
        self._banner_shown[prefix] = False
        return frame

    def _dismiss_alert(self):
        self._alert_gate.dismiss()
        self.refresh()

    def _set_banner_visible(self, prefix, show):
        """Slide + fade the banner; guarded so the 200 ms refresh loop
        never restarts an animation that is already in the right state."""
        if self._banner_shown.get(prefix) == show:
            return
        self._banner_shown[prefix] = show
        frame = self.ui[prefix + "_alert_frame"]
        old = self._banner_anims.get(prefix)
        if old:
            old.stop()
        if show:
            frame.setVisible(True)
            frame.setMaximumHeight(16777215)
            target = frame.heightForWidth(frame.width()) \
                if frame.width() > 0 else 0
            if target <= 0:
                target = frame.sizeHint().height()
            effect = QGraphicsOpacityEffect(frame)
            frame.setGraphicsEffect(effect)
            anim = QPropertyAnimation(frame, b"maximumHeight", self)
            anim.setDuration(300); anim.setStartValue(0)
            anim.setEndValue(target)
            curve = QEasingCurve(QEasingCurve.OutCubic)
            anim.setEasingCurve(curve)
            fade = QPropertyAnimation(effect, b"opacity", self)
            fade.setDuration(300); fade.setStartValue(0.0)
            fade.setEndValue(1.0); fade.setEasingCurve(QEasingCurve.OutCubic)
            anim.finished.connect(
                lambda: (frame.setMaximumHeight(16777215),
                         frame.setGraphicsEffect(None)))
            anim.start(); fade.start()
            self._banner_anims[prefix] = anim
        else:
            if not frame.isVisible():
                return
            effect = QGraphicsOpacityEffect(frame)
            frame.setGraphicsEffect(effect)
            anim = QPropertyAnimation(frame, b"maximumHeight", self)
            anim.setDuration(240)
            anim.setStartValue(frame.height()); anim.setEndValue(0)
            anim.setEasingCurve(QEasingCurve.InOutCubic)
            fade = QPropertyAnimation(effect, b"opacity", self)
            fade.setDuration(240); fade.setStartValue(1.0)
            fade.setEndValue(0.0)
            fade.setEasingCurve(QEasingCurve.InOutCubic)
            anim.finished.connect(
                lambda: (frame.setVisible(False),
                         frame.setMaximumHeight(16777215),
                         frame.setGraphicsEffect(None)))
            anim.start(); fade.start()
            self._banner_anims[prefix] = anim

    def _alert_action(self, prefix):
        action = getattr(self, "_alert_action_kind", "")
        if action == "install_vmic":
            self.select_page("mic")
            self._install_vmic_clicked()
        elif action == "fix_defaults":
            self.ui[prefix + "_alert_btn"].setEnabled(False)
            self.ui[prefix + "_alert_text"].setText(
                "Restoring your real default playback device… "
                "(your recording default is not touched)")
            def done(ok, messages):
                self.host.log("UI fix defaults done ok=%s" % ok)
            self.audio.fix_default_devices_async(done)
        elif action == "test_mic":
            self.select_page("mic")
            self.audio.test_microphone_async()
        else:
            self.audio.check_again()
        self.refresh()

    # ---------- pages ----------
    def _page_overview(self):
        self.ui["disconnect_btn"] = button("Disconnect", danger=True)
        self.ui["disconnect_btn"].clicked.connect(self._disconnect_clicked)
        w, lay = self._page("Overview", "One link, three channels — all live at the same time.",
                            self.ui["disconnect_btn"])
        self._alert_banner(lay, "ov")
        lay.addSpacing(14)
        c = card(); row = QHBoxLayout(c); row.setContentsMargins(22, 20, 22, 20)
        row.setSpacing(18)
        avatar = QLabel(); avatar.setFixedSize(52, 52)
        avatar.setPixmap(icon_pixmap("phone", 104, C["primary_ink"], C["primary_soft"], 30))
        avatar.setScaledContents(True); row.addWidget(avatar)
        texts = QVBoxLayout(); texts.setSpacing(2)
        self.ui["conn_title"] = label("Waiting for your phone", 16, 700)
        self.ui["conn_sub"] = label("Open Lynvia on the phone — paired phones reconnect "
                                    "by themselves.", 13, 400, C["muted"], wrap=True)
        texts.addWidget(self.ui["conn_title"]); texts.addWidget(self.ui["conn_sub"])
        row.addLayout(texts, 1)
        for key, cap in (("latency", "Latency"), ("audio_rate", "Audio"),
                         ("uptime", "Uptime")):
            box = QVBoxLayout(); box.setSpacing(1)
            val = label("—", 16, 750); val.setAlignment(Qt.AlignRight)
            cap_l = label(cap.upper(), 10, 700, C["faint"]); cap_l.setAlignment(Qt.AlignRight)
            box.addWidget(val); box.addWidget(cap_l); row.addLayout(box)
            self.ui["stat_" + key] = val
        lay.addWidget(c)
        lay.addSpacing(20); lay.addWidget(section_title("Channels")); lay.addSpacing(10)
        inner = self._rows_card(lay)
        for i, (key, icon, title, sub) in enumerate((
                ("mic", "mic", "Microphone",
                 "Phone mic → virtual microphone in muse.ai, Discord, Zoom"),
                ("speaker", "speaker", "Speaker",
                 "PC sound → phone speaker or headphones, stereo"),
                ("touchpad", "touchpad", "Touchpad & mouse",
                 "Move, click, scroll, drag — plus keyboard & media remote"))):
            right = QWidget(); rl = QHBoxLayout(right)
            rl.setContentsMargins(0, 0, 0, 0); rl.setSpacing(14)
            icon_widget = None
            if key in ("mic", "speaker"):
                # click icon = mute/unmute (v1.0.3); toggle stays on/off
                icon_widget = ChannelIconButton(
                    icon, icon + "_off",
                    "Click to mute / unmute %s" %
                    ("the microphone" if key == "mic" else "phone sound"))
                icon_widget.clicked.connect(
                    self._toggle_mic_mute if key == "mic"
                    else self._toggle_speaker_mute)
                self.ui["chan_icon_" + key] = icon_widget
                muted_pill = pill_warn("Muted"); muted_pill.setVisible(False)
                self.ui["muted_pill_" + key] = muted_pill
                rl.addWidget(muted_pill)
            if key == "touchpad":
                self.ui["tp_pill"] = pill_ok("Ready"); rl.addWidget(self.ui["tp_pill"])
            else:
                meter = Meter(); self.ui["meter_" + key] = meter; rl.addWidget(meter)
            sw = Switch(bool(self.host.state[key]))
            sw.toggled.connect(lambda v, k=key: self._channel(k, v))
            self.ui["sw_" + key] = sw; rl.addWidget(sw)
            self.ui["chan_sub_" + key] = self._row(
                inner, title, sub, icon, right, first=(i == 0),
                icon_widget=icon_widget)
            self.ui["chan_sub_base_" + key] = sub
        lay.addSpacing(20); lay.addWidget(section_title("Always-on host")); lay.addSpacing(10)
        inner = self._rows_card(lay)
        self._switch_row(inner, "Start with Windows",
                         "Host launches itself the moment the PC turns on — 24/7",
                         "start_with_windows", first=True,
                         on_change=lambda v: self.autostart_setter(v))
        self._switch_row(inner, "Auto-reconnect phone",
                         "Paired phone rejoins by itself after Wi-Fi drops or screen-off",
                         "auto_reconnect")
        self.ui["cable_pill"] = pill_ok("Checking…")
        self.ui["cable_sub"] = self._row(
            inner, "Virtual audio cable",
            "Lets muse.ai/Discord/Zoom hear your phone as a microphone",
            None, self.ui["cable_pill"])
        lay.addStretch(1)
        return w

    def _channel(self, key, v):
        self.host.set_setting(key, v)

    def _toggle_mic_mute(self):
        self.host.set_setting("muted", not self.host.state["muted"])
        self.refresh()

    def _toggle_speaker_mute(self):
        # Mute keeps the stream + volume; unmute restores the level.
        self.host.set_setting(
            "speaker_muted",
            not self.host.state.get("speaker_muted", False))
        self.refresh()

    def _disconnect_clicked(self):
        if self.host.session:
            self.host.disconnect_user()
        elif self.host.user_disconnected:
            self.host.reconnect_user()
        else:
            self.select_page("devices")
        self.refresh()

    def _page_mic(self):
        self.ui["mute_btn"] = button("Mute", icon="mic_off")
        self.ui["mute_btn"].clicked.connect(self._mute_clicked)
        w, lay = self._page("Microphone", "Your phone becomes this PC's microphone.",
                            self.ui["mute_btn"])
        self._alert_banner(lay, "mic")
        lay.addSpacing(14)
        inner = self._rows_card(lay)
        self.ui["mic_route_combo"], self.ui["mic_route_hint"] = self._combo_field(
            inner, "Where the phone microphone plays",
            "Automatic = virtual microphone only. Your voice is never played "
            "on the PC speakers unless you turn speaker monitor on below.",
            first=True)
        self.ui["mic_route_combo"].currentIndexChanged.connect(self._mic_route_changed)
        self.ui["gain_slider"], _ = self._slider_field(
            inner, "Microphone gain", -12, 12, int(self.host.settings["gain_db"]),
            lambda v: "%+d dB" % v,
            lambda v: self.host.set_setting("gain_db", v))
        wrap = QWidget(); wl = QVBoxLayout(wrap)
        wl.setContentsMargins(18, 14, 18, 14); wl.setSpacing(8)
        head = QHBoxLayout(); head.addWidget(label("Input level", 14, 650))
        head.addStretch(1)
        self.ui["mic_level_out"] = label("— dB", 12, 600, C["muted"])
        head.addWidget(self.ui["mic_level_out"]); wl.addLayout(head)
        self.ui["meter_mic_big"] = Meter(bars=28)
        self.ui["meter_mic_big"].setFixedSize(640, 26)
        wl.addWidget(self.ui["meter_mic_big"])
        line = QFrame(); line.setFixedHeight(1)
        line.setStyleSheet("background:%s;margin-left:18px" % C["border"])
        inner.addWidget(line); inner.addWidget(wrap)
        self._switch_row(
            inner, "Hear myself on PC speakers (monitor)",
            "OFF by default. Only turn this on to hear your own voice on this "
            "PC's speakers — feedback/echo risk if the phone mic can hear "
            "them. Apps still hear you through the virtual microphone.",
            "monitor_speakers")
        lay.addSpacing(20); lay.addWidget(section_title("Voice processing")); lay.addSpacing(10)
        inner = self._rows_card(lay)
        self._switch_row(inner, "Noise gate",
                         "Silences fan, keyboard and room noise between words",
                         "noise_gate", first=True)
        self.ui["ptt_pill"] = pill_ok("Not held")
        self._switch_row(inner, "Push-to-talk",
                         "Phone mic is live only while the phone button is held",
                         "ptt_enabled")
        self.ui["ptt_sub"] = self._row(inner, "Push-to-talk state",
                                       "Shows live whether the phone button is held",
                                       None, self.ui["ptt_pill"])
        # Virtual microphone: automatic one-click setup (VB-CABLE is
        # downloaded from VB-Audio at install time, never bundled).
        lay.addSpacing(20); lay.addWidget(section_title("Virtual microphone"))
        lay.addSpacing(10)
        inner = self._rows_card(lay)
        self.ui["wizard_sub"] = self._row(
            inner, "Virtual microphone driver",
            "Checking this PC…", "download", None, first=True)
        self.ui["vmic_instruction"] = label(
            "In muse.ai / Discord / Zoom, select microphone: CABLE Output",
            15, 750, C["fg"], wrap=True)
        self.ui["vmic_instruction"].setContentsMargins(18, 4, 18, 4)
        inner.addWidget(self.ui["vmic_instruction"])
        self.ui["vmic_status"] = label("", 12, 400, C["muted"], wrap=True)
        self.ui["vmic_status"].setContentsMargins(18, 0, 18, 8)
        inner.addWidget(self.ui["vmic_status"])
        btns = QWidget(); bl = QHBoxLayout(btns)
        bl.setContentsMargins(18, 4, 18, 12); bl.setSpacing(10)
        self.ui["vmic_install_btn"] = button(
            "Install virtual microphone", primary=True, icon="download")
        self.ui["vmic_install_btn"].clicked.connect(self._install_vmic_clicked)
        again = button("Check again", icon="refresh")
        again.clicked.connect(lambda: (self.audio.check_again(), self.refresh()))
        donate = button("VB-Audio donation page", icon="plug")
        donate.clicked.connect(lambda: webbrowser.open(VB_CABLE_PAGE))
        bl.addWidget(self.ui["vmic_install_btn"]); bl.addWidget(again)
        bl.addWidget(donate); bl.addStretch(1)
        inner.addWidget(btns)
        # Self-test + default-device fix (v1.0.2): prove the cable path
        # end to end, and undo a virtual cable becoming Windows default.
        self.ui["mic_test_pill"] = pill_ok("Not run yet")
        self.ui["mic_test_sub"] = self._row(
            inner, "Microphone self-test",
            "Plays a test tone into the virtual cable and listens on the "
            "microphone apps select — proves muse.ai/Discord/Zoom will "
            "hear your phone. Mic and speaker work together (full duplex).",
            "mic", self.ui["mic_test_pill"])
        btns2 = QWidget(); bl2 = QHBoxLayout(btns2)
        bl2.setContentsMargins(18, 4, 18, 12); bl2.setSpacing(10)
        self.ui["mic_test_btn"] = button("Test microphone", primary=True,
                                         icon="check")
        self.ui["mic_test_btn"].clicked.connect(
            lambda: (self.audio.test_microphone_async(), self.refresh()))
        self.ui["fix_defaults_btn"] = button("Fix default device",
                                             icon="speaker")
        self.ui["fix_defaults_btn"].clicked.connect(
            lambda: self.audio.fix_default_devices_async())
        bl2.addWidget(self.ui["mic_test_btn"])
        bl2.addWidget(self.ui["fix_defaults_btn"])
        bl2.addStretch(1)
        inner.addWidget(btns2)
        self.ui["defaults_sub"] = label("", 12, 400, C["muted"], wrap=True)
        self.ui["defaults_sub"].setContentsMargins(18, 0, 18, 8)
        inner.addWidget(self.ui["defaults_sub"])
        steps = label(
            "One click does everything: Lynvia downloads VB-CABLE from "
            "vb-audio.com, verifies it, installs it silently (Windows will "
            "ask for administrator permission), and restarts the audio "
            "service. If Windows asks, restart the PC once. Then select the "
            "microphone named above in muse.ai / Discord / Zoom — your "
            "voice will not come out of the PC speakers.",
            12, 400, C["muted"], wrap=True)
        steps.setContentsMargins(18, 0, 18, 8); inner.addWidget(steps)
        attrib = label(ATTRIBUTION, 12, 400, C["faint"], wrap=True)
        attrib.setContentsMargins(18, 0, 18, 16); inner.addWidget(attrib)
        lay.addStretch(1)
        return w

    def _install_vmic_clicked(self):
        import threading
        from lynvia_vmic import request_install_elevated, read_result
        result = os.path.join(self.host.data_dir, "vmic_install_result.json")
        try:
            os.remove(result)
        except OSError:
            pass
        self.ui["vmic_status"].setText(
            "Starting automatic setup — approve the Windows administrator "
            "prompt. Downloading VB-CABLE from vb-audio.com…")
        self.ui["vmic_install_btn"].setEnabled(False)
        def work():
            ok = request_install_elevated(result, self.host.log)
            if not ok:
                self.host.log("virtual mic helper did not start")
        threading.Thread(target=work, daemon=True).start()
        self._vmic_poll_until = time.time() + 600

    def _mute_clicked(self):
        self.host.set_setting("muted", not self.host.state["muted"])
        self.refresh()

    def _mic_route_changed(self, _idx):
        data = self.ui["mic_route_combo"].currentData()
        if data:
            self.host.set_setting("mic_route", data)

    def _page_speaker(self):
        w, lay = self._page("Speaker", "PC sound plays on your phone — speaker or headphones.")
        inner = self._rows_card(lay)
        self.ui["spk_source_combo"], self.ui["spk_source_hint"] = self._combo_field(
            inner, "PC sound source (WASAPI loopback)",
            "Lynvia captures this output and streams it to the phone.", first=True)
        self.ui["spk_source_combo"].currentIndexChanged.connect(
            lambda _i: self.host.set_setting(
                "speaker_source", self.ui["spk_source_combo"].currentData() or "auto"))
        self.ui["volume_slider"], _ = self._slider_field(
            inner, "Volume on phone", 0, 100, int(self.host.state["volume"] * 100),
            lambda v: "%d%%" % v,
            lambda v: self.host.set_setting("volume", v / 100.0))
        wrap = QWidget(); wl = QVBoxLayout(wrap)
        wl.setContentsMargins(18, 14, 18, 14); wl.setSpacing(8)
        wl.addWidget(label("Streaming mode", 14, 650))
        self.ui["mode_seg"] = Segmented(["Low latency · calls", "High quality · music"],
                                        0 if self.host.state["mode"] == "low" else 1)
        self.ui["mode_seg"].changed.connect(
            lambda i: self.host.set_setting("mode", "low" if i == 0 else "quality"))
        wl.addWidget(self.ui["mode_seg"])
        self.ui["mode_hint"] = label("", 12, 400, C["muted"], wrap=True)
        wl.addWidget(self.ui["mode_hint"])
        line = QFrame(); line.setFixedHeight(1)
        line.setStyleSheet("background:%s;margin-left:18px" % C["border"])
        inner.addWidget(line); inner.addWidget(wrap)
        lay.addSpacing(20); lay.addWidget(section_title("Audio")); lay.addSpacing(10)
        inner = self._rows_card(lay)
        self._switch_row(inner, "Stereo", "Left / right channels kept separate",
                         "stereo", first=True)
        self.ui["chan_icon_speaker_page"] = ChannelIconButton(
            "speaker", "speaker_off", "Click to mute / unmute phone sound")
        self.ui["chan_icon_speaker_page"].clicked.connect(
            self._toggle_speaker_mute)
        self.ui["spk_muted_pill"] = pill_warn("Muted")
        self.ui["spk_muted_pill"].setVisible(False)
        self.ui["spk_status_sub"] = self._row(
            inner, "Capture status", "Waiting for a phone to connect", "speaker",
            self.ui["spk_muted_pill"],
            icon_widget=self.ui["chan_icon_speaker_page"])
        fix_btn = button("Fix default device", icon="speaker")
        fix_btn.clicked.connect(
            lambda: self.audio.fix_default_devices_async())
        self._row(inner, "Windows default playback device",
                  "Must be your real speakers/headset — never the virtual "
                  "cable, or PC sound vanishes into the cable. Lynvia "
                  "captures a real output for the phone either way, and "
                  "mic + speaker run together (full duplex).",
                  None, fix_btn)
        lay.addStretch(1)
        return w

    def _page_touchpad(self):
        self.ui["tp_pill2"] = pill_ok("Waiting")
        w, lay = self._page("Touchpad & mouse", "Your phone screen drives this PC's cursor.",
                            self.ui["tp_pill2"])
        inner = self._rows_card(lay)
        self.ui["sens_slider"], _ = self._slider_field(
            inner, "Cursor sensitivity", 5, 30,
            int(self.host.state["sensitivity"] * 10),
            lambda v: "%.1f×" % (v / 10.0),
            lambda v: self.host.set_setting("sensitivity", v / 10.0),
            hint="Applied on the phone; changes take effect immediately.", first=True)
        wrap = QWidget(); wl = QVBoxLayout(wrap)
        wl.setContentsMargins(18, 14, 18, 14); wl.setSpacing(8)
        wl.addWidget(label("Scroll direction", 14, 650))
        self.ui["scroll_seg"] = Segmented(
            ["Natural", "Classic"], 1 if self.host.settings["scroll_classic"] else 0)
        self.ui["scroll_seg"].changed.connect(
            lambda i: self.host.set_setting("scroll_classic", i == 1))
        wl.addWidget(self.ui["scroll_seg"])
        line = QFrame(); line.setFixedHeight(1)
        line.setStyleSheet("background:%s;margin-left:18px" % C["border"])
        inner.addWidget(line); inner.addWidget(wrap)
        lay.addSpacing(20); lay.addWidget(section_title("Input")); lay.addSpacing(10)
        inner = self._rows_card(lay)
        sw = Switch(bool(self.host.state["touchpad"]))
        sw.toggled.connect(lambda v: self._channel("touchpad", v))
        self.ui["sw_touchpad_page"] = sw
        self._row(inner, "Touchpad & mouse input",
                  "Move, click and scroll from the connected phone",
                  "touchpad", sw, first=True)
        self._switch_row(inner, "Keyboard & media remote",
                         "Type on the phone, control volume and playback on this PC",
                         "keyboard_media")
        self.ui["last_input_sub"] = self._row(
            inner, "Last input received", "Nothing yet this session", None,
            pill_ok("Listening"))
        lay.addStretch(1)
        return w

    def _page_devices(self):
        w, lay = self._page("Devices", "Pair once. After that, connection is automatic — "
                                       "nearby devices appear and leave in real time.")
        c = card(); row = QHBoxLayout(c); row.setContentsMargins(22, 22, 22, 22)
        row.setSpacing(22)
        self.ui["qr"] = QrWidget(); row.addWidget(self.ui["qr"])
        texts = QVBoxLayout(); texts.setSpacing(8)
        texts.addWidget(label("Scan with the Lynvia phone app", 16, 700))
        texts.addWidget(label("Same Wi-Fi network, or Tailscale from anywhere. "
                              "No account, no login.", 13, 400, C["muted"], wrap=True))
        code_row = QHBoxLayout(); code_row.setSpacing(10)
        self.ui["pair_code"] = label("000 000", 20, 700)
        self.ui["pair_code"].setStyleSheet(
            "background:%s;border:1px dashed %s;border-radius:12px;padding:8px 14px;"
            "letter-spacing:3px" % (C["input"], C["border2"]))
        code_row.addWidget(self.ui["pair_code"])
        regen = button("New code", icon="refresh")
        regen.clicked.connect(lambda: (self.host.regenerate_code(), self.refresh()))
        code_row.addWidget(regen); code_row.addStretch(1)
        texts.addLayout(code_row)
        texts.addWidget(label("Or type this code on the phone.", 12, 400, C["muted"]))
        self.ui["pair_ip"] = label("", 12, 400, C["faint"], wrap=True)
        texts.addWidget(self.ui["pair_ip"])
        texts.addWidget(label("Typing the address manually on the phone? Use the "
                              "LAN address on the same Wi-Fi, the Tailscale "
                              "address from anywhere else.", 12, 400, C["muted"],
                              wrap=True))
        texts.addStretch(1)
        row.addLayout(texts, 1); lay.addWidget(c)
        lay.addSpacing(20); lay.addWidget(section_title("Nearby & paired"))
        lay.addSpacing(10)
        self.ui["devices_card"] = card()
        self.ui["devices_inner"] = QVBoxLayout(self.ui["devices_card"])
        self.ui["devices_inner"].setContentsMargins(0, 0, 0, 0)
        self.ui["devices_inner"].setSpacing(0)
        lay.addWidget(self.ui["devices_card"])
        lay.addStretch(1)
        return w

    def _page_settings(self):
        w, lay = self._page("Settings", "Host behaviour on this PC.")
        inner = self._rows_card(lay)
        wrap = QWidget(); wl = QVBoxLayout(wrap)
        wl.setContentsMargins(18, 14, 18, 14); wl.setSpacing(8)
        wl.addWidget(label("This PC's name", 14, 650))
        self.ui["pc_name_edit"] = QLineEdit(self.host.settings["pc_name"])
        self.ui["pc_name_edit"].setStyleSheet(
            "height:40px;border:1px solid %s;border-radius:12px;padding:0 12px;"
            "font-family:Inter;font-size:14px" % C["border2"])
        self.ui["pc_name_edit"].editingFinished.connect(
            lambda: self.host.set_setting(
                "pc_name", self.ui["pc_name_edit"].text().strip() or
                self.host.settings["pc_name"]))
        wl.addWidget(self.ui["pc_name_edit"])
        wl.addWidget(label("Shown on the phone and in the nearby list.",
                           12, 400, C["muted"]))
        inner.addWidget(wrap)
        self._switch_row(inner, "Start with Windows",
                         "Host is ready before you even sit down — 24/7",
                         "start_with_windows",
                         on_change=lambda v: self.autostart_setter(v))
        self._switch_row(inner, "Minimise to system tray",
                         "Minimising keeps Lynvia running quietly in the background",
                         "minimise_to_tray")
        self._switch_row(inner, "Close button goes to tray",
                         "Closing the window keeps the phone connected; quit from "
                         "the tray icon", "close_to_tray")
        lay.addSpacing(20); lay.addWidget(section_title("This PC")); lay.addSpacing(10)
        inner = self._rows_card(lay)
        arch = arch_label()
        self._row(inner, "Windows · %s" % arch,
                  "Lynvia Host v%s · %s" % (VERSION, arch),
                  None, pill_ok("Supported"), first=True)
        self.ui["addresses_sub"] = self._row(
            inner, "This PC's addresses",
            "Checking network adapters…", None, pill_ok("Manual connect"))
        self._row(inner, "All features unlocked",
                  "No premium tier, no ads, no account", None, pill_ok("Full"))
        donate_btn = button("Donate to VB-Audio", icon="plug")
        donate_btn.clicked.connect(lambda: webbrowser.open(VB_CABLE_PAGE))
        self._row(inner, "About the virtual microphone", ATTRIBUTION,
                  None, donate_btn)
        log_btns = QWidget(); bl = QHBoxLayout(log_btns)
        bl.setContentsMargins(0, 0, 0, 0); bl.setSpacing(8)
        copy_btn = button("Copy path", icon="copy")
        copy_btn.clicked.connect(
            lambda: QApplication.clipboard().setText(self.host.log_path))
        open_btn = button("Open folder", icon="folder")
        open_btn.clicked.connect(
            lambda: webbrowser.open("file:///" + os.path.dirname(self.host.log_path)
                                    .replace("\\", "/")))
        bl.addWidget(copy_btn); bl.addWidget(open_btn)
        self._row(inner, "Log file", self.host.log_path, None, log_btns)
        lay.addStretch(1)
        return w

    def changeEvent(self, e):
        from PyQt5.QtCore import QEvent
        if (e.type() == QEvent.WindowStateChange and self.isMinimized()
                and self.host.settings.get("minimise_to_tray", True)):
            QTimer.singleShot(0, self.hide)
        super().changeEvent(e)

    def _set_connected_pulse(self, connected):
        """Soft breathing pulse on the sidebar status dot while the
        phone is connected; stops cleanly (full opacity) otherwise."""
        if connected and self._pulse_anim is None:
            effect = QGraphicsOpacityEffect(self.ui["side_dot"])
            self.ui["side_dot"].setGraphicsEffect(effect)
            anim = QPropertyAnimation(effect, b"opacity", self)
            anim.setDuration(1600)
            anim.setStartValue(1.0); anim.setKeyValueAt(0.5, 0.35)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.InOutSine)
            anim.setLoopCount(-1)
            anim.start()
            self._pulse_anim = anim
        elif not connected and self._pulse_anim is not None:
            self._pulse_anim.stop(); self._pulse_anim = None
            self.ui["side_dot"].setGraphicsEffect(None)

    # ---------- live refresh ----------
    def refresh(self):
        snap = self.host.snapshot()
        sess, state, settings, audio = (snap["session"], snap["state"],
                                        snap["settings"], snap["audio"])
        connected = bool(sess)
        # sidebar + tray
        self.ui["side_state"].setText("Phone connected" if connected else "Host running")
        self.ui["side_dot"].setStyleSheet(
            "color:%s;font-size:10px;background:transparent" %
            ("#32d583" if connected else "#f79009"))
        self._set_connected_pulse(connected)
        self.ui["side_sub"].setText(
            ("%s is linked.\nMic, speaker, touchpad live." % sess["name"]) if connected
            else ("Reconnect paused.\nPress Reconnect in Overview."
                  if snap["user_disconnected"] else
                  "Starts with Windows.\nYour phone reconnects itself."))
        if self._tray_connected != connected:
            self._tray_connected = connected
            self.tray.setIcon(QIcon(logo_pixmap(64, connected=connected)))
        self.tray_status.setText("Lynvia Host — %s" %
                                 ("%s connected" % sess["name"] if connected
                                  else "waiting for phone"))
        # overview
        if connected:
            batt = ""
            dev = next((d for d in snap["devices"] if d["id"] == sess["id"]), None)
            b = (dev or {}).get("battery", state.get("battery"))
            if b is not None:
                batt = " · battery %d%%" % b
            self.ui["conn_title"].setText("%s connected" % sess["name"])
            via = via_label(sess["ip"])
            self.ui["conn_sub"].setText(
                "%s%s · paired device, auto-reconnect %s%s" %
                (sess["ip"], (" via " + via) if via else "",
                 "on" if settings["auto_reconnect"] else "off", batt))
        else:
            self.ui["conn_title"].setText(
                "Disconnected" if snap["user_disconnected"] else "Waiting for your phone")
            self.ui["conn_sub"].setText(
                "Press Reconnect — your paired phone will rejoin by itself."
                if snap["user_disconnected"] else
                "This PC: %s (%s). Open Lynvia on the phone, or pair from Devices."
                % (settings["pc_name"],
                   address_line(snap.get("adapters"), snap.get("ips")) or snap["ip"]))
        self.ui["disconnect_btn"].setText(
            "Disconnect" if connected else
            ("Reconnect" if snap["user_disconnected"] else "Pair a phone"))
        self.ui["stat_latency"].setText(
            "%d ms" % snap["latency_ms"] if snap["latency_ms"] is not None else "—")
        self.ui["stat_audio_rate"].setText("48 kHz")
        up = snap["uptime"]
        self.ui["stat_uptime"].setText("%02d:%02d:%02d" % (up // 3600, up // 60 % 60, up % 60))
        mic_muted = bool(state["muted"])
        spk_muted = bool(state.get("speaker_muted", False))
        self.ui["meter_mic"].set_level(
            snap["mic_level"] if state["mic"] and not mic_muted else 0)
        self.ui["meter_speaker"].set_level(
            snap["spk_level"] if state["speaker"] and not spk_muted else 0)
        self.ui["meter_mic_big"].set_level(
            snap["mic_level"] if state["mic"] and not mic_muted else 0)
        self.ui["chan_icon_mic"].set_muted(mic_muted)
        self.ui["chan_icon_speaker"].set_muted(spk_muted)
        self.ui["chan_icon_speaker_page"].set_muted(spk_muted)
        self.ui["muted_pill_mic"].setVisible(mic_muted)
        self.ui["muted_pill_speaker"].setVisible(spk_muted)
        self.ui["spk_muted_pill"].setVisible(spk_muted)
        self.ui["chan_sub_mic"].setText(
            self.ui["chan_sub_base_mic"] +
            (" · Muted — click the mic icon to unmute" if mic_muted else ""))
        self.ui["chan_sub_speaker"].setText(
            self.ui["chan_sub_base_speaker"] +
            (" · Muted — click the speaker icon to unmute"
             if spk_muted else ""))
        lvl = snap["mic_level"]
        self.ui["mic_level_out"].setText(
            "muted" if state["muted"] else
            ("−∞ dB" if lvl <= 0.001 else "%d dB" % round(20 * math.log10(lvl))))
        tp_text = "Active" if connected and state["touchpad"] else \
            ("Off" if not state["touchpad"] else "Ready")
        for k in ("tp_pill", "tp_pill2"):
            self.ui[k].setText("✓  " + tp_text)
        # switches reflect state (incl. changes made on the phone)
        for key in ("mic", "speaker", "touchpad"):
            self.ui["sw_" + key].setChecked(bool(state[key]))
        self.ui["sw_touchpad_page"].setChecked(bool(state["touchpad"]))
        for key in ("start_with_windows", "auto_reconnect", "noise_gate",
                    "ptt_enabled", "stereo", "keyboard_media",
                    "minimise_to_tray", "close_to_tray", "monitor_speakers"):
            if "sw_" + key in self.ui:
                self.ui["sw_" + key].setChecked(bool(settings[key]))
        self.ui["mute_btn"].setText("Unmute" if state["muted"] else "Mute")
        self.ui["ptt_pill"].setText("✓  Held — mic live" if state["ptt"]
                                    else "Not held")
        self.ui["mode_seg"].set_index(0 if state["mode"] == "low" else 1)
        self.ui["mode_hint"].setText(
            "10 ms frames, ~30 ms jitter buffer — lip-sync safe for calls and games."
            if state["mode"] == "low" else
            "20 ms frames, ~120 ms jitter buffer — steadier for music.")
        self.ui["scroll_seg"].set_index(1 if settings["scroll_classic"] else 0)
        if not self.ui["gain_slider"].isSliderDown():
            self.ui["gain_slider"].setValue(int(settings["gain_db"]))
        if not self.ui["volume_slider"].isSliderDown():
            self.ui["volume_slider"].setValue(int(state["volume"] * 100))
        if not self.ui["sens_slider"].isSliderDown():
            self.ui["sens_slider"].setValue(int(state["sensitivity"] * 10))
        self.ui["last_input_sub"].setText(snap["last_input"] or "Nothing yet this session")
        # virtual microphone honesty: driver, routing target, exact name
        # to select in muse.ai/Discord/Zoom; monitor state explicit.
        capture = audio.get("capture_name") or "CABLE Output"
        if audio.get("vb_cable_found"):
            self.ui["cable_pill"].setText("✓  Installed")
            self.ui["cable_pill"].set_pill(C["success_soft"], C["success"])
            self.ui["cable_sub"].setText(
                "%s found — in muse.ai/Discord/Zoom select microphone: %s"
                % (audio["cable_name"], capture))
            self.ui["wizard_sub"].setText(
                "Installed: %s. Routing: %s. Speaker monitor is %s.%s"
                % (audio["cable_name"], audio["mic_route"],
                   "ON" if audio.get("monitor_on") else "off",
                   (" Stream: %s." % audio["mic_stream"])
                   if audio.get("mic_stream") else ""))
            self.ui["vmic_install_btn"].setVisible(False)
        elif audio["cable_found"]:
            # AudioRelay/VoiceMeeter leftover only: NOT installed as far
            # as Lynvia is concerned (v1.0.1 silent failure).
            self.ui["cable_pill"].setText("VB-CABLE missing")
            self.ui["cable_pill"].set_pill(C["warning_soft"], C["warning"])
            self.ui["cable_sub"].setText(
                "Only a %s endpoint (%s) exists — it does not route unless "
                "that app runs. Install VB-CABLE below."
                % (audio.get("vmic_kind"), audio["cable_name"]))
            self.ui["wizard_sub"].setText(
                "VB-CABLE not installed yet (only %s found). One click "
                "below downloads VB-CABLE from vb-audio.com and installs "
                "it for you." % audio["cable_name"])
            self.ui["vmic_install_btn"].setVisible(True)
        else:
            self.ui["cable_pill"].setText("Not installed")
            self.ui["cable_pill"].set_pill(C["warning_soft"], C["warning"])
            self.ui["cable_sub"].setText(
                "Not installed yet — open Microphone and press “Install "
                "virtual microphone” (automatic). Speaker monitor is off, "
                "so your voice will not play on the PC speakers.")
            self.ui["wizard_sub"].setText(
                "VB-CABLE installed but endpoints not visible — restart "
                "the PC once to finalize the driver."
                if audio.get("vmic_state") == "reboot" else
                "Not installed yet. One click below downloads VB-CABLE from "
                "vb-audio.com and installs it for you — no manual hunting.")
            self.ui["vmic_install_btn"].setVisible(True)
        self.ui["vmic_instruction"].setText(
            "In muse.ai / Discord / Zoom, select microphone: %s"
            % (capture if audio.get("vb_cable_found")
               else "CABLE Output (after installing VB-CABLE below)"))
        # poll an in-app install result, if one is running
        if getattr(self, "_vmic_poll_until", 0) > time.time():
            from lynvia_vmic import read_result
            res = read_result(os.path.join(
                self.host.data_dir, "vmic_install_result.json"))
            if res:
                self._vmic_poll_until = 0
                self.ui["vmic_status"].setText(res.get("message", ""))
                self.ui["vmic_install_btn"].setEnabled(True)
                self.audio.check_again()
            elif audio["cable_found"]:
                self._vmic_poll_until = 0
                self.ui["vmic_install_btn"].setEnabled(True)
        self.ui["mic_route_hint"].setText(audio["mic_route"])
        self.ui["spk_source_hint"].setText(audio["speaker_source"])
        self.ui["spk_status_sub"].setText(
            ("Muted — click the speaker icon to unmute. "
             if spk_muted else "") + audio["speaker_source"])
        # alert banners (Overview + Microphone) + tray notification
        # once. The gate applies dismissal; a resolved alert clears
        # immediately on this refresh (auto-clear), a new one slides in.
        alert = self._alert_gate.update(audio.get("alert"))
        self._alert_action_kind = alert["action"] if alert else ""
        action_labels = {"install_vmic": "Install virtual microphone",
                         "fix_defaults": "Fix default device",
                         "test_mic": "Test microphone",
                         "check_again": "Check again"}
        for prefix in ("ov", "mic"):
            frame = self.ui[prefix + "_alert_frame"]
            if alert:
                self.ui[prefix + "_alert_text"].setText(
                    "⚠  " + alert["text"])
                btn = self.ui[prefix + "_alert_btn"]
                btn.setText(action_labels.get(alert["action"], "Fix now"))
                btn.setEnabled(True)
                frame.setStyleSheet(
                    "#alertBanner{background:%s;border:1.5px solid %s;"
                    "border-radius:16px}"
                    % ((C["warning_soft"], C["danger"])
                       if alert["severity"] == "danger"
                       else (C["warning_soft"], C["warning"])))
            self._set_banner_visible(prefix, bool(alert))
        alert_kind = alert["kind"] if alert else ""
        if alert_kind and alert_kind != getattr(self, "_last_alert_kind", ""):
            self.tray.showMessage(
                "Lynvia needs attention", alert["text"],
                QSystemTrayIcon.Warning, 8000)
        self._last_alert_kind = alert_kind
        # microphone self-test result + Windows defaults honesty
        test = audio.get("mic_test") or {}
        test_labels = {"pass": "✓  PASS", "fail": "✗  FAIL",
                       "running": "Testing…", "idle": "Not run yet"}
        self.ui["mic_test_pill"].setText(
            test_labels.get(test.get("state"), "Not run yet"))
        self.ui["mic_test_pill"].set_pill(
            *((C["success_soft"], C["success"])
              if test.get("state") == "pass"
              else (C["warning_soft"], C["danger"])
              if test.get("state") == "fail"
              else (C["primary_soft"], C["primary_ink"])))
        if test.get("message"):
            self.ui["mic_test_sub"].setText(test["message"])
        self.ui["mic_test_btn"].setEnabled(test.get("state") != "running")
        note = recording_default_note(audio)
        self.ui["defaults_sub"].setText(
            "Windows defaults — playback: %s%s · recording: %s. %s"
            % (audio.get("default_output") or "unknown",
               " (virtual cable — press “Fix default device”)"
               if audio.get("default_output_virtual") else "",
               audio.get("default_input") or "unknown",
               note or "Lynvia keeps your defaults unchanged during "
                       "driver setup."))
        self._refresh_combos(audio, settings)
        # devices page
        code = snap["pair_code"]
        self.ui["pair_code"].setText(code[:3] + " " + code[3:])
        self.ui["pair_ip"].setText(
            "This PC: %s · %s" % (settings["pc_name"],
                                   address_line(snap.get("adapters"),
                                                snap.get("ips")) or snap["ip"]))
        self.ui["addresses_sub"].setText(
            (address_line(snap.get("adapters"), snap.get("ips")) or snap["ip"]) +
            " — type the LAN address on the same Wi-Fi, or the Tailscale "
            "address from anywhere else.")
        self.ui["qr"].set_text(snap["pair_uri"])
        self._refresh_devices(snap)

    def _refresh_combos(self, audio, settings):
        sig = (tuple(o["name"] for o in audio["outputs"]),
               tuple(o["name"] for o in audio["loopbacks"]),
               settings["mic_route"], settings["speaker_source"])
        if sig == self._combo_sig:
            return
        self._combo_sig = sig
        combo = self.ui["mic_route_combo"]; combo.blockSignals(True); combo.clear()
        combo.addItem("Automatic — virtual microphone only (never speakers)",
                      "auto")
        for o in audio["outputs"]:
            combo.addItem(o["name"], "device:" + o["name"])
        combo.addItem("Off — receive only, play nowhere", "off")
        idx = combo.findData(settings["mic_route"])
        combo.setCurrentIndex(max(0, idx)); combo.blockSignals(False)
        combo = self.ui["spk_source_combo"]; combo.blockSignals(True); combo.clear()
        combo.addItem("Automatic — real output device (never virtual cable)",
                      "auto")
        from lynvia_vmic import is_virtual_endpoint_name
        for o in audio["loopbacks"]:
            if is_virtual_endpoint_name(o["name"]):
                continue    # capturing a cable = silence/feedback
            combo.addItem(o["name"].replace(" [Loopback]", ""),
                          "device:" + o["name"])
        idx = combo.findData(settings["speaker_source"])
        combo.setCurrentIndex(max(0, idx)); combo.blockSignals(False)

    def _refresh_devices(self, snap):
        # One row per physical device (core already dedupes; do it
        # again here so a stale paired copy can never render twice).
        devices = dedupe_devices(snap["devices"])
        sig = tuple((d["id"], d["online"], d["connected"], d["paired"],
                     d.get("battery"), d.get("latency"), d.get("ip"),
                     tuple(d.get("ips") or []), d.get("via")) for d in devices)
        if sig == self._devices_sig:
            return
        self._devices_sig = sig
        inner = self.ui["devices_inner"]
        while inner.count():
            item = inner.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not devices:
            self._row(inner, "No devices nearby yet",
                      "Devices on this Wi-Fi appear here within a second and "
                      "disappear a few seconds after they leave.",
                      "phone", None, first=True)
            return
        for i, d in enumerate(devices):
            right = QWidget(); rl = QHBoxLayout(right)
            rl.setContentsMargins(0, 0, 0, 0); rl.setSpacing(8)
            if d.get("via"):
                rl.addWidget(pill_neutral(d["via"]))
            if d["connected"]:
                rl.addWidget(pill_ok("Connected"))
                b = button("Disconnect", danger=True)
                b.clicked.connect(self.host.disconnect_user); rl.addWidget(b)
            elif d["online"]:
                b = button("Connect" if d["paired"] else "Pair",
                           primary=d["paired"])
                if d["paired"]:
                    b.clicked.connect(lambda _, dev=d: self.host.request_connect(dev))
                else:
                    b.clicked.connect(lambda: self.ui["qr"].setFocus())
                rl.addWidget(b)
            if d["paired"] and not d["connected"]:
                # Forget only when not connected; removes every merged
                # record (current id + any stale duplicate id).
                f = button("Forget", icon="trash")
                ids = list(d.get("ids") or [d["id"]])
                f.clicked.connect(
                    lambda _, ids=ids: [self.host.forget_device(i)
                                        for i in ids])
                rl.addWidget(f)
            bits = []
            if d.get("ip"): bits.append(d["ip"])
            if d.get("battery") is not None: bits.append("battery %d%%" % d["battery"])
            if d.get("latency") is not None and d["online"]:
                bits.append("%d ms" % d["latency"])
            if d["paired"]: bits.append("paired")
            if not d["online"]:
                bits.append("last seen " + (time.strftime(
                    "%H:%M", time.localtime(d["last_seen"])) if d.get("last_seen")
                    else "—"))
            title = ("● " if d["online"] else "○ ") + d.get("name", "Device")
            self._row(inner, title, " · ".join(bits) or d.get("type", "phone"),
                      "phone", right, first=(i == 0))
            row_w = inner.itemAt(inner.count() - 1).widget()
            if row_w is not None and self._current_page == "devices":
                def pop(w=row_w):
                    eff = QGraphicsOpacityEffect(w)
                    w.setGraphicsEffect(eff)
                    a = QPropertyAnimation(eff, b"opacity", self)
                    a.setDuration(300); a.setStartValue(0.0)
                    a.setEndValue(1.0)
                    a.setEasingCurve(QEasingCurve.OutCubic)
                    a.finished.connect(lambda: w.setGraphicsEffect(None))
                    a.start(); self._page_anims.append(a)
                QTimer.singleShot(i * 60, pop)

def load_inter(app_dir):
    """Bundled Inter for EVERY host UI text (v1.0.3 audit): register
    the font, set it as the application font, and pin the family in
    an app-level stylesheet so menus/popups/tooltips/combo lists —
    which do not inherit the main window stylesheet — cannot leak a
    fallback font. Individual widgets also name Inter explicitly."""
    for name in ("Inter.ttf",):
        path = os.path.join(app_dir, name)
        if os.path.exists(path):
            QFontDatabase.addApplicationFont(path)
    font = QFont("Inter", 10)
    QApplication.setFont(font)
    app = QApplication.instance()
    if app is not None:
        app.setStyleSheet(
            "*{font-family:Inter}"
            "QToolTip{font-family:Inter;font-size:12px;background:#101828;"
            "color:#fff;border:0;border-radius:8px;padding:6px 9px}"
            "QMenu{font-family:Inter;font-size:13px;background:#fff;"
            "border:1px solid %s;border-radius:12px;padding:6px}"
            "QMenu::item{border-radius:8px;padding:7px 12px}"
            "QMenu::item:selected{background:%s;color:%s}"
            % (C["border"], C["primary_soft"], C["primary_ink"]))
