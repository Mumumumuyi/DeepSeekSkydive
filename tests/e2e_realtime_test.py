# -*- coding: utf-8 -*-
"""端到端测试（实时流版）：Tk 窗口 = 输入框 + SUBMIT 按钮；RealtimeRun（连续 VideoStream +
双帧时间上下文 + 流式命令执行）需要点击输入框、输入 hello123、点 SUBMIT 并提交。

用法：python tests/e2e_realtime_test.py
成功标准：submitted == "hello123"，并打印实时流延迟指标（[rt] ...）。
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
    cfg["realtime_max_cycles"] = 8
    cfg["action_settle_ms"] = min(int(cfg.get("action_settle_ms", 200)), 150)
    root = tk.Tk()
    root.title("DeepSeek Skydive E2E Realtime Test")
    root.geometry("760x460+800+480")
    root.attributes("-topmost", True)
    root.configure(bg="#ffffff")

    state = {"submitted": None}

    tk.Label(root, text="DeepSeek Skydive E2E Realtime Test", font=("Segoe UI", 20, "bold"),
             bg="#ffffff", fg="#111111").pack(pady=(20, 14))

    row = tk.Frame(root, bg="#ffffff")
    row.pack(pady=8)

    entry = tk.Entry(row, font=("Segoe UI", 24), width=22, bg="#ffffff", fg="#111111",
                     relief="solid", bd=2, highlightthickness=2, highlightbackground="#9db4ff",
                     highlightcolor="#2d5bff", insertbackground="#111111")
    entry.pack(side="left", padx=(0, 14), ipady=6)
    entry.focus_set()

    btn = tk.Button(row, text="SUBMIT", font=("Segoe UI", 24, "bold"),
                    bg="#2d5bff", fg="white", activebackground="#4a72ff", padx=28, pady=8)
    btn.pack(side="left")

    lbl = tk.Label(root, text="submitted: (nothing)", font=("Segoe UI", 16),
                   bg="#ffffff", fg="#333333")
    lbl.pack(pady=16)

    def do_submit(_e=None):
        val = entry.get()
        state["submitted"] = val
        lbl.config(text="submitted: %s" % val)

    btn.config(command=do_submit)
    entry.bind("<Return>", do_submit)

    root.update()
    time.sleep(0.2)
    root.lift()
    root.focus_force()
    root.update()

    stop_event = threading.Event()
    result = {}

    def log(kind, text):
        logs.append((kind, text))
        print("  [%s] %s" % (kind, text[:220]), flush=True)

    def status(t):
        print("  status:", t, flush=True)

    instruction = (
        "屏幕上有一个测试窗口 'DeepSeek Skydive E2E Realtime Test'，里面有输入框和蓝色 SUBMIT 按钮。"
        "请在输入框里输入 hello123（全小写字母加数字，不要加别的字符），然后点击 SUBMIT 按钮提交。"
        "完成后用 done 回复。"
    )

    def worker():
        agent = RealtimeRun(cfg.copy(), log, status, lambda items: None, stop_event)
        result["res"] = agent.run(instruction)

    th = threading.Thread(target=worker, daemon=True)
    deadline = time.time() + 100
    root.after(300, lambda: th.start())

    def poll():
        if state["submitted"] is not None:
            if time.time() - t_start > 1.5:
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

    elapsed = time.time() - t_start
    print("\n===== RESULT =====")
    print("elapsed: %.2fs" % elapsed)
    print("submitted:", repr(state["submitted"]))
    res = result.get("res") or {}
    print("agent result: steps=%s done=%s final=%r" % (res.get("steps"), res.get("done"), res.get("final_text")))
    print("rt metrics:", res.get("rt"))
    if state["submitted"] == "hello123":
        print("E2E REALTIME PASS: continuous video stream + streaming commands submitted hello123.")
        return 0
    print("E2E REALTIME FAIL.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
