# -*- coding: utf-8 -*-
"""端到端测试：起一个 Tk 测试窗口（大按钮 CLICK ME），让 DeepSeek Skydive 自己看屏幕并点击它。

用法：python tests/e2e_click_test.py
成功标准：按钮被点击（计数 >= 1），日志显示 done。
"""
import os
import sys
import threading
import time
import tkinter as tk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import ctypes  # noqa: E402

try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

import config as cfgmod  # noqa: E402
from realtime import RealtimeRun  # noqa: E402

logs = []


def main():
    t_start = time.time()
    cfg = cfgmod.load_config()
    root = tk.Tk()
    root.title("DeepSeek Skydive E2E Test")
    root.geometry("640x360+900+560")
    root.attributes("-topmost", True)
    root.configure(bg="#ffffff")

    state = {"count": 0}

    tk.Label(root, text="DeepSeek Skydive E2E Test", font=("Segoe UI", 20, "bold"),
             bg="#ffffff", fg="#111111").pack(pady=(24, 10))
    btn = tk.Button(root, text="CLICK ME", font=("Segoe UI", 30, "bold"),
                    bg="#2d5bff", fg="white", activebackground="#4a72ff", padx=40, pady=20)
    btn.pack(pady=20)
    lbl = tk.Label(root, text="clicked: 0", font=("Segoe UI", 16), bg="#ffffff", fg="#333333")
    lbl.pack()

    def on_click():
        state["count"] += 1
        lbl.config(text="clicked: %d" % state["count"])
        stop_event.set()

    btn.config(command=on_click)
    root.update()
    time.sleep(0.2)
    root.lift()
    root.focus_force()
    root.update()

    stop_event = threading.Event()
    result = {}

    def log(kind, text):
        logs.append((kind, text))
        print("  [%s] %s" % (kind, text[:200]), flush=True)

    def status(t):
        print("  status:", t, flush=True)

    instruction = (
        "屏幕上有一个测试窗口 'DeepSeek Skydive E2E Test'，里面有一个蓝色大按钮 'CLICK ME'。"
        "请只点击这个按钮一次，然后用 done 回复。"
    )

    def worker():
        agent = RealtimeRun(cfg.copy(), log, status, lambda items: None, stop_event)
        result["res"] = agent.run(instruction)

    th = threading.Thread(target=worker, daemon=True)
    deadline = time.time() + 150
    root.after(300, lambda: th.start())

    def poll():
        if state["count"] > 0:
            stop_event.set()
        if result.get("res") is not None or time.time() > deadline:
            root.after(200, root.quit)
            return
        root.after(150, poll)

    root.after(400, poll)
    root.mainloop()
    try:
        root.destroy()
    except Exception:
        pass

    print("\n===== RESULT =====")
    print("elapsed: %.2fs" % (time.time() - t_start))
    print("clicks:", state["count"])
    print("agent result:", result.get("res"))
    if state["count"] >= 1:
        print("E2E PASS: the agent looked at the screen and clicked the button.")
        return 0
    print("E2E FAIL: button was not clicked.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
