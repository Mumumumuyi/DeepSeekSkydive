# -*- coding: utf-8 -*-
"""整机端到端：真实 App + 真实模型。目标按钮放在胶囊正下方，验证
  1) 自家窗口不进模型画面（否则模型看不到按钮）；2) 点击能穿过胶囊；
  3) 执行中只有状态药丸、结束后出现回答；4) 执行中补充的指令改变了结果。
用法：python tests/e2e_app_test.py
"""
import ctypes
import os
import sys
import time
import tkinter as tk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

import config as cfgmod  # noqa: E402

_load = cfgmod.load_config
cfgmod.load_config = lambda *a, **k: dict(_load(*a, **k), tray_icon=False, voice_loop=False, save_sessions=False,
                                          auto_orb=False)
import ui  # noqa: E402


def main():
    app = ui.App()
    root = app.root
    hits = []
    win = tk.Toplevel(root, bg="#ffffff")
    win.title("Skydive App E2E")
    w, h = int(344 * app.S) + 200, 420
    win.geometry("%dx%d+%d+0" % (w, h, app.hud.cx - w // 2))
    win.overrideredirect(True)
    win.attributes("-topmost", True)
    for i, name in enumerate(("ALPHA", "BRAVO", "CHARLIE")):
        tk.Button(win, text=name, font=("Segoe UI", 16, "bold"), bg="#2d5bff", fg="white",
                  command=lambda n=name: hits.append(n)).place(x=140 + i * (w - 280) // 3, y=app.hud.top + 6,
                                                             width=(w - 340) // 3, height=70)
    root.update()
    app._show_composer(focus=False)
    root.update()

    def run(text, steer=None):
        app._submit_text(text)
        t0, compact, steered = time.time(), None, False
        while time.time() - t0 < 40:
            root.update()
            time.sleep(0.01)
            if compact is None and time.time() - t0 > 1.0 and app._working:
                compact = app.hud.reply is None and app.hud.status is not None
            if steer and not steered and time.time() - t0 > 0.6:
                steered = True
                app.entry.delete(0, "end")
                app.entry.insert(0, steer)
                app._on_submit()
            if time.time() - t0 > 0.5 and not app._working:
                break
        for _ in range(60):
            root.update()
            time.sleep(0.01)
        print("  %.1fs hits=%s compact=%s expanded_after=%s" % (time.time() - t0, hits, compact, app._expanded))
        for b in app._view.blocks:
            print("   ", b["type"], b.get("text") or [(i["cmd"], i["res"]) for i in b.get("items", [])])
        app._view.clear()
        return compact, app._expanded

    c1, e1 = run("点击屏幕顶部的 BRAVO 按钮，点一次就结束")
    ok1 = hits == ["BRAVO"] and c1 and e1
    del hits[:]
    run("点击屏幕顶部的 ALPHA 按钮，点一次就结束", steer="不要点 ALPHA，改成点 CHARLIE")
    ok2 = hits == ["CHARLIE"]
    app._on_close()
    print("E2E APP", "PASS" if ok1 and ok2 else "FAIL", "occluded-click=%s steer=%s" % (ok1, ok2))
    return 0 if ok1 and ok2 else 1


if __name__ == "__main__":
    sys.exit(main())
