# -*- coding: utf-8 -*-
"""真人输入监视 + 自家窗口避让。

PhysicalInputMonitor：用 Raw Input（RIDEV_INPUTSINK）异步旁听鼠标/键盘，区分「真人」与 SendInput 注入。
  - 不用 WH_*_LL 钩子：钩子会让全系统输入排队等 Python 响应，造成鼠标卡顿。
  - 只记录时间戳，不读取、不保存按键内容。
  - 注入事件的 hDevice 为 0；但精确触控板的事件也可能为 0，所以 hDevice==0 时再看
    「最近是否有自己的注入」，没有才算真人。
ClickThrough：点击落点被自家胶囊/花球挡住时，点击瞬间让这些窗口穿透。
"""
import ctypes
import threading
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WM_INPUT = 0x00FF
WM_QUIT = 0x0012
RID_INPUT = 0x10000003
RIDEV_INPUTSINK = 0x00000100
RIDEV_REMOVE = 0x00000001
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WDA_NONE = 0x00
WDA_EXCLUDEFROMCAPTURE = 0x11
GA_ROOT = 2

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT),
                ("dwFlags", wintypes.DWORD), ("hwndTarget", wintypes.HWND)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wintypes.DWORD), ("dwSize", wintypes.DWORD),
                ("hDevice", wintypes.HANDLE), ("wParam", wintypes.WPARAM)]


class RAWMOUSE(ctypes.Structure):
    _fields_ = [("usFlags", wintypes.USHORT), ("_pad", wintypes.USHORT),
                ("usButtonFlags", wintypes.USHORT), ("usButtonData", wintypes.USHORT),
                ("ulRawButtons", wintypes.ULONG), ("lLastX", wintypes.LONG),
                ("lLastY", wintypes.LONG), ("ulExtraInformation", wintypes.ULONG)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HANDLE), ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HANDLE), ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR)]


user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.DefWindowProcW.restype = LRESULT
user32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   wintypes.HWND, wintypes.HANDLE, wintypes.HINSTANCE, wintypes.LPVOID)
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = (wintypes.HWND,)
user32.RegisterRawInputDevices.argtypes = (ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT)
user32.RegisterRawInputDevices.restype = wintypes.BOOL
user32.GetRawInputData.argtypes = (wintypes.HANDLE, wintypes.UINT, wintypes.LPVOID,
                                   ctypes.POINTER(wintypes.UINT), wintypes.UINT)
user32.GetRawInputData.restype = wintypes.UINT
user32.WindowFromPoint.argtypes = (wintypes.POINT,)
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetAncestor.restype = wintypes.HWND
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
user32.GetWindowLongW.restype = wintypes.LONG
user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
user32.SetWindowLongW.restype = wintypes.LONG
user32.SetWindowDisplayAffinity.argtypes = (wintypes.HWND, wintypes.DWORD)
user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
user32.RegisterClassW.argtypes = (ctypes.POINTER(WNDCLASSW),)
user32.UnregisterClassW.argtypes = (wintypes.LPCWSTR, wintypes.HINSTANCE)
kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE


def root_hwnd(hwnd):
    return user32.GetAncestor(hwnd, GA_ROOT) or hwnd


def exclude_from_capture(hwnd, on=True):
    """让窗口不出现在任何截图里（Win10 2004+）；不支持的系统返回 False。"""
    return bool(user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE if on else WDA_NONE))


class PhysicalInputMonitor:
    """last_move / last_action：真人最近一次移动鼠标 / 按键·点击·滚轮的 time.time()。"""

    MOVE_PX = 15            # 0.4s 内累计移动超过这么多才算有意移动（过滤桌面震动）
    MOVE_WINDOW_S = 0.4
    INJECT_GRACE_S = 0.25

    def __init__(self, last_injected=None, own_hwnds=None):
        self._last_injected = last_injected or (lambda: 0.0)
        self._own = own_hwnds or (lambda: ())
        self.last_move = 0.0
        self.last_action = 0.0
        self.alive = False
        self._acc = 0
        self._acc_t0 = 0.0
        self._tid = 0
        self._thread = None
        self._ready = threading.Event()

    # ---- 判定（纯逻辑，可离线测试） ----
    def feed(self, is_mouse, device, dx=0, dy=0, button=False, now=None):
        now = time.time() if now is None else now
        if not device and now - self._last_injected() < self.INJECT_GRACE_S:
            return
        if self._over_own_ui(is_mouse):
            return
        if not is_mouse or button:
            self.last_action = now
            return
        if now - self._acc_t0 > self.MOVE_WINDOW_S:
            self._acc, self._acc_t0 = 0, now
        self._acc += abs(dx) + abs(dy)
        if self._acc >= self.MOVE_PX:
            self.last_move = now

    def _over_own_ui(self, is_mouse):
        own = self._own()
        if not own:
            return False
        if is_mouse:
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            hwnd = user32.WindowFromPoint(pt)
        else:
            hwnd = user32.GetForegroundWindow()
        return bool(hwnd) and root_hwnd(hwnd) in own

    def last_any(self):
        return max(self.last_move, self.last_action)

    # ---- 线程 ----
    def start(self):
        self._thread = threading.Thread(target=self._run, name="PhysicalInput", daemon=True)
        self._thread.start()
        self._ready.wait(1.0)
        return self.alive

    def stop(self):
        if self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
        if self._thread is not None:
            self._thread.join(timeout=1.0)

    def _on_raw(self, lparam):
        size = wintypes.UINT(0)
        hs = ctypes.sizeof(RAWINPUTHEADER)
        user32.GetRawInputData(lparam, RID_INPUT, None, ctypes.byref(size), hs)
        if size.value < hs:
            return
        buf = ctypes.create_string_buffer(size.value)
        if user32.GetRawInputData(lparam, RID_INPUT, buf, ctypes.byref(size), hs) != size.value:
            return
        hdr = RAWINPUTHEADER.from_buffer(buf)
        if hdr.dwType == 0:
            m = RAWMOUSE.from_buffer(buf, hs)
            # 绝对坐标设备（触屏/远程桌面）的 lLast* 不是位移，按一次有意移动计
            absolute = bool(m.usFlags & 0x01)
            self.feed(True, hdr.hDevice, self.MOVE_PX if absolute else m.lLastX,
                      0 if absolute else m.lLastY, bool(m.usButtonFlags))
        elif hdr.dwType == 1:
            self.feed(False, hdr.hDevice)

    def _run(self):
        self._tid = kernel32.GetCurrentThreadId()

        def proc(hwnd, msg, wp, lp):
            if msg == WM_INPUT:
                try:
                    self._on_raw(lp)
                except Exception:
                    pass
            return user32.DefWindowProcW(hwnd, msg, wp, lp)

        cb = WNDPROC(proc)
        hinst = kernel32.GetModuleHandleW(None)
        name = "SkydivePhysicalInput%d" % id(self)
        wc = WNDCLASSW(lpfnWndProc=cb, hInstance=hinst, lpszClassName=name)
        hwnd = None
        try:
            user32.RegisterClassW(ctypes.byref(wc))
            hwnd = user32.CreateWindowExW(0, name, None, 0, 0, 0, 0, 0,
                                          wintypes.HWND(-3), None, hinst, None)
            devs = (RAWINPUTDEVICE * 2)(RAWINPUTDEVICE(1, 2, RIDEV_INPUTSINK, hwnd),
                                        RAWINPUTDEVICE(1, 6, RIDEV_INPUTSINK, hwnd))
            self.alive = bool(hwnd) and bool(
                user32.RegisterRawInputDevices(devs, 2, ctypes.sizeof(RAWINPUTDEVICE)))
            self._ready.set()
            msg = wintypes.MSG()
            while self.alive and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self.alive = False
            self._ready.set()
            devs = (RAWINPUTDEVICE * 2)(RAWINPUTDEVICE(1, 2, RIDEV_REMOVE, None),
                                        RAWINPUTDEVICE(1, 6, RIDEV_REMOVE, None))
            user32.RegisterRawInputDevices(devs, 2, ctypes.sizeof(RAWINPUTDEVICE))
            if hwnd:
                user32.DestroyWindow(hwnd)
            user32.UnregisterClassW(name, hinst)


class ClickThrough:
    """with ClickThrough(hwnds, x, y): 落点在这些窗口上时临时鼠标穿透，退出时还原。"""

    def __init__(self, hwnds, x, y):
        self._hwnds = tuple(hwnds or ())
        self._pt = wintypes.POINT(int(x), int(y))
        self._saved = []

    def __enter__(self):
        if self._hwnds:
            hit = user32.WindowFromPoint(self._pt)
            if hit and root_hwnd(hit) in self._hwnds:
                for h in self._hwnds:
                    ex = user32.GetWindowLongW(h, GWL_EXSTYLE)
                    if not ex & WS_EX_TRANSPARENT:
                        self._saved.append(h)
                        user32.SetWindowLongW(h, GWL_EXSTYLE, ex | WS_EX_TRANSPARENT)
        return self

    def __exit__(self, *exc):
        for h in self._saved:
            ex = user32.GetWindowLongW(h, GWL_EXSTYLE)
            user32.SetWindowLongW(h, GWL_EXSTYLE, ex & ~WS_EX_TRANSPARENT)
        return False


def cursor_pos():
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def left_button_down():
    return bool(user32.GetAsyncKeyState(0x01) & 0x8000)


def foreground():
    h = user32.GetForegroundWindow()
    return root_hwnd(h) if h else 0


def activate(hwnd):
    """把键盘焦点交给某个窗口（调用方所在进程当前持有前台时才会成功）。"""
    if not hwnd or not user32.IsWindow(wintypes.HWND(hwnd)):
        return False
    return bool(user32.SetForegroundWindow(wintypes.HWND(hwnd)))


def window_rect(hwnd):
    r = wintypes.RECT()
    if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)):
        return None
    return r.left, r.top, r.right, r.bottom


def window_title(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(wintypes.HWND(hwnd), buf, 256)
    return buf.value.strip().replace("\n", " ")[:120]


def window_pid(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return pid.value


def window_at(x, y, skip=()):
    """屏幕某点下面的顶层窗口句柄；是自家窗口（skip）或取不到时返回 0。"""
    h = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    h = root_hwnd(h) if h else 0
    return h if h and h not in skip else 0


def is_visible(hwnd):
    return bool(user32.IsWindowVisible(wintypes.HWND(hwnd))) and not user32.IsIconic(wintypes.HWND(hwnd))


def visible_mask(hwnd, desktop, shape):
    """hwnd 所属程序此刻在屏幕上真正露出来的部分。desktop=(x, y, w, h)，shape=(行, 列) → 布尔网格。
    被别的窗口盖住的格子为 False，所以那些窗口怎么动都不影响判断。"""
    rows, cols = shape
    ox, oy, w, h = desktop
    pid, step = window_pid(hwnd), 4
    cache, mask = {}, [[False] * cols for _ in range(rows)]
    for r in range(0, rows, step):
        for c in range(0, cols, step):
            hit = user32.WindowFromPoint(wintypes.POINT(int(ox + (c + step / 2) * w / cols),
                                                        int(oy + (r + step / 2) * h / rows)))
            if hit not in cache:
                cache[hit] = bool(hit) and window_pid(hit) == pid
            if cache[hit]:
                for rr in range(r, min(rows, r + step)):
                    for cc in range(c, min(cols, c + step)):
                        mask[rr][cc] = True
    return mask
