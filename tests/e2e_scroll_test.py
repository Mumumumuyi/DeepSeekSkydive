# -*- coding: utf-8 -*-
"""端到端测试（scroll）：Tk 窗口里一个长列表；Agent 需把指针移到列表上向下滚动，滚到列表底部。

用法：python tests/e2e_scroll_test.py
成功标准：listbox 的 yview 下滚过半（yview()[0] >= 0.5）。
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
    root.title("DeepSeek Skydive E2E Scroll Test")
    root.geometry("760x480+800+480")
    root.attributes("-topmost", True)
    root.configure(bg="#ffffff")

    tk.Label(root, text="请把下面的列表滚动到底部", font=("Segoe UI", 18, "bold"),
             bg="#ffffff", fg="#111111").pack(pady=(14, 8))

    lb = tk.Listbox(root, font=("Segoe UI", 14), bg="#ffffff", fg="#111111",
                    selectbackground="#2d5bff", height=12, width=48, relief="solid", bd=2)
    lb.pack(padx=24, pady=6, fill="both", expand=True)
    for i in range(1, 81):
        lb.insert("end", "Item %02d%s" % (i, "   <-- BOTTOM" if i == 80 else ""))

    state = {"wheel_events": 0, "wheel_delta": 0}

    def on_wheel(e):
        state["wheel_events"] += 1
        state["wheel_delta"] += int(e.delta)

    lb.bind("<MouseWheel>", on_wheel, add="+")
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
        "屏幕上有一个测试窗口 'DeepSeek Skydive E2E Scroll Test'，里面是一个长列表（Item 01 开头，Item 80 是 BOTTOM）。"
        "请把鼠标指针移到列表中间，然后向下滚动（命令 scroll N 正数=向下），直到列表滚动到最底部 Item 80，最后用 done 回复。"
    )

    def worker():
        agent = RealtimeRun(cfg.copy(), log, status, lambda items: None, stop_event)
        result["res"] = agent.run(instruction)

    th = threading.Thread(target=worker, daemon=True)
    deadline = time.time() + 100
    root.after(300, lambda: th.start())

    def poll():
        done_view = lb.yview()[0] >= 0.95
        if done_view and result.get("res") is not None:
            root.after(200, root.quit)
            return
        if result.get("res") is not None or time.time() > deadline:
            root.after(200, root.quit)
            return
        root.after(150, poll)

    root.after(400, poll)
    root.mainloop()
    yv = lb.yview()
    try:
        root.destroy()
    except Exception:
        pass

    elapsed = time.time() - t_start
    print("\n===== RESULT =====")
    print("elapsed: %.2fs" % elapsed)
    print("yview:", yv, "wheel_events:", state["wheel_events"], "wheel_delta:", state["wheel_delta"])
    print("agent result:", result.get("res"))
    if yv[0] >= 0.5:
        print("E2E SCROLL PASS: list scrolled down by the agent.")
        return 0
    print("E2E SCROLL FAIL.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
