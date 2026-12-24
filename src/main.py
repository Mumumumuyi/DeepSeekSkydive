# -*- coding: utf-8 -*-
"""DeepSeek Skydive — Windows 桌面入口。

用法：
    python src/main.py            （或双击 run.cmd）
"""
import ctypes
import os
import sys

SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)


def make_dpi_aware():
    """必须最先调用：否则截图坐标 / tk / SendInput 在 125% 缩放下会错位。"""
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def main():
    if os.name != "nt":
        print("DeepSeek Skydive is a Windows application (requires Win32 SendInput).")
        return 1
    make_dpi_aware()
    from ui import App
    App().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
