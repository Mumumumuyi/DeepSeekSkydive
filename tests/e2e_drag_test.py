# -*- coding: utf-8 -*-
"""端到端测试（drag）：Tk 窗口画布上左边一个蓝色圆点、右边一个绿色方框；Agent 需 drag 把圆点拖进方框。

用法：python tests/e2e_drag_test.py
成功标准：松开时圆点中心落在绿色方框内（state["dropped"] is True）。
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
    root.title("DeepSeek Skydive E2E Drag Test")
    root.geometry("760x460+800+480")
    root.attributes("-topmost", True)
    root.configure(bg="#ffffff")

    cv = tk.Canvas(root, width=760, height=420, bg="#ffffff", highlightthickness=0, bd=0)
    cv.pack(fill="both", expand=True)
    cv.create_text(380, 28, text="把蓝色圆点拖进绿色方框", font=("Segoe UI", 18, "bold"), fill="#111111")

    # 绿色目标框
    cv.create_rectangle(500, 130, 680, 310, outline="#16a34a", width=5, dash=(8, 4))
    cv.create_text(590, 320, text="DROP HERE", font=("Segoe UI", 13, "bold"), fill="#16a34a")

    state = {"hx": 130, "hy": 220, "dragging": False, "dropped": False, "press": 0, "release": 0}

    def draw_handle():
        cv.coords(handle, state["hx"] - 34, state["hy"] - 34, state["hx"] + 34, state["hy"] + 34)

    handle = cv.create_oval(130 - 34, 220 - 34, 130 + 34, 220 + 34, fill="#2d5bff", outline="#1e40af", width=3)

    def hit(x, y):
        return (x - state["hx"]) ** 2 + (y - state["hy"]) ** 2 <= 44 * 44

    def on_press(e):
        if hit(e.x, e.y):
            state["dragging"] = True
            state["press"] += 1

    def on_drag(e):
        if state["dragging"]:
            state["hx"], state["hy"] = e.x, e.y
            draw_handle()

    def on_release(e):
        state["release"] += 1
        if state["dragging"]:
            state["dragging"] = False
            state["hx"], state["hy"] = e.x, e.y
            draw_handle()
            if 500 <= e.x <= 680 and 130 <= e.y <= 310:
                state["dropped"] = True
                cv.create_text(590, 350, text="DROPPED!", font=("Segoe UI", 16, "bold"), fill="#16a34a")

    cv.bind("<ButtonPress-1>", on_press)
    cv.bind("<B1-Motion>", on_drag)
    cv.bind("<ButtonRelease-1>", on_release)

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
        "屏幕上有一个测试窗口 'DeepSeek Skydive E2E Drag Test'：画布左边有一个蓝色大圆点，右边有一个绿色方框（DROP HERE）。"
        "请用 drag X1,Y1 X2,Y2 命令把蓝色圆点拖到绿色方框的中间，完成后用 done 回复。"
    )

    def worker():
        agent = RealtimeRun(cfg.copy(), log, status, lambda items: None, stop_event)
        result["res"] = agent.run(instruction)

    th = threading.Thread(target=worker, daemon=True)
    deadline = time.time() + 100
    root.after(300, lambda: th.start())

    def poll():
        if (state["dropped"] and result.get("res") is not None) or result.get("res") is not None or time.time() > deadline:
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
    print("dropped:", state["dropped"], "pos:", (state["hx"], state["hy"]),
          "press:", state["press"], "release:", state["release"])
    print("agent result:", result.get("res"))
    if state["dropped"]:
        print("E2E DRAG PASS: agent dragged the dot into the drop zone.")
        return 0
    print("E2E DRAG FAIL.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
