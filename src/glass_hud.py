# -*- coding: utf-8 -*-
"""液态玻璃 HUD：输入胶囊 / 语音花球 / 状态药丸 / 回答气泡，全部画在一个分层窗口里。

形态：
  - composer：一条磨砂玻璃胶囊，只有文字、麦克风；执行中多一个圆形停止键；聚焦时外圈蓝环
  - 状态药丸：从胶囊下沿「滴」出一朵小花，再拉伸成药丸，文字带流光
  - voice：花球坐在「正在听 ◼」药丸上，说话时由灰蓝变成亮青
  - 玻璃：采样窗口背后的桌面 → 模糊 → 提亮/加饱和；背景亮则换深色字
形状全部用有符号距离场（SDF）表示，所以能相互融合、逐像素抗锯齿。

GlassHud 在自己的渲染线程里推进弹簧并用 GPU 画（gl_surface，垂直同步，跟随显示器原生刷新率）；App 只在
主线程改它的公开字段（form / text / status / reply …）。点击经 on_click 回调，回调里不要直接碰 Tk。
HudRenderer 是同一画法的 CPU 版：离线渲染 / 测试用，显卡初始化失败时也由它顶上（此时由 tick() 驱动）。
尺寸单位：代码里的常量是 96dpi 逻辑像素，乘 S 得物理像素。
"""
import collections
import math
import sys
import threading
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

import glassui as g
from blossom_mark import INNER, OUTER

COMP_W, COMP_H = 344, 54        # 输入胶囊
PILL_H = 36                     # 状态药丸
GAP = 7                         # 胶囊与药丸间距
BLOSSOM_D = 72                  # 语音态花球直径
ORB_D = 46                      # 待机花球直径
OVERLAP = 6                     # 花球压住药丸的高度
BUBBLE_W = 400                  # 回答气泡最大宽
MARGIN = 26                     # 四周留给阴影与蓝环
PX_INPUT, PX_PILL, PX_BUBBLE = 17.5, 14.0, 14.5


def _ss(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _c(v):
    return np.asarray(v, np.float32)


def _mix(a, b, t):
    return a + (b - a) * t


class Spring:
    """带速度的弹簧标量；中途改目标不会跳变。"""

    def __init__(self, x=0.0, response=0.34, damping=0.78):
        self.x = self.target = float(x)
        self.v = 0.0
        self.k = (2 * math.pi / response) ** 2
        self.c = 4 * math.pi * damping / response

    def step(self, dt):
        n = max(1, int(math.ceil(dt / 0.008)))
        h = dt / n
        for _ in range(n):
            self.v += (self.k * (self.target - self.x) - self.c * self.v) * h
            self.x += self.v * h
        if abs(self.target - self.x) < 1e-3 and abs(self.v) < 1e-2:
            self.x, self.v = self.target, 0.0
        return self.x

    def snap(self, x):
        self.x = self.target = float(x)
        self.v = 0.0

    @property
    def moving(self):
        return self.x != self.target or self.v != 0.0


# ---------------------------------------------------------------- 花球
_OUT = np.asarray(OUTER, np.float32)
_ang = np.arctan2(_OUT[:, 1], _OUT[:, 0])
_order = np.argsort(_ang)
_ANG = _ang[_order]
_RAD = np.hypot(_OUT[:, 0], _OUT[:, 1])[_order]
_LOBES = _ANG[[i for i in range(len(_RAD)) if _RAD[i] == max(_RAD[max(0, i - 5):i + 6])]]


def flower_radius(theta):
    return np.interp(theta, _ANG, _RAD, period=2 * math.pi)


class HudRenderer:
    def __init__(self, scale):
        self.S = float(scale)
        self._text_cache = {}
        self._flower_cache = {}
        self._comp_key = None
        self._comp_layer = None
        self._grid = None

    def px(self, v):
        return v * self.S

    # ---- 文字 / 图标层（白色，颜色在合成时乘上去）----
    def text_mask(self, text, pt, bold=False, max_w=None):
        """返回 (alpha 数组, 宽, 高)。max_w 给出时自动折行。"""
        key = (text, pt, bold, max_w)
        hit = self._text_cache.get(key)
        if hit is not None:
            return hit
        px = max(8, int(round(pt * self.S)))
        lh = int(round(g.line_height(px) * (1.12 if max_w else 1.0)))
        lines = g.wrap_text(text, max_w, "ui", px, bold) if max_w else [text]
        w = int(math.ceil(max([g.measure_text(t, "ui", px, bold) for t in lines] or [0]))) + 2
        im = Image.new("RGBA", (max(1, w), max(1, lh * len(lines))), (255, 255, 255, 0))
        d = ImageDraw.Draw(im)
        for i, t in enumerate(lines):
            g.draw_text(d, 0, i * lh, t, "ui", px, bold, (255, 255, 255, 255))
        out = (np.asarray(im, np.float32)[..., 3] / 255.0, im.width, im.height)
        if len(self._text_cache) > 80:
            self._text_cache.clear()
        self._text_cache[key] = out
        return out

    def icon_mask(self, name, size):
        key = ("icon", name, size)
        if key not in self._text_cache:
            n = int(round(size * self.S))
            k = n * 4 / 24.0                    # 24 网格，4 倍超采样
            im = Image.new("L", (n * 4, n * 4), 0)
            d, lw = ImageDraw.Draw(im), int(round(1.75 * k))
            d.rounded_rectangle((8.2 * k, 2 * k, 15.8 * k, 14.6 * k), 3.8 * k, outline=255, width=lw)
            d.arc((4.6 * k, 4.2 * k, 19.4 * k, 18.6 * k), 12, 168, fill=255, width=lw)
            d.line((12 * k, 18.2 * k, 12 * k, 22 * k), fill=255, width=lw)
            self._text_cache[key] = np.asarray(im.resize((n, n), Image.LANCZOS), np.float32) / 255.0
        return self._text_cache[key]

    # ---- 合成辅助 ----
    @staticmethod
    def _over(rgb, a, color, alpha):
        """把 color（标量色或 HxWx3）按 alpha 叠到直通 alpha 的 (rgb, a) 上。"""
        out_a = alpha + a * (1.0 - alpha)
        k = (alpha / np.maximum(out_a, 1e-4))[..., None]
        rgb += (np.asarray(color, np.float32) - rgb) * k
        a[...] = out_a

    def _fill_box(self, rgb, a, x, y, w, h, r, color, alpha):
        x0, x1 = int(max(0, x - 2)), int(min(a.shape[1], x + w + 3))
        y0, y1 = int(max(0, y - 2)), int(min(a.shape[0], y + h + 3))
        if x1 <= x0 or y1 <= y0:
            return
        sd = self._sd_box(self._X[y0:y1, x0:x1], self._Y[y0:y1, x0:x1], x, y, w, h, r)
        self._over(rgb[y0:y1, x0:x1], a[y0:y1, x0:x1], color, np.clip(0.5 - sd, 0, 1) * alpha)

    def _stamp(self, rgb, a, mask, x, y, color, opacity=1.0):
        x, y = int(round(x)), int(round(y))
        h, w = mask.shape
        x0, y0, x1, y1 = max(0, x), max(0, y), min(a.shape[1], x + w), min(a.shape[0], y + h)
        if x1 > x0 and y1 > y0 and opacity > 0.004:
            self._over(rgb[y0:y1, x0:x1], a[y0:y1, x0:x1], color, mask[y0 - y:y1 - y, x0 - x:x1 - x] * opacity)

    @staticmethod
    def _sd_box(X, Y, x, y, w, h, r):
        qx = np.abs(X - (x + w / 2.0)) - (w / 2.0 - r)
        qy = np.abs(Y - (y + h / 2.0)) - (h / 2.0 - r)
        return np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - r

    @staticmethod
    def _sd_flower(X, Y, cx, cy, R, rot):
        dx, dy = X - cx, Y - cy
        return (np.hypot(dx, dy) - R * flower_radius(np.arctan2(dy, dx) - rot)) * 0.94

    # ---- 玻璃 ----
    def glass(self, rgb, a, sd, back, tone, opacity, y0, y1, ring=0.0, top_edge=False):
        """sd：形状距离场；back：tint() 之后的玻璃底色；tone 0=深底白字 1=浅底深字。"""
        S = self.S
        cov = np.clip(0.5 - sd, 0, 1) * opacity
        # 阴影（下移的 sd 近似）
        k = int(round(5 * S))
        low = np.empty_like(sd)
        low[k:] = sd[:-k]
        low[:k] = sd[:1] if top_edge else sd[:1] + 40 * S
        sh = np.exp(-(np.maximum(low, 0) / (10.0 * S)) ** 2) * (0.30 - 0.12 * tone) * opacity
        self._over(rgb, a, (0.02, 0.03, 0.08), sh * np.clip(sd + 0.5, 0, 1))
        if ring > 0.004:
            band = np.clip(sd + 0.5, 0, 1) * np.clip(3.6 * S - sd + 0.5, 0, 1)
            self._over(rgb, a, (0.11, 0.45, 0.76), band * 0.88 * ring * opacity)
        elif tone < 0.99:
            hair = np.clip(1 - np.abs(sd - 0.4), 0, 1)
            self._over(rgb, a, (0.05, 0.05, 0.16), hair * 0.55 * (1 - tone) * opacity)
        # 玻璃体：back 已经是模糊 + 提亮 + 加饱和后的颜色（见 tint）
        v = np.clip((self._Yc - y0) / max(1.0, y1 - y0), 0, 1)
        body = back + ((v - 0.35) * 0.05)[..., None]
        self._over(rgb, a, body, cov)
        # 边缘高光：下沿最亮、上沿次之、两侧淡
        rim = np.clip(1.0 - np.abs(sd + 1.1 * S * 0.7) / (0.85 * S), 0, 1)
        glow = np.exp(np.minimum(sd, 0) / (4.5 * S)) * (sd < 0)
        w = 0.16 + 0.26 * _ss(0.45, 0.0, v) + 0.42 * _ss(0.6, 1.0, v)
        self._over(rgb, a, _mix(_c([0.80, 0.78, 1.0]), _c([1.0, 1.0, 1.0]), tone),
                   (rim * w + glow * 0.13 * (0.4 + v)) * opacity * (sd < 0.5))
        if ring > 0.004:
            line = np.clip(1.0 - np.abs(sd + 0.5) / (0.8 * S), 0, 1)
            self._over(rgb, a, (0.40, 0.72, 1.0), line * 0.85 * ring * opacity)

    def flower(self, rgb, a, cx, cy, d, rot, energy, opacity=1.0, t=0.0):
        """语音花球。energy 0=安静（灰蓝玻璃）1=说话/工作（亮青）。"""
        S = self.S
        R = d / 2.0
        x0, x1 = int(max(0, cx - R * 1.35)), int(min(a.shape[1], cx + R * 1.35))
        y0, y1 = int(max(0, cy - R * 1.35)), int(min(a.shape[0], cy + R * 1.45))
        if x1 <= x0 or y1 <= y0 or opacity <= 0.004:
            return
        X, Y = self._X[y0:y1, x0:x1], self._Y[y0:y1, x0:x1]
        sub, sa = rgb[y0:y1, x0:x1], a[y0:y1, x0:x1]
        dx, dy = (X - cx) / R, (Y - cy) / R
        th = np.arctan2(dy, dx)
        rad = flower_radius(th - rot)
        rho = np.hypot(dx, dy)
        sd = (rho - rad) * R * 0.94
        low = (np.hypot(dx, dy - 0.10) - rad) * R
        self._over(sub, sa, (0.02, 0.03, 0.10),
                   np.exp(-(np.maximum(low, 0) / (0.20 * R)) ** 2) * 0.30 * opacity * np.clip(sd + 0.5, 0, 1))
        hair = np.clip(1 - np.abs(sd - 0.5), 0, 1)
        self._over(sub, sa, (0.04, 0.06, 0.20), hair * 0.55 * opacity)
        # 颜色：上青下蓝的流动渐变
        sway = 0.22 * math.sin(t * 0.9)
        v = np.clip(0.5 + 0.62 * (dy * math.cos(sway) - dx * (0.35 + math.sin(sway))), 0, 1)[..., None]
        idle = _mix(_c([0.42, 0.58, 0.78]), _c([0.22, 0.33, 0.64]), v)
        live = _mix(_c([0.20, 0.80, 0.95]), _c([0.05, 0.33, 0.97]), v)
        col = _mix(idle, live, energy)
        # 花瓣：瓣心通透、瓣缝发白
        lobe = np.zeros_like(rho)
        for l in _LOBES:
            lx, ly = 0.60 * math.cos(l + rot), 0.60 * math.sin(l + rot)
            lobe = np.maximum(lobe, np.exp(-((dx - lx) ** 2 + (dy - ly) ** 2) / 0.085))
        seam = np.clip(1 - lobe, 0, 1) * _ss(0.25, 0.75, rho)
        frost = _ss(-0.30 * R, 0.0, sd) * 0.62 + seam * 0.22
        ice = _mix(_c([0.70, 0.77, 0.93]), _c([0.74, 0.93, 1.0]), energy)
        col = _mix(col, ice, np.clip(frost, 0, 0.82)[..., None])
        self._over(sub, sa, np.clip(col, 0, 1), np.clip(0.5 - sd, 0, 1) * opacity)
        rim = np.clip(1 - np.abs(sd + 1.0 * S) / (0.95 * S), 0, 1) * (0.42 + 0.30 * np.clip(-dy, 0, 1))
        self._over(sub, sa, (0.93, 0.97, 1.0), rim * opacity)
        # 箭头
        key = int(round(d))
        m = self._flower_cache.get(key)
        if m is None:
            n = key * 4
            im = Image.new("L", (n, n), 0)
            ImageDraw.Draw(im).polygon([((p[0] * 1.10 + 1) * n / 2, (p[1] * 1.10 + 1) * n / 2) for p in INNER], fill=255)
            im = im.filter(ImageFilter.GaussianBlur(n * 0.006)).resize((key, key), Image.LANCZOS)
            if len(self._flower_cache) > 40:
                self._flower_cache.clear()
            m = self._flower_cache[key] = np.asarray(im, np.float32) / 255.0
        self._stamp(rgb, a, m, cx - key / 2.0, cy - key / 2.0,
                    _mix(_c([0.09, 0.13, 0.25]), _c([0.04, 0.19, 0.36]), energy), 0.95 * opacity)

    # ---- 一帧 ----
    def render(self, st, back):
        """st：见 GlassHud._frame_state；back：HxWx3 玻璃底色。返回 HxWx4 float32 直通 alpha。"""
        S, px = self.S, self.px
        h, w = back.shape[:2]
        if self._grid != (h, w):
            self._grid = (h, w)
            self._Y, self._X = np.mgrid[0:h, 0:w].astype(np.float32) + 0.5
        rgb = np.zeros((h, w, 3), np.float32)
        a = np.zeros((h, w), np.float32)
        # 白色按钮里的图形像镂空一样透出玻璃本身的颜色
        self._glyph = _c(np.clip(back[::16, ::16].reshape(-1, 3).mean(axis=0) * 0.85 - 0.03, 0, 0.5))
        tone = st["tone"]
        ink = _mix(_c([1.0, 1.0, 1.0]), _c([0.09, 0.10, 0.17]), tone)
        knob = _mix(_c([1.0, 1.0, 1.0]), _c([0.13, 0.14, 0.24]), tone)

        c, p = st.get("comp"), st.get("pill")
        sd_p = None
        if c:
            drop = p if p and p["melt"] > 0.01 else None
            # 键里不含窗口位置：弹跳时整体移动几像素，背景差异看不出来，不值得重算
            key = (st["back_key"], tone, c["alpha"], c["ring"], round(c["x"] % 1, 2), round(c["w"], 1), round(c["h"], 1))
            m = self.px(MARGIN)
            ox, oy = int(c["x"] - m), int(c["y"] - m)
            if key != self._comp_key:
                self._comp_key = key
                self._comp_layer = self._glass_layer(c, back, tone, h, w, None)
            ys, xs, lr, la, _ = self._comp_layer
            ys, xs = slice(max(0, oy), max(0, oy) + lr.shape[0]), slice(max(0, ox), max(0, ox) + lr.shape[1])
            if ys.stop > h or xs.stop > w:
                self._comp_layer = ys, xs, lr, la, _ = self._glass_layer(c, back, tone, h, w, None)
            rgb[ys, xs], a[ys, xs] = lr, la
            if drop:                            # 只重画被顶起的那一小段下沿
                dcx, bot, rx, ry = p["x"] + p["w"] / 2.0, c["y"] + c["h"], self.px(80), self.px(24)
                roi = (int(max(0, dcx - rx)), int(min(w, dcx + rx)), int(max(0, bot - ry)), int(min(h, bot + ry)))
                ys, xs, lr, la, _ = self._glass_layer(c, back, tone, h, w, drop, roi)
                rgb[ys, xs], a[ys, xs] = lr, la
        if p:
            ys, xs, lr, la, sd_p = self._glass_layer(p, back, tone, h, w, None)
            sub, sa = rgb[ys, xs], a[ys, xs]
            self._over(sub, sa, lr, la)
            p["_slice"] = (ys, xs)
        if c:
            self._composer_content(rgb, a, c, st, ink, knob)
        if p:
            self._pill_content(rgb, a, p, st, ink, knob, sd_p)
        b = st.get("blossom")
        if b:
            self.flower(rgb, a, b["cx"], b["cy"], b["d"], b["rot"], b["energy"], b["alpha"], st["t"])
        return np.dstack([np.clip(rgb, 0, 1), np.clip(a, 0, 1)])

    def _pill_sd(self, X, Y, p):
        m = p["morph"]                          # 0 = 小花  1 = 药丸
        sd = self._sd_box(X, Y, p["x"], p["y"], p["w"], p["h"], min(p["r"], p["h"] / 2.0))
        if m < 0.995:
            fl = self._sd_flower(X, Y, p["x"] + p["w"] / 2.0, p["y"] + p["h"] / 2.0, p["h"] * 0.5, p["rot"])
            sd = _mix(fl, sd, float(_ss(0.0, 1.0, m)))
        return sd

    def _glass_layer(self, o, back, tone, h, w, drop, roi=None):
        m = self.px(MARGIN)
        x0, x1 = int(max(0, o["x"] - m)), int(min(w, o["x"] + o["w"] + m))
        y0, y1 = int(max(0, o["y"] - m)), int(min(h, o["y"] + o["h"] + m))
        if roi:
            x0, x1, y0, y1 = roi
        ys, xs = slice(y0, y1), slice(x0, x1)
        X, Y = self._X[ys, xs], self._Y[ys, xs]
        if "ring" in o:
            sd = self._sd_box(X, Y, o["x"], o["y"], o["w"], o["h"], o["h"] / 2.0)
            if drop:                            # 药丸刚滴出来：胶囊下沿被它向上顶出一道弧
                cx, bot = drop["x"] + drop["w"] / 2.0, o["y"] + o["h"]
                bump = np.exp(-((X - cx) / self.px(34)) ** 2) * np.exp(-((Y - bot) / self.px(12)) ** 2)
                sd = sd + bump * self.px(5) * drop["melt"]
        else:
            sd = self._pill_sd(X, Y, o)
        rgb = np.zeros(X.shape + (3,), np.float32)
        a = np.zeros(X.shape, np.float32)
        self._Yc = Y
        self.glass(rgb, a, sd, back[ys, xs], tone, o["alpha"], o["y"], o["y"] + o["h"], ring=o.get("ring", 0.0),
                   top_edge=roi is not None)
        return ys, xs, rgb, a, sd

    def _disc(self, rgb, a, cx, cy, r, color, alpha):
        x0, x1 = int(max(0, cx - r - 2)), int(min(a.shape[1], cx + r + 3))
        y0, y1 = int(max(0, cy - r - 2)), int(min(a.shape[0], cy + r + 3))
        d = np.hypot(self._X[y0:y1, x0:x1] - cx, self._Y[y0:y1, x0:x1] - cy) - r
        self._over(rgb[y0:y1, x0:x1], a[y0:y1, x0:x1], color, np.clip(0.5 - d, 0, 1) * alpha)

    def _stop_button(self, rgb, a, cx, cy, r, knob, tone, alpha, hover):
        if alpha <= 0.01:
            return
        r = r * (0.6 + 0.4 * alpha) * (1.0 + 0.05 * hover)
        self._disc(rgb, a, cx, cy, r, knob, alpha)
        q = r * 0.40
        self._fill_box(rgb, a, cx - q, cy - q, 2 * q, 2 * q, q * 0.42,
                       _mix(self._glyph, _c([0.97, 0.97, 1.0]), tone), alpha)

    def _composer_content(self, rgb, a, c, st, ink, knob):
        px = self.px
        al = c["alpha"]
        cy = c["y"] + c["h"] / 2.0
        stop = c["stop"]
        mic = self.icon_mask("mic", 21)
        mic_cx = c["x"] + c["w"] - px(28) - px(41) * stop
        if c["mic_hover"] > 0.01:
            self._disc(rgb, a, mic_cx, cy, px(17), ink, 0.13 * c["mic_hover"] * al)
        self._stamp(rgb, a, mic, mic_cx - mic.shape[1] / 2.0, cy - mic.shape[0] / 2.0, ink, 0.96 * al)
        self._stop_button(rgb, a, c["x"] + c["w"] - px(27), cy, px(17), knob, st["tone"], stop * al, c["stop_hover"])
        # 文字 + 光标
        tx = c["x"] + px(22)
        room = int(mic_cx - px(24) - tx)
        text = c["text"]
        pts = PX_INPUT
        fpx = max(8, int(round(pts * self.S)))
        if room < 8:
            return
        mask, tw, th = self.text_mask(text or c["placeholder"], pts)
        caret = g.measure_text(text[:c["cursor"]], "ui", fpx) if text else 0.0
        off = max(0.0, min(caret - room + px(3), max(0.0, tw - room + px(3)))) if text else 0.0
        c["_scroll"] = off
        ty = cy - th / 2.0
        if text and c["sel"]:
            s0, s1 = (g.measure_text(text[:i], "ui", fpx) - off for i in c["sel"])
            s0, s1 = max(0, s0), min(room, s1)
            if s1 > s0:
                self._fill_box(rgb, a, tx + s0, cy - px(12), s1 - s0, px(24), px(3), (0.25, 0.55, 0.95), 0.55 * al)
        o = int(round(off))
        self._stamp(rgb, a, mask[:, o:o + room], tx, ty, ink, (0.97 if text else 0.76) * al)
        if c["caret"] > 0.01:
            self._fill_box(rgb, a, tx + caret - off - px(0.9), cy - px(12.5), px(1.9), px(25), px(0.9),
                           (0.45, 0.78, 1.0), c["caret"] * al)

    def _pill_content(self, rgb, a, p, st, ink, knob, sd):
        px = self.px
        al = p["alpha"] * p["text_alpha"]
        if not p["text"] or al <= 0.01:
            return
        ys, xs = p["_slice"]
        oy, ox = ys.start, xs.start
        if p["bubble"]:
            mask, w, h = self.text_mask(p["text"], PX_BUBBLE, max_w=int(px(BUBBLE_W - 36)))
            x, y = p["x"] + px(18), p["y"] + px(13)
        else:
            mask, w, h = self.text_mask(p["text"], PX_PILL)
            x = p["x"] + px(17)
            y = p["y"] + (p["h"] - h) / 2.0
        xi, yi = int(round(x)), int(round(y))
        ch, cw = min(h, a.shape[0] - yi), min(w, a.shape[1] - xi)
        ch, cw = min(ch, ys.stop - yi), min(cw, xs.stop - xi)
        if ch <= 0 or cw <= 0:
            return
        # 形变过程中文字被药丸边缘裁掉，不会溢出玻璃
        m = mask[:ch, :cw] * np.clip(0.5 - (sd[yi - oy:yi - oy + ch, xi - ox:xi - ox + cw] + px(6)), 0, 1)
        if p["shimmer"] and w > 4:
            # 一段暗带从左向右扫过（状态文字的流光）
            pos = (st["t"] * 0.62) % 1.5 - 0.25
            u = np.arange(cw, dtype=np.float32) / max(1, w)
            m = m * (1.0 - 0.52 * np.exp(-((u - pos) / 0.16) ** 2))
        self._stamp(rgb, a, m, xi, yi, ink, 0.94 * al)
        if p["stop"] > 0.01:
            self._stop_button(rgb, a, p["x"] + p["w"] - px(19), p["y"] + p["h"] / 2.0, px(11.5), knob,
                              st["tone"], p["stop"] * al, p["stop_hover"])
        for b in p["buttons"]:
            box = (b["x"], b["y"], b["w"], b["h"], b["h"] / 2.0)
            if b["primary"]:
                self._fill_box(rgb, a, *box, knob, al * (1.0 if b["hover"] else 0.93))
                col = _mix(self._glyph * 0.8, _c([1.0, 1.0, 1.0]), st["tone"])
            else:
                self._fill_box(rgb, a, *box, ink, al * (0.24 if b["hover"] else 0.14))
                col = ink
            bm, bw, bh = self.text_mask(b["label"], PX_PILL, True)
            self._stamp(rgb, a, bm, b["x"] + (b["w"] - bw) / 2.0, b["y"] + (b["h"] - bh) / 2.0, col, al)


def blur_small(img, scale, f=8):
    """桌面截图 → 1/f 尺寸的模糊图（float32 0..1）。"""
    w, h = img.size
    small = img.convert("RGB").resize((max(2, w // f), max(2, h // f)), Image.BOX)
    return np.asarray(small.filter(ImageFilter.GaussianBlur(13.0 * scale / f)), np.float32) / 255.0


def tint(small, w, h, tone):
    """模糊背景 → 玻璃底色（提亮、加饱和；tone 越大越白），放大到 w×h。"""
    lum = small.mean(axis=2, keepdims=True)
    sat = np.clip(lum + (small - lum) * 1.45, 0, 1)
    body = _mix(sat * 0.80 + _c([0.165, 0.170, 0.215]), sat * 0.40 + _c([0.585, 0.585, 0.595]), tone)
    im = Image.fromarray((np.clip(body, 0, 1) * 255 + 0.5).astype(np.uint8), "RGB").resize((w, h), Image.BILINEAR)
    return np.asarray(im, np.float32) * (1.0 / 255.0)


def flower_image(d, energy=0.75):
    """静态花球图标（设置窗等处用），RGBA d×d。"""
    r = HudRenderer(d / 60.0)
    r._Y, r._X = np.mgrid[0:d, 0:d].astype(np.float32) + 0.5
    rgb, a = np.zeros((d, d, 3), np.float32), np.zeros((d, d), np.float32)
    r.flower(rgb, a, d / 2.0, d * 0.48, d * 0.86, 0.1, energy)
    return Image.fromarray((np.dstack([np.clip(rgb, 0, 1), a]) * 255 + 0.5).astype(np.uint8), "RGBA")


class GlassHud:
    """HUD 窗口：目标状态由 App 设置，tick() 推进弹簧并在需要时重绘。

    form：'hidden' | 'orb' | 'composer' | 'voice'
    on_click(name, button)：name ∈ orb / blossom / entry / mic / stop / pill / allow / deny；button 0=左 2=右
    """

    def __init__(self, scale, screen_w, on_click, hide_from_capture=True, reduce_motion=False):
        import user_guard
        self._ug = user_guard
        self.S = float(scale)
        self.r = HudRenderer(scale)
        self.on_click = on_click
        self.reduce_motion = reduce_motion
        self.cx = screen_w // 2             # 水平中心（屏幕物理像素）
        self.top = int(12 * self.S)
        self.form = "hidden"
        self.placeholder = "Skydive"
        self.text, self.cursor, self.sel, self.focused = "", 0, None, False
        self.status, self.reply, self.buttons = None, None, ()
        self.working = False
        self.energy = 0.0                   # App 每拍写入：0 安静 … 1 说话 / 工作
        self._sct = None
        self._back = self._back_small = self._blur = self._back_tone = None
        self._back_rect, self._back_t, self._back_id = None, 0.0, 0
        self._rects, self._hover = {}, None
        self._drag = None
        self._t = self._t_draw = time.monotonic()
        self._last_key = None
        self._visible = self._moving = False
        self._born = 0.0
        self._shown_text = ""
        self.window_rect = (0, 0, 8, 8)     # 当前窗口 (x, y, w, h)
        self.stamps = collections.deque(maxlen=1200)   # 每帧上屏时刻，供帧率检查
        sp = Spring
        self.s = {"comp": sp(0, .30, .9), "stop": sp(0, .34, .72), "ring": sp(0, .25, 1), "tone": sp(0, .45, 1),
                  "mic_h": sp(0, .2, 1), "stop_h": sp(0, .2, 1), "drop": sp(0, .42, .74),
                  "pill_a": sp(0, .28, 1), "pill_w": sp(PILL_H, .40, .76), "pill_h": sp(PILL_H, .38, .84),
                  "pill_y": sp(0, .36, .80), "morph": sp(0, .30, .95), "melt": sp(0, .34, .9),
                  "text_a": sp(0, .24, 1), "pstop": sp(0, .3, .8), "bl_a": sp(0, .26, 1),
                  "bl_d": sp(ORB_D, .42, .70), "energy": sp(0, .30, 1), "bump": sp(0, .32, .45)}
        self._hide = bool(hide_from_capture)
        self.win = None                     # CPU 后备窗口
        self._quit = threading.Event()
        self._ready = threading.Event()
        self.gpu_error = None
        self._thread = threading.Thread(target=self._gpu_main, name="HudRender", daemon=True)
        self._thread.start()
        self._ready.wait(5.0)
        self.gpu = self.gpu_error is None and self._ready.is_set()
        if self.gpu:
            sys.setswitchinterval(0.001)    # 截图 / 推理线程别占着 GIL 让动画掉帧
        else:
            import layered
            self.win = layered.LayeredWindow(self.cx, self.top, 8, 8, on_click=self._clicked, on_move=self._moved,
                                             on_leave=self._left, title="DeepSeek Skydive")
            self._adopt(self.win.hwnd)

    def _adopt(self, hwnd):
        self.hwnd = hwnd
        # 自己不进截图：玻璃才能实时采样背后的桌面，模型画面也不会被 HUD 遮挡
        self.excluded = self._hide and self._ug.exclude_from_capture(hwnd, True)

    # ---- App 接口 ----
    def bump(self, amount=1.0):
        """提交 / 急停时的弹一下。"""
        if not self.reduce_motion:
            self.s["bump"].v += 90.0 * amount

    def _pill_spec(self):
        """(文字, 是否气泡, 宽, 高)，逻辑像素。"""
        px = self.S
        if self.reply:
            _, w, h = self.r.text_mask(self.reply, PX_BUBBLE, max_w=int((BUBBLE_W - 36) * px))
            hh = h / px + 26 + (46 if self.buttons else 0)
            return self.reply, True, max(w / px + 38, 230 if self.buttons else 64), max(hh, 44)
        text = self.status or ""
        _, w, _ = self.r.text_mask(text, PX_PILL)
        return text, False, min(BUBBLE_W, w / px + 34 + (27 if self.form == "voice" else 0)), PILL_H

    def _retarget(self, now):
        s, f = self.s, self.form
        s["comp"].target = 1.0 if f == "composer" else 0.0
        s["bl_a"].target = 1.0 if f in ("orb", "voice") else 0.0
        s["bl_d"].target = BLOSSOM_D if f == "voice" else ORB_D
        s["stop"].target = 1.0 if self.working else 0.0
        s["ring"].target = 1.0 if self.focused and f == "composer" else 0.0
        s["mic_h"].target = 1.0 if self._hover == "mic" else 0.0
        s["stop_h"].target = 1.0 if self._hover == "stop" else 0.0
        s["energy"].target = max(0.0, min(1.0, self.energy))
        s["pstop"].target = 1.0 if f == "voice" and not self.reply else 0.0
        s["drop"].target = 1.0 if f != "hidden" else 0.0
        text, bubble, w, h = self._pill_spec()
        want = f in ("composer", "voice") and bool(text)
        base = COMP_H + GAP if f == "composer" else BLOSSOM_D - OVERLAP
        if want:
            if s["pill_a"].target == 0.0:                       # 诞生：先是一朵小花
                self._born = now
                s["pill_w"].snap(PILL_H)
                s["pill_h"].snap(PILL_H)
                s["morph"].snap(0.0 if f == "composer" else 1.0)
                s["melt"].snap(1.0 if f == "composer" else 0.0)
                s["pill_y"].snap(base - (14 if f == "composer" else 6))
                s["text_a"].snap(0.0)
                self._shown_text = text
            s["pill_a"].target = 1.0
            s["pill_y"].target = base
            hold = f == "composer" and now - self._born < 0.24
            s["morph"].target = 0.0 if hold else 1.0
            s["melt"].target = 0.0 if now - self._born > 0.12 else 1.0
            s["pill_w"].target = PILL_H if hold else w
            s["pill_h"].target = PILL_H if hold else h
            if text != self._shown_text:                        # 换字：淡出旧的再淡入新的
                s["text_a"].target = 0.0
                if s["text_a"].x < 0.12:
                    self._shown_text = text
            else:
                s["text_a"].target = 0.0 if hold else 1.0
        else:
            s["pill_a"].target = 0.0
            s["text_a"].target = 0.0
            s["melt"].target = 0.0
            s["pill_w"].target = PILL_H
            s["pill_h"].target = PILL_H
        return bubble

    def _advance(self, now, dt):
        self._follow_drag()
        bubble = self._retarget(now)
        for sp in self.s.values():
            sp.snap(sp.target) if self.reduce_motion else sp.step(dt)
        self._moving = any(sp.moving for k, sp in self.s.items() if k not in ("energy", "tone"))
        return bubble

    def tick(self):
        """CPU 后备路径推进一帧；GPU 路径由渲染线程自走。返回建议的下次间隔（毫秒）。"""
        if self.gpu:
            return 15
        now = time.monotonic()
        dt, self._t = min(0.05, now - self._t), now
        bubble = self._advance(now, dt)
        s = self.s
        shown = self.form != "hidden" or s["drop"].x > 0.02 or s["bl_a"].x > 0.02 or s["comp"].x > 0.02
        if not shown:
            if self._visible:
                self.win.hide()
                self._visible = False
            return 120
        moving = self._moving = any(sp.moving for sp in s.values())
        live = moving or (self.form == "voice") or (s["pill_a"].x > 0.5 and not self.reply)
        idle_step = 0.12 if self.form == "orb" else 0.25        # 待机花球慢慢转、光标闪
        if not live and now - self._t_draw < idle_step and self._key() == self._last_key:
            return 30
        self._draw(now, bubble)
        self._t_draw, self._last_key = now, self._key()
        return 12 if moving else 33

    def _key(self):
        return (self.form, self.text, self.cursor, self.sel, self.focused, self.status, self.reply,
                self._hover, self.cx, self.top)

    # ---- 布局 + 绘制 ----
    def _draw(self, now, bubble):
        S, s, M = self.S, self.s, MARGIN
        half = max(COMP_W if s["comp"].x > 0.01 else 0, s["bl_d"].x if s["bl_a"].x > 0.01 else 0,
                   s["pill_w"].x if s["pill_a"].x > 0.01 else 0, 40) / 2.0 + M
        bottom = max(COMP_H if s["comp"].x > 0.01 else 0, s["bl_d"].x if s["bl_a"].x > 0.01 else 0,
                     s["pill_y"].x + s["pill_h"].x if s["pill_a"].x > 0.01 else 0)
        q = 24                                                  # 尺寸量化，减少缓存失效
        w = int(math.ceil(2 * half * S / q)) * q
        h = int(math.ceil((bottom + 2 * M) * S / q)) * q
        slide = (1.0 - s["drop"].x) * -26 * S
        wx, wy = self.cx - w // 2, int(self.top - M * S + slide + s["bump"].x * S * 0.12)
        back = self._backdrop(wx, wy, w, h, now)
        frame = self.r.render(self._layout(now, bubble, w / 2.0, M * S), back)
        self.window_rect = (wx, wy, w, h)
        self.win.update(frame, wx, wy)
        self.stamps.append(time.perf_counter())
        if not self._visible:
            self.win.show()
            self._visible = True

    def _layout(self, now, bubble, cx, oy):
        """弹簧当前值 → 各形状的像素参数（窗口坐标，cx 水平中心，oy 胶囊 / 花球上沿）。"""
        S, s = self.S, self.s
        rects = {}
        st = {"t": 0.0 if self.reduce_motion else now, "tone": round(s["tone"].x, 2),
              "back_key": self._back_id}
        a = s["comp"].x
        if a > 0.01:
            k = 0.94 + 0.06 * a
            cw, ch = COMP_W * S * k, COMP_H * S * k
            x, y = cx - cw / 2, oy
            blink = 1.0 if self.reduce_motion else max(0.0, min(1.0, 0.5 + 2.2 * math.cos(now * 2 * math.pi / 1.1)))
            st["comp"] = {"x": x, "y": y, "w": cw, "h": ch, "alpha": min(1.0, a), "ring": round(s["ring"].x, 2),
                          "stop": max(0.0, min(1.0, s["stop"].x)), "mic_hover": s["mic_h"].x,
                          "stop_hover": s["stop_h"].x, "text": self.text, "placeholder": self.placeholder,
                          "cursor": self.cursor, "sel": self.sel, "caret": blink * s["ring"].x}
            if self.form == "composer":
                rects["entry"] = (x, y, cw, ch)
                mx = x + cw - (28 + 41 * s["stop"].x) * S
                rects["mic"] = (mx - 18 * S, y, 36 * S, ch)
                if self.working:
                    rects["stop"] = (x + cw - 46 * S, y, 46 * S, ch)
        a = s["pill_a"].x
        if a > 0.01:
            pw, ph = max(20.0, s["pill_w"].x) * S, max(20.0, s["pill_h"].x) * S
            x, y = cx - pw / 2, oy + s["pill_y"].x * S
            btns = []
            if self.reply and self.buttons:
                bx = x + pw - 18 * S
                for name, label, primary in reversed(self.buttons):
                    bw = 76 * S
                    bx -= bw
                    btns.append({"x": bx, "y": y + ph - 46 * S, "w": bw, "h": 32 * S, "label": label,
                                 "primary": primary, "hover": self._hover == name})
                    rects[name] = (bx, y + ph - 46 * S, bw, 32 * S)
                    bx -= 8 * S
            st["pill"] = {"x": x, "y": y, "w": pw, "h": ph, "r": 18 * S if self.reply is None else 20 * S,
                          "morph": s["morph"].x, "melt": round(max(0.0, s["melt"].x), 1), "melt_raw": max(0.0, s["melt"].x),
                          "rot": 0.0 if self.reduce_motion else (now - self._born) * 1.6, "alpha": min(1.0, a),
                          "text": self._shown_text, "text_alpha": max(0.0, min(1.0, s["text_a"].x)),
                          "bubble": bubble and self._shown_text == self.reply,
                          "shimmer": self.working and not self.reply and not self.reduce_motion,
                          "stop": max(0.0, min(1.0, s["pstop"].x)), "stop_hover": s["stop_h"].x, "buttons": btns}
            rects.setdefault("pill", (x, y, pw, ph))
            if self.form == "voice" and not self.reply:
                rects["stop"] = (x + pw - 36 * S, y, 36 * S, ph)
        a = s["bl_a"].x
        if a > 0.01:
            d = s["bl_d"].x * S * (0.72 + 0.28 * a)
            e = s["energy"].x
            rot = 0.0 if self.reduce_motion else now * 0.22
            breathe = 0.0 if self.reduce_motion else 0.012 * math.sin(now * 1.7) + 0.05 * e * abs(math.sin(now * 5.1))
            st["blossom"] = {"cx": cx, "cy": oy + s["bl_d"].x * S / 2, "d": d * (1 + breathe), "rot": rot,
                             "energy": max(0.0, min(1.0, 0.0 + e)) if self.form == "voice" else max(e, 0.55),
                             "alpha": min(1.0, a)}
            rects["blossom" if self.form == "voice" else "orb"] = (cx - d / 2, oy, d, d)
        self._rects = rects
        return st

    # ---- GPU 渲染线程 ----
    def _gpu_main(self):
        try:
            from gl_surface import GLSurface
            S = self.S
            self._gw, self._gh = int((BUBBLE_W + 2 * MARGIN) * S), int(250 * S)
            surf = GLSurface(self.cx - self._gw // 2, self.top - int(MARGIN * S), self._gw, self._gh, self._gl_message)
            self._adopt(surf.hwnd)
            self._gl_static(surf)
        except Exception as e:
            self.gpu_error = e
            self._ready.set()
            return
        sampler = threading.Thread(target=self._sample_loop, name="HudBackdrop", daemon=True)
        sampler.start()
        self._ready.set()
        disp, disp_src, disp_tone = None, None, None
        try:
            while not self._quit.is_set():
                t0 = time.perf_counter()
                surf.pump()
                now = time.monotonic()
                dt, self._t = min(0.05, now - self._t), now
                bubble = self._advance(now, dt)
                s = self.s
                shown = (self.form != "hidden" or s["bl_a"].x > 0.02 or s["comp"].x > 0.02) and self._blur is not None
                if not shown:
                    if surf.visible:
                        surf.show(False)
                    self._visible = False
                    time.sleep(0.02)
                    continue
                # 背景在两次采样之间平滑过渡，后面的窗口滚动时玻璃不会一跳一跳
                blur, tone = self._blur, round(s["tone"].x, 3)
                if disp is None or disp.shape != blur.shape:
                    disp = blur.copy()
                elif disp is not blur and (disp_src is not blur or np.abs(disp - blur).max() > 0.002):
                    disp += (blur - disp) * (1.0 - math.exp(-dt / 0.045))
                    disp_tone = None
                if disp_tone != tone:
                    disp_src, disp_tone = blur, tone
                    body = tint(disp, disp.shape[1], disp.shape[0], tone)
                    surf.texture("tBack", body)
                    self._glyph = np.clip(body.reshape(-1, 3).mean(axis=0) * 0.85 - 0.03, 0, 0.5)
                self._gl_frame(surf, now, bubble)
                surf.present()
                self.stamps.append(time.perf_counter())
                if not surf.visible:
                    surf.show(True)
                    self._visible = True
                if time.perf_counter() - t0 < 0.002:            # 驱动没有等垂直同步（窗口被遮挡等）
                    time.sleep(0.004)
        except Exception as e:
            self.gpu_error = e
        finally:
            surf.destroy()

    def _gl_message(self, msg, wp, lp):
        if msg in (0x0201, 0x0204):                             # WM_LBUTTONDOWN / WM_RBUTTONDOWN
            x, y = lp & 0xFFFF, (lp >> 16) & 0xFFFF
            self._clicked(x - 65536 if x > 32767 else x, y - 65536 if y > 32767 else y, 0 if msg == 0x0201 else 2)
            return True
        return False

    def _gl_static(self, surf):
        th = ((np.arange(512) + 0.5) / 512 - 0.5) * 2 * math.pi
        surf.texture("tRad", ((flower_radius(th) - 0.7) * 2.0)[None, :])
        n = 768
        im = Image.new("L", (n, n), 0)
        ImageDraw.Draw(im).polygon([((p[0] * 1.10 + 1) * n / 2, (p[1] * 1.10 + 1) * n / 2) for p in INNER], fill=255)
        im = im.filter(ImageFilter.GaussianBlur(n * 0.006)).resize((192, 192), Image.LANCZOS)
        surf.texture("tArrow", np.asarray(im, np.float32) / 255.0)
        surf.texture("tIcon", self.r.icon_mask("mic", 21))
        for i, l in enumerate(_LOBES[:5]):
            surf.uniform("uLobe[%d]" % i, 0.60 * math.cos(l), 0.60 * math.sin(l))
        surf.uniform("S", self.S)

    def _gl_frame(self, surf, now, bubble):
        S, s, u = self.S, self.s, surf.uniform
        px = lambda v: v * S
        need = int(math.ceil((s["pill_y"].target + s["pill_h"].target + 2 * MARGIN) * S))
        gh = max(int(250 * S), need)
        slide = (1.0 - s["drop"].x) * -26 + s["bump"].x * 0.12
        wx, wy = self.cx - self._gw // 2, self.top - int(MARGIN * S)
        if (wx, wy, self._gw, gh) != self.window_rect:
            self.window_rect = (wx, wy, self._gw, gh)
            surf.place(wx, wy, self._gw, gh)
        st = self._layout(now, bubble, self._gw / 2.0, (MARGIN + slide) * S)
        x, y = self._ug.cursor_pos()
        self._hover = self._hit(x - wx, y - wy)
        surf.set_click_through(self._hover is None and self._drag is None)

        # 着色区域：上半（胶囊 / 花球）与下半（药丸）两个互不重叠的矩形
        m = (MARGIN - 2) * S
        tops = [(o["x"] - m, o["y"] - m, o["w"] + 2 * m, o["y"] + o["h"] + m) for o in (st.get("comp"),) if o]
        if st.get("blossom"):
            o, r0 = st["blossom"], st["blossom"]["d"] * 0.62 + 8 * S
            tops.append((o["cx"] - r0, o["cy"] - r0, 2 * r0, o["cy"] + r0))
        regions = []
        split = 0.0
        if tops:
            x0, y0 = min(t[0] for t in tops), min(t[1] for t in tops)
            split = max(t[3] for t in tops)
            regions.append((x0, y0, max(t[0] + t[2] for t in tops) - x0, split - y0))
        if st.get("pill"):
            o = st["pill"]
            y1 = o["y"] + o["h"] + m
            if tops and (o["x"] - m < x0 or o["x"] + o["w"] + m > x0 + regions[0][2]):
                x0, x1 = min(x0, o["x"] - m), max(x0 + regions[0][2], o["x"] + o["w"] + m)
                regions[0] = (x0, regions[0][1], x1 - x0, regions[0][3])
            y0 = max(int(split), o["y"] - m)
            if y1 > y0:
                regions.append((o["x"] - m, y0, o["w"] + 2 * m, y1 - y0))
        surf.regions = regions
        rx, ry, rw, rh = self._back_rect
        u("uSize", self._gw, gh)
        u("uBackRect", (wx - rx) / rw, (wy - ry) / rh, self._gw / rw, gh / rh)
        u("uTime", st["t"] % 6000.0)
        u("uTone", st["tone"])
        u("uGlyph", *map(float, self._glyph))
        c, p, b = st.get("comp"), st.get("pill"), st.get("blossom")
        u("uCompA", c["alpha"] if c else 0.0, c["ring"] if c else 0.0, c["stop"] if c else 0.0,
          c["mic_hover"] if c else 0.0)
        if c:
            text = c["text"]
            cy = c["y"] + c["h"] / 2.0
            mic_cx = c["x"] + c["w"] - px(28) - px(41) * c["stop"]
            room = max(1.0, mic_cx - px(24) - c["x"] - px(22))
            shown = text or c["placeholder"]
            m, tw, th = self.r.text_mask(shown, PX_INPUT)
            surf.texture("tInput", m, shown)
            fpx = max(8, int(round(PX_INPUT * S)))
            caret = g.measure_text(text[:c["cursor"]], "ui", fpx) if text else 0.0
            off = max(0.0, min(caret - room + px(3), max(0.0, tw - room + px(3)))) if text else 0.0
            tx = c["x"] + px(22)
            sel = [max(0.0, min(room, g.measure_text(text[:i], "ui", fpx) - off)) for i in c["sel"]] \
                if text and c["sel"] else (0.0, 0.0)
            u("uComp", c["x"], c["y"], c["w"], c["h"])
            u("uCompB", c["stop_hover"], tx + caret - off, c["caret"], 0.0 if text else 1.0)
            u("uInput", round(tx - off), round(cy - th / 2.0), tw, th)
            u("uSel", sel[0], sel[1], 0.0, 0.0)
            u("uRoom", room)
            n = self.r.icon_mask("mic", 21).shape[0]
            u("uIcon", mic_cx - n / 2.0, round(cy - n / 2.0), n, n)
        u("uPillA", p["alpha"] if p else 0.0, p["morph"] if p else 1.0, p["melt_raw"] if p else 0.0, p["rot"] if p else 0.0)
        if p:
            u("uPill", p["x"], p["y"], p["w"], p["h"])
            u("uPillB", p["r"], p["text_alpha"], 1.0 if p["shimmer"] else 0.0, p["stop"])
            u("uPillC", p["stop_hover"], 0.0, 0.0, 0.0)
            wrap = int(px(BUBBLE_W - 36)) if p["bubble"] else None
            m, w, h = self.r.text_mask(p["text"] or " ", PX_BUBBLE if wrap else PX_PILL, max_w=wrap)
            surf.texture("tPill", m, (p["text"], wrap))
            tx, ty = (p["x"] + px(18), p["y"] + px(13)) if wrap else (p["x"] + px(17), p["y"] + (p["h"] - h) / 2.0)
            settled = not self.s["pill_w"].moving
            u("uPillText", round(tx) if settled else tx, round(ty) if settled else ty, w, h)
            for i in range(2):
                bt = p["buttons"][i] if i < len(p["buttons"]) else None
                u("uBtnA[%d]" % i, 1.0 if bt else 0.0, 1.0 if bt and bt["primary"] else 0.0,
                  1.0 if bt and bt["hover"] else 0.0, 0.0)
                if bt:
                    m, w, h = self.r.text_mask(bt["label"], PX_PILL, True)
                    surf.texture("tBtn%d" % i, m, bt["label"])
                    u("uBtn[%d]" % i, bt["x"], bt["y"], bt["w"], bt["h"])
                    u("uBtnT[%d]" % i, round(bt["x"] + (bt["w"] - w) / 2.0), round(bt["y"] + (bt["h"] - h) / 2.0), w, h)
        u("uBlA", b["alpha"] if b else 0.0, b["energy"] if b else 0.0, 0.0, 0.0)
        if b:
            u("uBl", b["cx"], b["cy"], b["d"], b["rot"] % (2 * math.pi))
            for i, l in enumerate(_LOBES[:5]):
                u("uLobe[%d]" % i, 0.60 * math.cos(l + b["rot"]), 0.60 * math.sin(l + b["rot"]))

    def _sample_loop(self):
        """采样 HUD 背后的桌面。截屏会让合成器偶尔错过一拍，所以：形变动画中不采；背景不变时降到 3Hz，变了再提到 20Hz。"""
        S = self.S
        wait = 0.05
        while not self._quit.is_set():
            if self._moving and self._blur is not None and time.monotonic() - self._back_t < 1.0:
                self._quit.wait(0.03)
                continue
            if self.form != "hidden" and (self.excluded or not self._visible):
                before = self._blur
                h = max(self.window_rect[3], int(250 * S))
                self._sample((self.cx - self._gw // 2 - int(40 * S), self.top - int((MARGIN + 30) * S),
                              self._gw + int(80 * S), h + int(60 * S)), time.monotonic())
                wait = 0.05 if self._blur is not before else min(0.33, wait * 1.5)
            self._quit.wait(wait)

    def _backdrop(self, x, y, w, h, now):
        """返回窗口矩形对应的模糊背景。采样区固定且比窗口大，窗口移动 / 变形时只裁剪不重截。"""
        S = self.S
        rw, rh = int((BUBBLE_W + 2 * MARGIN + 60) * S), int(330 * S)
        region = (self.cx - rw // 2, self.top - int(60 * S), rw, rh)
        if h > rh - int(60 * S):
            region = (region[0], region[1], rw, h + int(120 * S))
        stale = self._blur is None or region != self._back_rect
        # 不能排除自己时只在首次显示前采样（再截会拍到自己）；拖动中也先不重截
        if (stale and self._drag is None) or (now - self._back_t > (0.45 if self._moving else 0.12) and self.excluded):
            if self.excluded or not self._visible or stale:
                self._sample(region, now)
        tone = round(self.s["tone"].x, 1)
        if self._back_tone != tone:
            self._back_tone = tone
            self._back = tint(self._blur, self._back_rect[2], self._back_rect[3], tone)
            self._back_id += 1
        rx, ry, _, _ = self._back_rect
        x0, y0 = x - rx, y - ry
        H, W = self._back.shape[:2]
        if x0 >= 0 and y0 >= 0 and x0 + w <= W and y0 + h <= H:
            return self._back[y0:y0 + h, x0:x0 + w]
        yi = np.clip(np.arange(y0, y0 + h), 0, H - 1)
        xi = np.clip(np.arange(x0, x0 + w), 0, W - 1)
        return self._back[yi][:, xi]

    def _sample(self, region, now):
        x, y, w, h = region
        try:
            if self._sct is None:
                from capture import _new_sct
                self._sct = _new_sct()          # mss 句柄不能跨线程，首次采样时在本线程建
            raw = self._sct.grab({"left": x, "top": y, "width": w, "height": h})
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception:
            img = Image.new("RGB", (w, h), (70, 74, 96))
        self._back_t = now
        small = np.asarray(img.resize((48, 24), Image.BOX), np.int16)
        if region == self._back_rect and self._back_small is not None and np.abs(small - self._back_small).max() < 3:
            return
        first = self._blur is None
        blur = blur_small(img, self.S)
        self._back_small, self._back_rect = small, region
        self._blur, self._back_tone = blur, None
        core = small[3:12, 12:36] if self.form in ("composer", "voice") else small[3:9, 20:28]
        lum = float((core @ np.array([0.30, 0.59, 0.11])).mean()) / 255.0
        tone = self.s["tone"]
        if lum > 0.62:
            tone.target = 1.0
        elif lum < 0.52 or first:                               # 中间留滞回区，避免来回闪
            tone.target = 0.0
        if first:
            tone.snap(tone.target)

    # ---- 鼠标 ----
    def _hit(self, x, y):
        for name in ("allow", "deny", "stop", "mic", "blossom", "orb", "entry", "pill"):
            r = self._rects.get(name)
            if r and r[0] <= x <= r[0] + r[2] and r[1] <= y <= r[1] + r[3]:
                return name
        return None

    def _moved(self, x, y):
        self._hover = self._hit(x, y)

    def _left(self):
        self._hover = None

    def _clicked(self, x, y, button):
        name = self._hit(x, y)
        if name is None:
            return
        if button == 0 and name in ("entry", "orb", "blossom", "pill"):
            pt = self._ug.cursor_pos()
            self._drag = (pt, self.cx, self.top, name)
            if name == "entry":
                self.on_click("entry", 0)
            return                                              # 其余等松手：没拖动才算点击
        self.on_click(name, button)

    def _follow_drag(self):
        if self._drag is None:
            return
        (x0, y0), cx0, top0, name = self._drag
        x, y = self._ug.cursor_pos()
        far = abs(x - x0) + abs(y - y0) > 6 * self.S
        if self._ug.left_button_down():
            if far or (self.cx, self.top) != (cx0, top0):
                self.cx, self.top = cx0 + x - x0, max(int(4 * self.S), top0 + y - y0)
            return
        self._drag = None
        if (self.cx, self.top) == (cx0, top0) and name != "entry":
            self.on_click(name, 0)

    def caret_index(self, screen_x):
        """屏幕 x → 输入文字的光标下标。"""
        r = self._rects.get("entry")
        if not r:
            return len(self.text)
        x = screen_x - self.window_rect[0] - r[0] - 22 * self.S
        fpx = int(round(PX_INPUT * self.S))
        widths = [g.measure_text(self.text[:i], "ui", fpx) for i in range(len(self.text) + 1)]
        return min(range(len(widths)), key=lambda i: abs(widths[i] - x))

    def entry_rect(self):
        """输入文字区的屏幕矩形（隐藏输入框放这里，输入法候选窗才会出现在正确位置）。"""
        S = self.S
        return (int(self.cx - COMP_W * S / 2 + 22 * S), int(self.top + 12 * S),
                int((COMP_W - 100) * S), int(30 * S))

    def destroy(self):
        self._quit.set()
        self._thread.join(timeout=2.0)
        if self.win is not None:
            self.win.destroy()
