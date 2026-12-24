# -*- coding: utf-8 -*-
"""全屏透明标注层（Tkinter，click-through，置顶）。画模型给出的 label/box/circle/line。

坐标用桌面物理像素（Executor 已换算）。set_rect(left, top, w, h) 可把标注层移动到
当前使用的显示器（多显示器时由 agent 的 viewport 事件触发）。
"""
import ctypes
import tkinter as tk
from ctypes import wintypes

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

user32 = ctypes.windll.user32
user32.GetParent.argtypes = (wintypes.HWND,)
user32.GetParent.restype = wintypes.HWND
user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
user32.GetWindowLongW.restype = wintypes.LONG
user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
user32.SetWindowLongW.restype = wintypes.LONG
user32.SetLayeredWindowAttributes.argtypes = (wintypes.HWND, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD)
user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT)
user32.SetWindowPos.restype = wintypes.BOOL


class AnnotationOverlay:
    def __init__(self, root, screen_w=0, screen_h=0, seconds=4.0):
        self.root = root
        self.w = int(screen_w)
        self.h = int(screen_h)
        self.rect = [0, 0, self.w, self.h]
        self.seconds = float(seconds)
        self._after_id = None
        self._styled = False
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.geometry("%dx%d+0+0" % (self.w, self.h))
        try:
            self.win.attributes("-topmost", True)
            self.win.attributes("-transparentcolor", "#010101")
        except Exception:
            pass
        self.win.configure(bg="#010101")
        self.canvas = tk.Canvas(self.win, width=self.w, height=self.h, bg="#010101",
                                highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.win.withdraw()

    def set_rect(self, left, top, width, height):
        """把标注层摆到某个显示器的矩形（desktop 物理像素，可为负坐标）。"""
        try:
            self.rect = [int(left), int(top), int(width), int(height)]
            self.w = self.rect[2]
            self.h = self.rect[3]
            self.canvas.configure(width=self.w, height=self.h)
        except Exception:
            pass

    def _click_through(self):
        """点击穿透 + 不抢焦点 + 按 rect 摆位（SetWindowPos 直接吃负坐标）。"""
        try:
            self.win.update_idletasks()
            hwnd_child = self.win.winfo_id()
            try:
                hwnd_top = user32.GetParent(hwnd_child) or hwnd_child
            except Exception:
                hwnd_top = hwnd_child
            if not self._styled:
                for hwnd in (hwnd_child, hwnd_top):
                    ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                    user32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                                          ex | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
                    # SetWindowLong 会清掉 Tk 的 -transparentcolor 分层属性，必须重新设置
                    user32.SetLayeredWindowAttributes(hwnd, 0x00010101, 255, 1)  # LWA_COLORKEY
                self._styled = True
            left, top, w, h = self.rect
            user32.SetWindowPos(hwnd_top, None, left, top, w, h,
                                SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW)
        except Exception:
            pass

    def show(self, items):
        if not items:
            return
        try:
            self.win.deiconify()
            self.win.lift()
            self._click_through()
            self.canvas.delete("all")
            for it in items:
                self._draw(it)
            if self._after_id is not None:
                try:
                    self.root.after_cancel(self._after_id)
                except Exception:
                    pass
            self._after_id = self.root.after(int(max(0.5, self.seconds) * 1000), self.clear)
        except Exception:
            pass

    def clear(self):
        self._after_id = None
        try:
            self.canvas.delete("all")
            self.win.withdraw()
        except Exception:
            pass

    def _draw(self, it):
        # Skydive ink 风格：白色描边打底 + 蓝色主线（任意背景都可见）
        kind = it.get("kind")
        if kind == "box":
            x1, y1, x2, y2 = it["x1"], it["y1"], it["x2"], it["y2"]
            a, b, c, d = min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)
            self.canvas.create_rectangle(a, b, c, d, outline="#ffffff", width=6)
            self.canvas.create_rectangle(a, b, c, d, outline="#3D7BFF", width=3)
        elif kind == "circle":
            cx, cy, r = it["cx"], it["cy"], it["r"]
            self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline="#ffffff", width=6)
            self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline="#3D7BFF", width=3)
        elif kind == "line":
            k = it
            self.canvas.create_line(k["x1"], k["y1"], k["x2"], k["y2"], fill="#ffffff", width=6)
            self.canvas.create_line(k["x1"], k["y1"], k["x2"], k["y2"], fill="#3D7BFF", width=3)
        elif kind == "label":
            x, y, text = it["x"], it["y"], str(it.get("text", ""))
            fnt = ("Microsoft YaHei UI", 13, "bold")
            for dx, dy in ((1, 1), (-1, -1), (1, -1), (-1, 1), (0, 2), (2, 0), (-2, 0), (0, -2)):
                self.canvas.create_text(x + dx, y + dy, text=text, anchor="nw", fill="#ffffff", font=fnt)
            self.canvas.create_text(x, y, text=text, anchor="nw", fill="#1E4FD6", font=fnt)
        elif kind == "cursor":
            x, y = it["x"], it["y"]
            self.canvas.create_oval(x - 14, y - 14, x + 14, y + 14, outline="#ffffff", width=6)
            self.canvas.create_oval(x - 14, y - 14, x + 14, y + 14, outline="#3D7BFF", width=3)
            self.canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill="#3D7BFF", outline="")
