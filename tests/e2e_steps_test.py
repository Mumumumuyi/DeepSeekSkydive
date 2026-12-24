# -*- coding: utf-8 -*-
"""端到端测试（多步换屏）：窗口先显示 STEP 1 + NEXT 按钮；点后变 STEP 2 + FINISH 按钮；完成后显示 ALL DONE。

用法：python tests/e2e_steps_test.py [keep_images]
成功标准：state["completed"] is True（=> 至少 2 步、每步都要看新截图）。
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
    if len(sys.argv) > 1:
        cfg["keep_images"] = int(sys.argv[1])
    root = tk.Tk()
    root.title("DeepSeek Skydive E2E Steps Test")
    root.geometry("760x420+800+480")
    root.attributes("-topmost", True)
    root.configure(bg="#ffffff")

    state = {"step": 1, "completed": False}
    title = tk.Label(root, text="STEP 1", font=("Segoe UI", 34, "bold"), bg="#ffffff", fg="#111111")
    title.pack(pady=(36, 12))
    hint = tk.Label(root, text="Click NEXT to continue", font=("Segoe UI", 15), bg="#ffffff", fg="#555555")
    hint.pack(pady=(0, 20))
    btn = tk.Button(root, text="NEXT", font=("Segoe UI", 28, "bold"), bg="#2d5bff", fg="white",
                    activebackground="#4a72ff", padx=44, pady=14)
    btn.pack()

    def on_click():
        if state["step"] == 1:
            state["step"] = 2
            title.config(text="STEP 2")
            hint.config(text="Click FINISH to complete")
            btn.config(text="FINISH")
            root.update()
        else:
            state["completed"] = True
            title.config(text="ALL DONE")
            hint.config(text="Task complete")
            btn.config(text="FINISH", state="disabled")
            root.update()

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
        "屏幕上有一个测试窗口 'DeepSeek Skydive E2E Steps Test'，它要求你按提示一步步操作："
        "先点击 NEXT 按钮，等窗口变化后再按提示继续，直到窗口显示 ALL DONE。完成后用 done 回复。"
    )

    def worker():
        agent = RealtimeRun(cfg.copy(), log, status, lambda items: None, stop_event)
        result["res"] = agent.run(instruction)

    th = threading.Thread(target=worker, daemon=True)
    deadline = time.time() + 100
    root.after(300, lambda: th.start())

    def poll():
        if state["completed"] and result.get("res") is not None:
            root.after(200, root.quit)
            return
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
    print("completed:", state["completed"])
    print("agent result:", result.get("res"))
    if state["completed"] and result.get("res", {}).get("steps", 0) >= 2:
        print("E2E STEPS PASS: agent clicked NEXT, saw the new screen, clicked FINISH.")
        return 0
    print("E2E STEPS FAIL.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
