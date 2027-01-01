"""Apply phone input events on Windows via SendInput (ctypes).
On non-Windows (tests) events are recorded and described, never faked as applied."""
import os, sys

VK = {"ENTER": 0x0D, "ESC": 0x1B, "TAB": 0x09, "BACKSPACE": 0x08, "DELETE": 0x2E,
      "LEFT": 0x25, "RIGHT": 0x27, "UP": 0x26, "DOWN": 0x28, "HOME": 0x24,
      "END": 0x23, "PAGE_UP": 0x21, "PAGE_DOWN": 0x22, "SPACE": 0x20}
VK.update({"F%d" % i: 0x70 + i - 1 for i in range(1, 13)})
MOD_VK = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B}
MEDIA_VK = {"play_pause": 0xB3, "next": 0xB0, "prev": 0xB1,
            "vol_up": 0xAF, "vol_down": 0xAE, "mute": 0xAD}

class InputApplier:
    def __init__(self, log=None):
        self.log = log or (lambda m: None)
        self.applied = []          # test evidence / last actions
        self._move_acc = [0.0, 0.0]
        self._scroll_acc = [0.0, 0.0]
        self.windows = os.name == "nt"
        if self.windows:
            self._setup_win32()

    def _setup_win32(self):
        import ctypes
        from ctypes import wintypes
        self.ct = ctypes
        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]
        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]
        class _U(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]
        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", _U)]
        self.MOUSEINPUT, self.KEYBDINPUT, self.INPUT = MOUSEINPUT, KEYBDINPUT, INPUT
        self.user32 = ctypes.windll.user32

    def _send(self, inputs):
        n = len(inputs)
        arr = (self.INPUT * n)(*inputs)
        sent = self.user32.SendInput(n, arr, self.ct.sizeof(self.INPUT))
        if sent != n:
            self.log("SendInput sent %d/%d (err %d)" %
                     (sent, n, self.ct.get_last_error()))

    def _mouse(self, flags, dx=0, dy=0, data=0):
        inp = self.INPUT(); inp.type = 0
        inp.u.mi = self.MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, None)
        return inp

    def _key(self, vk=0, scan=0, flags=0):
        inp = self.INPUT(); inp.type = 1
        inp.u.ki = self.KEYBDINPUT(vk, scan, flags, 0, None)
        return inp

    def __call__(self, msg):
        t = msg.get("t")
        desc = t
        if t == "move":
            self._move_acc[0] += float(msg.get("dx", 0))
            self._move_acc[1] += float(msg.get("dy", 0))
            dx, dy = int(self._move_acc[0]), int(self._move_acc[1])
            self._move_acc[0] -= dx; self._move_acc[1] -= dy
            if (dx or dy) and self.windows:
                self._send([self._mouse(0x0001, dx, dy)])  # MOUSEEVENTF_MOVE
            desc = "move %d,%d" % (dx, dy)
        elif t == "click":
            btn = msg.get("button", "left"); act = msg.get("action", "click")
            flags = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010),
                     "middle": (0x0020, 0x0040)}.get(btn, (0x0002, 0x0004))
            seq = []
            if act in ("down", "click"): seq.append(flags[0])
            if act in ("up", "click"): seq.append(flags[1])
            if self.windows:
                self._send([self._mouse(f) for f in seq])
            desc = "click %s %s" % (btn, act)
        elif t == "scroll":
            # Natural scrolling (default): finger down (dy>0) -> content
            # follows finger -> positive wheel. Classic mode inverts dy in
            # the core before it reaches here.
            self._scroll_acc[1] += float(msg.get("dy", 0)) * 120
            self._scroll_acc[0] += float(msg.get("dx", 0)) * 120
            dy, dx = int(self._scroll_acc[1]), int(self._scroll_acc[0])
            self._scroll_acc[1] -= dy; self._scroll_acc[0] -= dx
            if self.windows:
                ins = []
                if dy: ins.append(self._mouse(0x0800, data=dy))   # WHEEL
                if dx: ins.append(self._mouse(0x1000, data=dx))   # HWHEEL
                if ins: self._send(ins)
            desc = "scroll %d,%d" % (dx, dy)
        elif t == "key":
            text = str(msg.get("text", ""))
            if self.windows and text:
                ins = []
                for ch in text:
                    for flags in (0x0004, 0x0004 | 0x0002):  # UNICODE, +KEYUP
                        ins.append(self._key(0, ord(ch), flags))
                self._send(ins)
            desc = "type %r" % text[:40]
        elif t == "keycode":
            code = str(msg.get("code", "")).upper()
            vk = VK.get(code)
            if vk is None and len(code) == 1 and code.isalpha():
                vk = ord(code)  # VK_<letter>: L/D/S/V shortcuts from phone
            mods = [MOD_VK[m] for m in msg.get("mod", []) if m in MOD_VK]
            if self.windows and vk:
                ins = [self._key(m) for m in mods]
                ins += [self._key(vk), self._key(vk, flags=0x0002)]
                ins += [self._key(m, flags=0x0002) for m in reversed(mods)]
                self._send(ins)
            desc = "keycode %s mods=%s" % (code, msg.get("mod", []))
        elif t == "media":
            vk = MEDIA_VK.get(str(msg.get("action", "")))
            if self.windows and vk:
                self._send([self._key(vk), self._key(vk, flags=0x0002)])
            desc = "media %s" % msg.get("action")
        else:
            return ""
        self.applied.append(desc)
        if len(self.applied) > 200:
            del self.applied[:100]
        return desc
