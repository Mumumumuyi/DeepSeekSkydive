# -*- coding: utf-8 -*-
"""Windows 输入注入（ctypes + user32.SendInput），不依赖第三方库。

坐标系：桌面物理像素（进程需已 SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)）。
鼠标绝对移动按整个虚拟桌面 0..65535 归一化（MOUSEEVENTF_VIRTUALDESK），副屏/负坐标同样有效。
"""
import ctypes
import math
import time
from ctypes import wintypes

from user_guard import ClickThrough, foreground

user32 = ctypes.WinDLL("user32", use_last_error=True)

# ---- SendInput constants -------------------------------------------------
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x0100
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

_BUTTONS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}

# 指针速度预设：移动 600px 所需秒数；其它距离按对数缩放（短距离相对更慢，便于看清与打断）
CURSOR_SPEEDS = {"fast": 0.0, "balanced": 0.14, "deliberate": 0.38}

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

MAPVK_VK_TO_VSC = 0

ULONG_PTR = ctypes.c_ulonglong


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
user32.GetCursorPos.restype = wintypes.BOOL


class InputError(Exception):
    pass


class InputInterrupted(Exception):
    """动作执行到一半被急停 / 真人接管打断。"""


# ---- key table ------------------------------------------------------------
_VK = {
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B,
    "tab": 0x09, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
    "insert": 0x2D, "ins": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "capslock": 0x14, "numlock": 0x90, "scrolllock": 0x91,
    "printscreen": 0x2C, "prtsc": 0x2C, "pause": 0x13,
    "minus": 0xBD, "equals": 0xBB, "comma": 0xBC, "period": 0xBE,
    "slash": 0xBF, "backslash": 0xDC, "semicolon": 0xBA, "quote": 0xDE,
    "bracketleft": 0xDB, "bracketright": 0xDD, "backtick": 0xC0,
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C, "lctrl": 0xA2, "rctrl": 0xA3,
    "lalt": 0xA4, "ralt": 0xA5, "lshift": 0xA0, "rshift": 0xA1,
    "apps": 0x5D, "menu": 0x5D,
}
for _i in range(1, 13):
    _VK["f%d" % _i] = 0x6F + _i


def key_name_to_vk(name):
    n = str(name).strip().lower()
    if not n:
        raise InputError("empty key name")
    if n in _VK:
        return _VK[n]
    if len(n) == 1 and n.isalpha():
        return ord(n.upper())
    if len(n) == 1 and n.isdigit():
        return 0x30 + int(n)
    raise InputError("unknown key: %s" % name)


def _vk_scan(vk):
    """给 VK 取扫描码（键盘扩展键需要 EXTENDEDKEY）。"""
    sc = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC) & 0xFF
    return sc


_EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D}


def _mouse_input(flags, dx=0, dy=0, data=0):
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.u.mi = MOUSEINPUT(int(dx), int(dy), int(data) & 0xFFFFFFFF, int(flags), 0, 0)
    return inp


def _key_input(vk=0, scan=0, flags=0):
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return inp


def move_duration(dist, preset="balanced"):
    """对数时间：600px 对应预设时长。"""
    base = CURSOR_SPEEDS.get(str(preset or "").lower(), CURSOR_SPEEDS["balanced"])
    if base <= 0 or dist < 2:
        return 0.0
    return base * math.log2(1.0 + dist / 40.0) / math.log2(1.0 + 600.0 / 40.0)


class WindowsInput:
    """abort_check() 返回 True 时，正在进行的移动/拖拽/打字立刻抛 InputInterrupted。
    own_hwnds()：自家窗口句柄，点击落在它们上面时临时穿透。"""

    last_injected = 0.0      # 最近一次 SendInput 的 time.time()（供真人输入监视器排除自己）

    def __init__(self, cursor_speed="fast", abort_check=None, own_hwnds=None):
        self._held_keys = set()
        self._held_buttons = set()
        self.cursor_speed = cursor_speed
        self.abort_check = abort_check or (lambda: False)
        self.own_hwnds = own_hwnds or (lambda: ())
        self.focus_target = lambda: None    # 自家输入框占着焦点时，按键前调用它把焦点还回去

    def _check(self):
        if self.abort_check():
            raise InputInterrupted("动作被打断")

    # -- low level ---------------------------------------------------------
    @staticmethod
    def screen_size():
        return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))

    @staticmethod
    def cursor_pos():
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return int(pt.x), int(pt.y)

    @staticmethod
    def _send(inputs):
        if not inputs:
            return
        arr = (INPUT * len(inputs))(*inputs)
        WindowsInput.last_injected = time.time()
        sent = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
        if sent != len(inputs):
            raise InputError("SendInput sent %s/%s (err=%s)" % (sent, len(inputs), ctypes.get_last_error()))

    # -- mouse -------------------------------------------------------------
    def _jump(self, x, y):
        vx, vy, vw, vh = (int(user32.GetSystemMetrics(i)) for i in (76, 77, 78, 79))
        nx = int(round((max(vx, min(vx + vw - 1, x)) - vx) * 65535.0 / max(1, vw - 1)))
        ny = int(round((max(vy, min(vy + vh - 1, y)) - vy) * 65535.0 / max(1, vh - 1)))
        self._send([_mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)])

    def move_to(self, x, y, duration=None):
        """按预设速度滑到目标（ease-out）；duration 显式给出时用它。"""
        x0, y0 = self.cursor_pos()
        dur = move_duration(math.hypot(x - x0, y - y0), self.cursor_speed) if duration is None else duration
        t0 = time.perf_counter()
        while dur > 0:
            self._check()
            t = (time.perf_counter() - t0) / dur
            if t >= 1.0:
                break
            e = 1.0 - (1.0 - t) ** 3
            self._jump(x0 + (x - x0) * e, y0 + (y - y0) * e)
            time.sleep(0.008)
        self._check()
        self._jump(x, y)
        time.sleep(0.012)

    def button_down(self, button="left"):
        self._send([_mouse_input(_BUTTONS[button][0])])
        self._held_buttons.add(button)

    def button_up(self, button="left"):
        self._send([_mouse_input(_BUTTONS[button][1])])
        self._held_buttons.discard(button)

    def click(self, x, y, button="left", count=1, hold=0.03):
        if x is not None and y is not None:
            self.move_to(x, y)
            time.sleep(0.02)
        else:
            x, y = self.cursor_pos()
        b = (button or "left").lower()
        with ClickThrough(self.own_hwnds(), x, y):
            for _ in range(max(1, int(count))):
                self._check()
                self.button_down(b)
                try:
                    time.sleep(hold)
                finally:
                    self.button_up(b)
                time.sleep(0.04)

    def drag(self, x1, y1, x2, y2, duration=0.35, via=()):
        """按住左键从起点经 via 途经点到终点；任何打断都保证松开。"""
        self.move_to(x1, y1)
        time.sleep(0.05)
        points = [(x1, y1)] + list(via) + [(x2, y2)]
        total = sum(math.dist(a, b) for a, b in zip(points, points[1:])) or 1.0
        with ClickThrough(self.own_hwnds(), x1, y1):
            self.button_down("left")
            try:
                for a, b in zip(points, points[1:]):
                    n = max(4, int(round(24 * math.dist(a, b) / total)))
                    for i in range(1, n + 1):
                        self._check()
                        t = i / float(n)
                        self._jump(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
                        time.sleep(duration / 24.0)
                time.sleep(0.03)
            finally:
                self.button_up("left")

    def scroll(self, dy, dx=0):
        # 约定：dy>0 = 向下滚（Windows WHEEL 正值是向上，所以取反）
        if dy:
            self._send([_mouse_input(MOUSEEVENTF_WHEEL, 0, 0, int(round(-dy * 120)))])
        if dx:
            self._send([_mouse_input(MOUSEEVENTF_HWHEEL, 0, 0, int(round(dx * 120)))])

    # -- keyboard ----------------------------------------------------------
    def _ensure_focus(self):
        own = self.own_hwnds()
        if own and foreground() in own:
            self.focus_target()
            time.sleep(0.03)

    def key_down(self, vk):
        self._ensure_focus()
        scan = _vk_scan(vk)
        flags = KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0
        self._send([_key_input(vk, scan, flags)])
        self._held_keys.add(vk)

    def key_up(self, vk):
        scan = _vk_scan(vk)
        flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0)
        self._send([_key_input(vk, scan, flags)])
        self._held_keys.discard(vk)

    def press(self, key):
        vk = key_name_to_vk(key)
        self.key_down(vk)
        time.sleep(0.02)
        self.key_up(vk)
        time.sleep(0.02)

    def hotkey(self, combo):
        parts = [p.strip().lower() for p in str(combo).replace(" ", "").split("+") if p.strip()]
        if not parts:
            raise InputError("empty hotkey")
        mods = []
        main = None
        for p in parts:
            if p in ("ctrl", "control", "alt", "shift", "win") and main is None:
                mods.append(key_name_to_vk(p))
            else:
                main = p
        if main is None:
            main = parts[-1]
            mods = [key_name_to_vk(x) for x in parts[:-1]]
        main_vk = key_name_to_vk(main)
        try:
            for m in mods:
                self.key_down(m)
                time.sleep(0.01)
            time.sleep(0.01)
            self.key_down(main_vk)
            time.sleep(0.02)
            self.key_up(main_vk)
        finally:
            for m in reversed(mods):
                self.key_up(m)
                time.sleep(0.01)

    def type_text(self, text):
        self._ensure_focus()
        data = str(text).encode("utf-16-le", errors="ignore")
        for i in range(0, len(data), 2):
            self._check()
            unit = int.from_bytes(data[i:i + 2], "little")
            self._send([_key_input(0, unit, KEYEVENTF_UNICODE)])
            self._send([_key_input(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)])
            time.sleep(0.006)

    def release_all(self):
        for vk in list(self._held_keys):
            try:
                self.key_up(vk)
            except Exception:
                pass
        for b in list(self._held_buttons):
            try:
                self.button_up(b)
            except Exception:
                pass
