# -*- coding: utf-8 -*-
"""生成 assets/ 里的图标与提示音（全部由代码画出 / 合成），以及 README 用的预览图。

用法：python tools/make_assets.py
"""
import math
import os
import sys
import wave

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
import glass_hud  # noqa: E402

SR = 48000


def chime(path, notes):
    """两声木琴似的短音；notes = [(起始秒, 频率)]。"""
    t = np.arange(int(SR * 0.6)) / SR
    x = np.zeros_like(t)
    for at, f in notes:
        u = np.maximum(t - at, 0)
        env = np.exp(-u / 0.11) * np.clip(u / 0.004, 0, 1)
        x += env * (np.sin(2 * math.pi * f * u) + 0.28 * np.sin(2 * math.pi * 3.93 * f * u) * np.exp(-u / 0.03))
    x *= np.clip((t[-1] - t) / 0.05, 0, 1) * 0.30 / max(1e-6, np.abs(x).max())
    pcm = np.repeat((x * 32767).astype("<i2")[:, None], 2, axis=1)
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def preview(path, S=2.0):
    """四种形态画在一张渐变底图上（离线渲染，不截屏）。"""
    W, H = int(900 * S), int(250 * S)
    Y, X = np.mgrid[0:H, 0:W].astype(np.float32)
    u, v = X / W, Y / H
    bg = np.dstack([0.16 + 0.30 * u, 0.24 + 0.22 * v + 0.10 * u, 0.46 + 0.22 * (1 - v)]).astype(np.float32)
    r = glass_hud.HudRenderer(S)

    def pill(x, y, w, h, text, **k):
        d = dict(x=x * S, y=y * S, w=w * S, h=h * S, r=(20 if k.get("bubble") else 18) * S, morph=1.0, melt=0.0,
                 melt_raw=0.0, rot=0.0, alpha=1.0, text=text, text_alpha=1.0, bubble=False, shimmer=False, stop=0.0,
                 stop_hover=0.0, buttons=[])
        return dict(d, **k)

    def comp(x, y, text, stop):
        return dict(x=x * S, y=y * S, w=344 * S, h=54 * S, alpha=1.0, ring=0.0, stop=stop, mic_hover=0.0,
                    stop_hover=0.0, text=text, placeholder="Skydive", cursor=len(text), sel=None, caret=0.0)

    def flower(cx, cy, d, energy):
        return dict(cx=cx * S, cy=cy * S, d=d * S, rot=0.1, energy=energy, alpha=1.0)

    ask = pill(490, 120, 344, 96, "将把这封邮件发送给 3 位收件人，是否继续？", bubble=True)
    ask["buttons"] = [dict(x=(816 - 160 + i * 84) * S, y=(120 + 50) * S, w=76 * S, h=32 * S, label=t, primary=p, hover=0.0)
                      for i, (t, p) in enumerate((("拒绝", False), ("允许", True)))]
    for st in (dict(comp=comp(66, 34, "打开记事本写一句你好", 1.0), pill=pill(183, 95, 110, 36, "正在看屏幕")),
               dict(blossom=flower(238, 178, 62, 1.0), pill=pill(188, 204, 100, 36, "正在听", stop=0.0)),
               dict(comp=comp(490, 34, "", 0.0), pill=ask)):
        body = glass_hud.tint(bg[::8, ::8].copy(), W, H, 0.0)
        f = r.render(dict(st, tone=0.0, t=0.4, back_key=id(st)), body)
        a = f[..., 3:]
        bg = bg * (1 - a) + f[..., :3] * a
    Image.fromarray((np.clip(bg, 0, 1) * 255 + 0.5).astype(np.uint8)).save(path)


def main():
    out = os.path.join(ROOT, "assets")
    os.makedirs(os.path.join(out, "sounds"), exist_ok=True)
    big = glass_hud.flower_image(256)
    big.save(os.path.join(out, "app_icon.ico"), sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
    chime(os.path.join(out, "sounds", "start.wav"), [(0.0, 587.3), (0.09, 880.0)])
    chime(os.path.join(out, "sounds", "end.wav"), [(0.0, 880.0), (0.09, 587.3)])
    os.makedirs(os.path.join(ROOT, "docs"), exist_ok=True)
    preview(os.path.join(ROOT, "docs", "preview.png"))
    print("OK", out)


if __name__ == "__main__":
    main()
