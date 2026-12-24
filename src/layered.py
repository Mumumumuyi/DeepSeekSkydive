# -*- coding: utf-8 -*-
"""Windows per-pixel alpha 分层窗口（UpdateLayeredWindow，ctypes，无第三方依赖）。

用途：显示 Blossom 半透明玻璃 orb —— 逐像素 alpha 让桌面从玻璃体里透出来，
边缘由 alpha 覆盖率原生抗锯齿，
不再受 Tk -transparentcolor 只能 1-bit 硬切（锯齿 / 脏边）的限制。

接口：
    win = LayeredWindow(x, y, w, h, on_click=None, on_move=None, on_leave=None)
    win.update(img)        # PIL Image RGB/RGBA 或 (H,W,4) uint8/float 直通 alpha
    win.move(x, y); win.show(); win.hide(); win.destroy()
鼠标回调在创建线程的消息循环里被调用（Tk mainloop 会 pump 本线程窗口消息）：
    on_click(x, y, button)  button: 0=左键 2=右键
    on_move(x, y); on_leave()
"""
import ctypes
from ctypes import wintypes

import numpy as np
from PIL import Image

_user32 = ctypes.windll.user32
_gdi32 = ctypes.windll.gdi32
_kernel32 = ctypes.windll.kernel32

WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TRANSPARENT = 0x00000020
WS_POPUP = 0x80000000
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
ULW_ALPHA = 0x2
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01

WM_DESTROY = 0x0002
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_MOUSELEAVE = 0x02A3
TME_LEAVE = 0x00000002

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
HWND_TOPMOST = -1

_CLASS_NAME = "DeepSeekSkydiveGlassLayer"
_class_registered = False
_instances = {}


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON)]


class TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("hwndTrack", wintypes.HWND), ("dwHoverTime", wintypes.DWORD)]


class BIH(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biX", ctypes.c_long), ("biY", ctypes.c_long),
                ("biU", wintypes.DWORD), ("biI", wintypes.DWORD)]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_long, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

# ---- 显式签名（x64 handle 不能被默认 c_int 截断）----
_user32.CreateWindowExW.argtypes = (
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_user32.DefWindowProcW.restype = ctypes.c_long
_user32.RegisterClassExW.argtypes = (ctypes.POINTER(WNDCLASSEXW),)
_user32.RegisterClassExW.restype = wintypes.ATOM
_user32.UpdateLayeredWindow.argtypes = (
    wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE),
    wintypes.HDC, ctypes.POINTER(wintypes.POINT), wintypes.DWORD, ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD)
_user32.UpdateLayeredWindow.restype = wintypes.BOOL
_user32.GetDC.argtypes = (wintypes.HWND,)
_user32.GetDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
_user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
_user32.DestroyWindow.argtypes = (wintypes.HWND,)
_user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_int, wintypes.UINT)
_user32.LoadCursorW.argtypes = (wintypes.HINSTANCE, wintypes.LPVOID)
_user32.LoadCursorW.restype = wintypes.HANDLE
_user32.TrackMouseEvent.argtypes = (ctypes.POINTER(TRACKMOUSEEVENT),)
_user32.TrackMouseEvent.restype = wintypes.BOOL
_gdi32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.DeleteDC.argtypes = (wintypes.HDC,)
_gdi32.CreateDIBSection.argtypes = (wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
                                    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD)
_gdi32.CreateDIBSection.restype = wintypes.HBITMAP
_gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
_kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE


def _wnd_proc(hwnd, msg, wp, lp):
    inst = _instances.get(hwnd)
    try:
        if inst is not None and inst._proc(hwnd, msg, wp, lp):
            return 0
    except Exception:
        pass
    return _user32.DefWindowProcW(hwnd, msg, wp, lp)


_WPC = WNDPROC(_wnd_proc)


def _ensure_class():
    global _class_registered
    if _class_registered:
        return
    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.lpfnWndProc = ctypes.cast(_WPC, ctypes.c_void_p).value
    wc.hInstance = _kernel32.GetModuleHandleW(None)
    wc.lpszClassName = _CLASS_NAME
    wc.hCursor = _user32.LoadCursorW(None, 32512)      # 箭头光标
    wc.style = 0x0008                                   # CS_DBLCLKS 不需要；保留默认
    wc.style = 0
    _user32.RegisterClassExW(ctypes.byref(wc))
    _class_registered = True


class LayeredWindow:
    def __init__(self, x, y, w, h, on_click=None, on_move=None, on_leave=None,
                 click_through=False, topmost=True, title="DeepSeek Skydive Orb"):
        _ensure_class()
        self.on_click = on_click
        self.on_move = on_move
        self.on_leave = on_leave
        self._tracking = False
        self._w, self._h = int(w), int(h)
        self._x, self._y = int(x), int(y)
        ex = WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        if topmost:
            ex |= WS_EX_TOPMOST
        if click_through:
            ex |= WS_EX_TRANSPARENT
        self.hwnd = _user32.CreateWindowExW(
            ex, _CLASS_NAME, title, WS_POPUP, self._x, self._y, self._w, self._h,
            None, None, _kernel32.GetModuleHandleW(None), None)
        if not self.hwnd:
            raise OSError("CreateWindowExW failed for layered window")
        _instances[self.hwnd] = self

    # ---- 消息处理 ----
    def _proc(self, hwnd, msg, wp, lp):
        if msg == WM_MOUSEMOVE:
            if not self._tracking:
                tme = TRACKMOUSEEVENT()
                tme.cbSize = ctypes.sizeof(TRACKMOUSEEVENT)
                tme.dwFlags = TME_LEAVE
                tme.hwndTrack = hwnd
                _user32.TrackMouseEvent(ctypes.byref(tme))
                self._tracking = True
            if self.on_move:
                x = ctypes.c_short(lp & 0xFFFF).value
                y = ctypes.c_short((lp >> 16) & 0xFFFF).value
                self.on_move(x, y)
            return True
        if msg == WM_MOUSELEAVE:
            self._tracking = False
            if self.on_leave:
                self.on_leave()
            return True
        if msg == WM_LBUTTONDOWN:
            if self.on_click:
                x = ctypes.c_short(lp & 0xFFFF).value
                y = ctypes.c_short((lp >> 16) & 0xFFFF).value
                self.on_click(x, y, 0)
            return True
        if msg == WM_RBUTTONDOWN:
            if self.on_click:
                x = ctypes.c_short(lp & 0xFFFF).value
                y = ctypes.c_short((lp >> 16) & 0xFFFF).value
                self.on_click(x, y, 2)
            return True
        if msg == WM_DESTROY:
            _instances.pop(hwnd, None)
            return True
        return False

    # ---- 绘制 ----
    def update(self, image, x=None, y=None):
        """把图像推送到分层窗口（PIL RGB/RGBA 或 ndarray HxWx4，直通 alpha）。"""
        arr = _to_rgba_f32(image)
        h, w = arr.shape[0], arr.shape[1]
        self._w, self._h = w, h
        a = arr[..., 3:4] * 255.0
        bgra = np.empty((h, w, 4), dtype=np.uint8)
        bgra[..., :3] = arr[..., 2::-1] * a + 0.5
        bgra[..., 3:] = a + 0.5
        return self._push(bgra, x, y)

    def _push(self, bgra, x=None, y=None):
        h, w = bgra.shape[0], bgra.shape[1]
        hdc_screen = _user32.GetDC(None)
        hdc_mem = _gdi32.CreateCompatibleDC(hdc_screen)
        bih = BIH()
        bih.biSize = ctypes.sizeof(BIH)
        bih.biWidth = w
        bih.biHeight = -h
        bih.biPlanes = 1
        bih.biBitCount = 32
        bih.biCompression = 0
        ppv = ctypes.c_void_p()
        hbmp = _gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bih), 0, ctypes.byref(ppv), None, 0)
        if not hbmp:
            _gdi32.DeleteDC(hdc_mem)
            _user32.ReleaseDC(None, hdc_screen)
            return False
        try:
            _gdi32.SelectObject(hdc_mem, hbmp)
            data = bgra.tobytes()
            ctypes.memmove(ppv, data, len(data))
            size = wintypes.SIZE(w, h)
            pt_src = wintypes.POINT(0, 0)
            blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            if x is not None and y is not None:
                pts_dst = wintypes.POINT(int(x), int(y))
                self._x, self._y = int(x), int(y)
                r = _user32.UpdateLayeredWindow(self.hwnd, hdc_screen, ctypes.byref(pts_dst), ctypes.byref(size),
                                                hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA)
            else:
                r = _user32.UpdateLayeredWindow(self.hwnd, hdc_screen, None, ctypes.byref(size),
                                                hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA)
            return bool(r)
        finally:
            _gdi32.DeleteObject(hbmp)
            _gdi32.DeleteDC(hdc_mem)
            _user32.ReleaseDC(None, hdc_screen)

    # ---- 显示控制 ----
    def move(self, x, y):
        self._x, self._y = int(x), int(y)
        _user32.SetWindowPos(self.hwnd, None, int(x), int(y), 0, 0,
                             SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)

    def show(self):
        _user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
        _user32.SetWindowPos(self.hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0,
                             SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def hide(self):
        _user32.ShowWindow(self.hwnd, SW_HIDE)

    def destroy(self):
        try:
            _instances.pop(self.hwnd, None)
            _user32.DestroyWindow(self.hwnd)
        except Exception:
            pass


def _to_rgba_f32(image):
    if isinstance(image, np.ndarray):
        arr = image
        if arr.dtype == np.uint8:
            arr = arr.astype(np.float32) / 255.0
        arr = arr.astype(np.float32, copy=False)
        if arr.ndim == 2:
            arr = np.stack([arr, arr, arr, np.ones_like(arr)], axis=-1)
        elif arr.shape[2] == 3:
            arr = np.concatenate([arr, np.ones(arr.shape[:2] + (1,), np.float32)], axis=-1)
        return np.clip(arr, 0.0, 1.0)
    if image.mode != "RGBA":
        image = image.convert("RGBA")
    arr = np.asarray(image, dtype=np.float32) / 255.0
    return arr
