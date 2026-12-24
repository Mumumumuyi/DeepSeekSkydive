# -*- coding: utf-8 -*-
r"""UI 截图验证：真实启动 App，逐个走一遍形态并存图，同时统计动画帧间隔。

用法：python -B -X utf8 tools\shot_ui.py
HUD 平时被排除在截图之外（SetWindowDisplayAffinity），这里临时放开，拍到的就是屏幕上的真实像素。
"""
import ctypes
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # 必须最先，否则坐标错位

import config as cfgmod  # noqa: E402

_load = cfgmod.load_config
cfgmod.load_config = lambda *a, **k: dict(_load(*a, **k), tray_icon=False, voice_loop=False, auto_orb=False)
import ui  # noqa: E402
import user_guard  # noqa: E402
from PIL import ImageGrab  # noqa: E402

OUT = os.path.join(ROOT, "shots")


def main():
    os.makedirs(OUT, exist_ok=True)
    app = ui.App()
    root, hud = app.root, app.hud
    print("GPU=%s 错误=%r" % (hud.gpu, hud.gpu_error))
    def pump(sec):
        t0 = time.time()
        while time.time() - t0 < sec:
            root.update()
            time.sleep(0.002)

    def shot(name):
        x, y, w, h = hud.window_rect
        user_guard.exclude_from_capture(hud.hwnd, False)
        ctypes.windll.dwmapi.DwmFlush()
        im = ImageGrab.grab(bbox=(x - 60, max(0, y), x + w + 60, y + h + 30))
        user_guard.exclude_from_capture(hud.hwnd, True)
        p = os.path.join(OUT, "hud_%s.png" % name)
        im.save(p)
        print("%-10s -> %s" % (name, p))

    def fps(label, t0):
        d = sorted(b - a for a, b in zip(list(hud.stamps), list(hud.stamps)[1:]) if a >= t0)
        if d:
            print("%-10s %3d 帧  平均 %.0f fps  中位 %.1f ms  p99 %.1f ms" % (
                label, len(d) + 1, len(d) / sum(d), d[len(d) // 2] * 1000, d[int(len(d) * .99)] * 1000))

    pump(0.8)
    shot("orb")
    t = time.perf_counter()
    app._show_composer()
    pump(0.6)
    fps("展开输入", t)
    shot("composer")
    app.entry.insert(0, "打开记事本写一句你好")
    pump(0.3)
    shot("typing")
    app.entry.delete(0, "end")
    t = time.perf_counter()
    app._set_working(True)
    app.status_var.set("正在看屏幕")
    pump(0.16)
    shot("birth")
    pump(0.9)
    fps("药丸诞生", t)
    shot("working")
    app._set_working(False)
    app._show_reply("记事本已打开，并写入了「你好」。文件还没有保存，需要的话告诉我存到哪里。")
    pump(0.9)
    shot("reply")
    box, ev = {}, threading.Event()
    app._show_confirm("将把这封邮件发送给 3 位收件人，是否继续？", box, ev)
    pump(0.7)
    shot("confirm")
    app._answer_confirm(False)
    t = time.perf_counter()
    app._show_voice()
    app._voice_active = True
    app.status_var.set("正在听")
    pump(0.9)
    fps("切到语音", t)
    shot("listening")
    app._mic_level = 0.6
    pump(0.5)
    shot("speaking")
    app._voice_active = False
    win = app._open_settings()
    pump(0.6)
    x, y, w, h = win.win.winfo_rootx(), win.win.winfo_rooty(), win.win.winfo_width(), win.win.winfo_height()
    ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(os.path.join(OUT, "settings.png"))
    app._on_close()
    print("DONE excluded=%s" % hud.excluded)


if __name__ == "__main__":
    main()
