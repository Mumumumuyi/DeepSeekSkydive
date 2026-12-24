# -*- coding: utf-8 -*-
"""真实速度测试：真 App + 真模型 + 真本地识别；语音用系统 TTS 合成后按实时节奏送入（不占用麦克风）。
测「回车 / 说完最后一个字 → 按钮真的被点到 / 动作执行」的时间。用法：python tests/e2e_speed_test.py
"""
import ctypes
import os
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import wave

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
import config as cfgmod  # noqa: E402

_load = cfgmod.load_config
cfgmod.load_config = lambda *a, **k: dict(_load(*a, **k), tray_icon=False, voice_loop=False, save_sessions=False,
                                          auto_orb=False, voice_cues=False, user_takeover=False)
import asr  # noqa: E402
import quick  # noqa: E402
import ui  # noqa: E402
import voice  # noqa: E402

voice.speak_async = lambda *a, **k: None


def tts(text):
    p = os.path.join(tempfile.gettempdir(), "skydive_tts.wav")
    ps = ("Add-Type -A System.Speech;$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
          "$f=New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000,'Sixteen','Mono');"
          "$s.SelectVoice('Microsoft Huihui Desktop');$s.SetOutputToWaveFile('%s',$f);$s.Speak('%s');$s.Dispose()" % (p, text))
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, creationflags=0x08000000)
    with wave.open(p) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    loud = np.where(np.abs(x) > 0.02)[0]
    return x[loud[0]:loud[-1]]


class FakeMic:
    """按实时节奏送：0.5 秒安静 → 语音 → 一直安静。"""
    clip, spoke_at = None, 0.0

    def __init__(self, cb):
        self.cb, self.on = cb, False

    def start(self):
        self.on = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        x = np.concatenate([np.zeros(16000), FakeMic.clip, np.zeros(16000 * 12)]).astype(np.float32)
        x += np.random.default_rng(0).normal(0, 0.0004, len(x)).astype(np.float32)
        end, t0 = 16000 + len(FakeMic.clip), time.perf_counter()
        for i in range(0, len(x) - 512, 512):
            if not self.on:
                return
            time.sleep(max(0, t0 + (i + 512) / 16000 - time.perf_counter()))
            self.cb(x[i:i + 512])
            if i < end <= i + 512:
                FakeMic.spoke_at = time.perf_counter()

    def stop(self):
        self.on = False

    close = stop


_make = asr.create_voice_stream


def make(*a, **k):
    s = _make(*a, **k)
    s._stream_factory = FakeMic
    return s


asr.create_voice_stream = make


def main():
    app = ui.App()
    root = app.root
    hits = []
    win = tk.Toplevel(root, bg="#ffffff")
    win.title("Skydive Speed E2E")
    win.geometry("1100x420+700+760")
    win.attributes("-topmost", True)
    colors = {"保存": "#2d5bff", "取消": "#d33", "刷新列表": "#2a2"}
    for i, (n, c) in enumerate(colors.items()):
        tk.Button(win, text=n, font=("Microsoft YaHei UI", 18, "bold"), bg=c, fg="white",
                  command=lambda n=n: hits.append((n, time.perf_counter()))).place(x=60 + i * 340, y=140, width=300, height=110)
    acted = []
    real = quick.run
    quick.run = lambda a, inp, t: (acted.append((a[0], time.perf_counter())), real(a, inp, t))

    def pump(sec, until=None):
        t0 = time.time()
        while time.time() - t0 < sec and not (until and until()):
            root.update()
            time.sleep(0.002)

    def idle():
        pump(20, lambda: not app._working)
        app._collapse_to_orb()
        pump(0.4)
        hits.clear()
        acted.clear()

    def typed(label, text, want, pause):
        app._show_composer()
        pump(0.6)
        app.entry.insert(0, text)
        pump(pause)
        t0 = time.perf_counter()
        app._on_submit()
        box = acted if want is None else hits
        pump(12, lambda: box)
        ok = bool(box) and (want is None or box[0][0] == want)
        print("%-26s %s  %4.0f ms" % (label, "OK  " if ok else "FAIL", (box[0][1] - t0) * 1000 if box else -1), flush=True)
        idle()
        return ok

    def spoken(label, text, want):
        FakeMic.clip, FakeMic.spoke_at = tts(text), 0.0
        app._on_voice_click()
        box = acted if want is None else hits
        pump(16, lambda: box)
        ok = bool(box) and (want is None or box[0][0] == want)
        heard = [b.get("text") for b in app._view.blocks if b["type"] == "user"][-1:]
        print("%-26s %s  %4.0f ms   听到 %s" % (label, "OK  " if ok else "FAIL",
                                             (box[0][1] - FakeMic.spoke_at) * 1000 if box else -1, heard), flush=True)
        idle()
        return ok

    pump(4.0)                                   # 等识别模型预载
    res = [typed("打字·简单指令", "向下滚动", None, 0.1),
           typed("打字·立刻回车", "点击取消按钮，只点一次", "取消", 0.02),
           typed("打字·停顿 1 秒再回车", "点击保存按钮，只点一次", "保存", 1.0),
           spoken("语音·简单指令", "向下滚动", None),
           spoken("语音·要看屏幕", "点击取消按钮", "取消"),
           spoken("语音·要看屏幕", "点击保存按钮", "保存")]
    app._on_close()
    print("E2E SPEED", "PASS" if all(res) else "FAIL")
    return 0 if all(res) else 1


if __name__ == "__main__":
    sys.exit(main())
