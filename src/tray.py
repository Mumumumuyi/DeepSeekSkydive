# -*- coding: utf-8 -*-
"""Windows 系统托盘图标（Shell_NotifyIconW，纯 ctypes，无第三方库）。

TrayIcon 是一个独立线程：注册窗口类 → 创建 message-only 窗口 → 添加托盘图标 → 消息循环。
  - 左键单击/双击图标  → on_show()
  - 右键图标           → 弹出菜单：显示窗口 / 停止当前任务 / 退出 → on_show / on_stop / on_exit
  - stop()             → NIM_DELETE + DestroyWindow + 退出消息循环
self.added 表示 Shell_NotifyIconW(NIM_ADD) 是否成功；self.events 记录最近回调（调试/验证用）。
"""
import ctypes
import os
import threading
from ctypes import wintypes

user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32
kernel32 = ctypes.windll.kernel32

WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_NULL = 0x0000
NIM_ADD = 0x00000000
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x01
NIF_ICON = 0x02
NIF_TIP = 0x04
MF_STRING = 0x0000
MF_SEPARATOR = 0x0800
TPM_RETURNCMD = 0x0100
TPM_RIGHTBUTTON = 0x0002
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
IMAGE_ICON = 1
IDI_APPLICATION = 32512
HWND_MESSAGE = ctypes.c_void_p(-3)

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", ctypes.c_void_p),
        ("hIcon", ctypes.c_void_p),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", ctypes.c_void_p),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", ctypes.c_void_p),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", ctypes.c_void_p),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", ctypes.c_void_p),
    ]


kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
kernel32.GetModuleHandleW.restype = ctypes.c_void_p
kernel32.GetCurrentProcessId.restype = wintypes.DWORD

user32.RegisterClassExW.argtypes = (ctypes.POINTER(WNDCLASSEXW),)
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
user32.CreateWindowExW.restype = ctypes.c_void_p
user32.DefWindowProcW.argtypes = (ctypes.c_void_p, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.DefWindowProcW.restype = ctypes.c_void_p
user32.LoadImageW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT)
user32.LoadImageW.restype = ctypes.c_void_p
user32.LoadIconW.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
user32.LoadIconW.restype = ctypes.c_void_p
user32.CreatePopupMenu.restype = ctypes.c_void_p
user32.AppendMenuW.argtypes = (ctypes.c_void_p, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR)
user32.AppendMenuW.restype = wintypes.BOOL
user32.TrackPopupMenu.argtypes = (ctypes.c_void_p, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
user32.TrackPopupMenu.restype = ctypes.c_int
user32.DestroyMenu.argtypes = (ctypes.c_void_p,)
user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
user32.SetForegroundWindow.argtypes = (ctypes.c_void_p,)
user32.PostMessageW.argtypes = (ctypes.c_void_p, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.DestroyWindow.argtypes = (ctypes.c_void_p,)
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), ctypes.c_void_p, wintypes.UINT, wintypes.UINT)
user32.TranslateMessage.argtypes = (ctypes.POINTER(wintypes.MSG),)
user32.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
user32.PostQuitMessage.argtypes = (ctypes.c_int,)
shell32.Shell_NotifyIconW.argtypes = (wintypes.DWORD, ctypes.c_void_p)
shell32.Shell_NotifyIconW.restype = wintypes.BOOL


class TrayIcon(threading.Thread):
    def __init__(self, on_show, on_stop, on_exit, on_settings=None, icon_path="", tooltip="DeepSeek Skydive"):
        super().__init__(daemon=True)
        self.on_show = on_show
        self.on_stop = on_stop
        self.on_exit = on_exit
        self.on_settings = on_settings
        self.icon_path = icon_path or ""
        self.tooltip = (tooltip or "DeepSeek Skydive")[:127]
        self.hwnd = None
        self.added = False
        self.events = []
        self._nid = None
        self._ready = threading.Event()
        self._wndproc = WNDPROC(self._proc)
        self._class_name = "DeepSeekSkydiveTray%d" % int(kernel32.GetCurrentProcessId())

    def start(self):
        super().start()
        self._ready.wait(3.0)
        return self

    def stop(self):
        try:
            if self.hwnd:
                user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
        except Exception:
            pass

    def _on(self, cb, name):
        self.events.append(name)
        if len(self.events) > 20:
            del self.events[:-20]
        try:
            if cb is not None:
                cb()
        except Exception:
            pass

    def _popup_menu(self, hwnd):
        hmenu = user32.CreatePopupMenu()
        if not hmenu:
            return
        try:
            user32.AppendMenuW(hmenu, MF_STRING, 1, "打开输入框")
            user32.AppendMenuW(hmenu, MF_STRING, 4, "设置")
            user32.AppendMenuW(hmenu, MF_STRING, 2, "停止当前任务")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, MF_STRING, 3, "退出")
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            try:
                user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
            cmd = user32.TrackPopupMenu(hmenu, TPM_RETURNCMD | TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None)
            user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(hmenu)
        if cmd == 1:
            self._on(self.on_show, "menu:show")
        elif cmd == 2:
            self._on(self.on_stop, "menu:stop")
        elif cmd == 3:
            self._on(self.on_exit, "menu:exit")
        elif cmd == 4:
            self._on(self.on_settings, "menu:settings")

    def _proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                ev = int(lparam) & 0xFFFF
                if ev in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self._on(self.on_show, "click:%x" % ev)
                elif ev == WM_RBUTTONUP:
                    self._popup_menu(hwnd)
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                if self.added and self._nid is not None:
                    try:
                        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
                    except Exception:
                        pass
                    self.added = False
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        try:
            r = user32.DefWindowProcW(hwnd, msg, wparam, lparam)
            return int(r or 0)
        except Exception:
            return 0

    def run(self):
        try:
            hinst = kernel32.GetModuleHandleW(None)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc
            wc.hInstance = hinst
            wc.lpszClassName = self._class_name
            user32.RegisterClassExW(ctypes.byref(wc))
            hwnd = user32.CreateWindowExW(0, self._class_name, "DeepSeek Skydive Tray", 0, 0, 0, 0, 0,
                                          HWND_MESSAGE, None, hinst, None)
            if not hwnd:
                self._ready.set()
                return
            self.hwnd = int(hwnd)
            hicon = None
            if self.icon_path and os.path.exists(self.icon_path):
                hicon = user32.LoadImageW(None, self.icon_path, IMAGE_ICON, 0, 0,
                                          LR_LOADFROMFILE | LR_DEFAULTSIZE)
            if not hicon:
                hicon = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self.hwnd
            nid.uID = 1
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAY
            nid.hIcon = hicon
            nid.szTip = self.tooltip
            self._nid = nid
            self.added = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._nid)))
        except Exception:
            self._ready.set()
            return
        self._ready.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            pass
