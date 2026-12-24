# -*- coding: utf-8 -*-
"""glassui —— v0.13 UI 重设计的渲染基础层（纯 PIL，无 Tk 依赖）。

本模块提供：
  - 双主题调色板 PALETTES（light / dark）
  - 中英混排文本引擎：Segoe UI + Microsoft YaHei 回退、CJK 逐字折行、标点避头
  - 4x 超采样圆角/圆环/渐变/图标
  - 胶囊玻璃面、按钮、开关、输入框、下拉、滚动条等预渲染控件
全部函数只吃/吐像素尺寸（物理 px），DPI 缩放由调用方（ui.py）负责。
"""
import math
import os
import re

from PIL import Image, ImageDraw, ImageFont

WINDIR = os.environ.get("WINDIR", r"C:\Windows")
FONTDIR = os.path.join(WINDIR, "Fonts")

# ------------------------------------------------------------------ palettes
LIGHT = {
    "key": "#010203",
    "bg": "#FBFCFE",
    "card": "#FFFFFF",
    "capsule": "#FCFDFF",
    "capsule_border": "#DEE5F2",
    "capsule_glint": "#FFFFFF",
    "focus_ring": "#C4D5FF",
    "listen_ring": "#3566F0",
    "panel": "#FFFFFF",
    "panel_border": "#E3E9F4",
    "header_line": "#EDF1F8",
    "text": "#0F172A",
    "sub": "#5B6779",
    "mute": "#94A0B4",
    "line": "#E4EAF4",
    "accent": "#3566F0",
    "accent_d": "#2550D8",
    "accent_soft": "#EAF0FF",
    "accent_soft_border": "#CFDDFF",
    "hover": "#EFF3FA",
    "field": "#F7F9FD",
    "field_border": "#DCE4F1",
    "user_a": "#4474FF",
    "user_b": "#2A56E6",
    "user_text": "#FFFFFF",
    "ai_bg": "#F0F5FF",
    "ai_border": "#DBE6FB",
    "ai_text": "#0F172A",
    "ai_model_text": "#49566C",
    "activity_bg": "#F7F9FE",
    "activity_border": "#E6ECF7",
    "cmd_text": "#2C384C",
    "ok": "#158A56",
    "ok_bg": "#E7F6EE",
    "err": "#C62828",
    "err_bg": "#FDECEC",
    "err_border": "#F7D6D6",
    "notice_text": "#7C8799",
    "usage_text": "#9AA6B8",
    "chip_bg": "#F2F6FC",
    "chip_border": "#DDE5F2",
    "chip_text": "#43506A",
    "scroll_thumb": "#C7D1E3",
    "ghost_hover": "#F1F4FA",
    "sidebar": "#F5F7FC",
    "sidebar_border": "#E7ECF5",
    "switch_on": "#3566F0",
    "switch_off": "#D2DAE7",
    "switch_knob": "#FFFFFF",
    "popup": "#FFFFFF",
    "popup_border": "#DCE4F1",
    "sel_bg": "#EAF0FF",
    "sel_text": "#2550D8",
    "ok_bubble_bg": "#E9F7F0",
    "ok_bubble_border": "#CFEEDD",
    "ok_bubble_text": "#0F6B43",
    "end_bg": "#EAF0FF",
    "end_border": "#D3E0FF",
    "end_text": "#2A55DF",
    "white": "#FFFFFF",
    "stop_bg": "#FFF1F1",
    "stop_border": "#F6D3D3",
    "stop_text": "#C62828",
}

DARK = {
    "key": "#010203",
    "bg": "#1C2542",
    "card": "#141B33",
    "capsule": "#1B2545",
    "capsule_border": "#32416B",
    "capsule_glint": "#5B6FA6",
    "focus_ring": "#31477F",
    "listen_ring": "#6E9BFF",
    "panel": "#141C36",
    "panel_border": "#2C3A61",
    "header_line": "#243156",
    "text": "#F2F5FF",
    "sub": "#B4C0DD",
    "mute": "#7E8BAE",
    "line": "#2A375A",
    "accent": "#5B8CFF",
    "accent_d": "#7CA3FF",
    "accent_soft": "#23325E",
    "accent_soft_border": "#3B5292",
    "hover": "#202D52",
    "field": "#101830",
    "field_border": "#2E3D67",
    "user_a": "#4F80FF",
    "user_b": "#3566F0",
    "user_text": "#FFFFFF",
    "ai_bg": "#1D2B52",
    "ai_border": "#30467F",
    "ai_text": "#EAF0FF",
    "ai_model_text": "#AAB9D8",
    "activity_bg": "#111A32",
    "activity_border": "#27355C",
    "cmd_text": "#D3DDF5",
    "ok": "#4BD08B",
    "ok_bg": "#143128",
    "err": "#FF7A7A",
    "err_bg": "#3A1D24",
    "err_border": "#5B2A34",
    "notice_text": "#8E9DBE",
    "usage_text": "#6E7C9F",
    "chip_bg": "#1E2A4F",
    "chip_border": "#34446F",
    "chip_text": "#BCC8E6",
    "scroll_thumb": "#3F4E78",
    "ghost_hover": "#212E54",
    "sidebar": "#101830",
    "sidebar_border": "#243156",
    "switch_on": "#4F80FF",
    "switch_off": "#2B385C",
    "switch_knob": "#F4F7FF",
    "popup": "#17203C",
    "popup_border": "#32416B",
    "sel_bg": "#22315C",
    "sel_text": "#8FB0FF",
    "ok_bubble_bg": "#15342A",
    "ok_bubble_border": "#255643",
    "ok_bubble_text": "#7FE3B4",
    "end_bg": "#22315C",
    "end_border": "#3A4F8F",
    "end_text": "#9DB8FF",
    "white": "#FFFFFF",
    "stop_bg": "#3A1D24",
    "stop_border": "#5B2A34",
    "stop_text": "#FF9A9A",
}

PALETTES = {"light": LIGHT, "dark": DARK}


def get_palette(name):
    return PALETTES.get(str(name or "light").strip().lower(), LIGHT)


# ------------------------------------------------------------------ color utils
def hex_rgb(hx):
    hx = str(hx or "#000000").lstrip("#")
    if len(hx) == 3:
        hx = "".join(ch * 2 for ch in hx)
    return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))


def rgba(c, a=255):
    if isinstance(c, str):
        return hex_rgb(c) + (int(a),)
    if len(c) == 4:
        return (int(c[0]), int(c[1]), int(c[2]), int(c[3]))
    return (int(c[0]), int(c[1]), int(c[2]), int(a))


def mix(c1, c2, t):
    a = hex_rgb(c1) if isinstance(c1, str) else c1[:3]
    b = hex_rgb(c2) if isinstance(c2, str) else c2[:3]
    t = 0.0 if t < 0 else (1.0 if t > 1 else float(t))
    return (
        int(round(a[0] + (b[0] - a[0]) * t)),
        int(round(a[1] + (b[1] - a[1]) * t)),
        int(round(a[2] + (b[2] - a[2]) * t)),
    )


def lighten(c, t):
    return mix(c, "#FFFFFF", t)


def darken(c, t):
    return mix(c, "#000000", t)


# ------------------------------------------------------------------ fonts / text
_FONT_FILES = {
    ("ui", False): "segoeui.ttf",
    ("ui", True): "segoeuib.ttf",
    ("mono", False): "consola.ttf",
    ("mono", True): "consolab.ttf",
}
_CJK_FILES = {False: "msyh.ttc", True: "msyhbd.ttc"}
_font_cache = {}

# CJK / 全角标点（逐字可断行，走 YaHei 回退字体）
CJK_RE = re.compile(
    "[\u1100-\u11FF\u2E80-\u9FFF\uAC00-\uD7AF\uF900-\uFAFF\uFE30-\uFE4F"
    "\uFF00-\uFFEF\u3000-\u303F]"
)
_NO_LINE_START = set("，。！？、；：）》」』】〉…—,.!?;:)]}")


def _load_font_file(name, px):
    path = os.path.join(FONTDIR, name)
    try:
        return ImageFont.truetype(path, max(1, int(px)))
    except Exception:
        try:
            return ImageFont.load_default(max(1, int(px)))
        except Exception:
            return ImageFont.load_default()


def font_pair(kind, px, bold=False):
    """返回 (latin_font, cjk_font)；同一 (kind, px, bold) 缓存。"""
    key = (kind, int(round(px)), bool(bold))
    hit = _font_cache.get(key)
    if hit is not None:
        return hit
    latin = _load_font_file(_FONT_FILES.get((kind, bool(bold)), "segoeui.ttf"), key[1])
    cjk = _load_font_file(_CJK_FILES[bool(bold)], key[1])
    _font_cache[key] = (latin, cjk)
    return latin, cjk


def _runs(text, kind, px, bold):
    """按脚本切成 run：[(text, font)]，同类连续字符合并以保证 kerning。"""
    latin, cjk = font_pair(kind, px, bold)
    out = []
    buf = ""
    cur_cjk = None
    for ch in text:
        is_cjk = bool(CJK_RE.match(ch))
        if cur_cjk is None:
            cur_cjk = is_cjk
        if is_cjk != cur_cjk:
            if buf:
                out.append((buf, cjk if cur_cjk else latin))
            buf = ""
            cur_cjk = is_cjk
        buf += ch
    if buf:
        out.append((buf, cjk if cur_cjk else latin))
    return out


def measure_text(text, kind="ui", px=16, bold=False):
    if not text:
        return 0.0
    return sum(f.getlength(s) for s, f in _runs(str(text), kind, px, bold))


def line_height(px, kind="ui"):
    return int(round(px * (1.44 if kind == "ui" else 1.46)))


def fit_text(text, max_w, kind="ui", px=16, bold=False):
    """超宽截断加省略号。"""
    text = str(text or "")
    if measure_text(text, kind, px, bold) <= max_w:
        return text
    ell = "…"
    ew = measure_text(ell, kind, px, bold)
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if measure_text(text[:mid], kind, px, bold) + ew <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + ell


def _tokens(para):
    toks = []
    buf = ""
    for ch in para:
        if CJK_RE.match(ch) or ch == " ":
            if buf:
                toks.append(buf)
                buf = ""
            toks.append(ch)
        else:
            buf += ch
    if buf:
        toks.append(buf)
    return toks


def wrap_text(text, max_w, kind="ui", px=16, bold=False):
    """折行：CJK 逐字、拉丁按词；行首避头标点回挂到上一行。返回行列表。"""
    max_w = max(8.0, float(max_w))
    lines = []
    for para in str(text if text is not None else "").split("\n"):
        if para == "":
            lines.append("")
            continue
        cur = ""
        for tk in _tokens(para):
            if tk == " ":
                if cur and measure_text(cur + " ", kind, px, bold) <= max_w:
                    cur += " "
                elif cur:
                    lines.append(cur.rstrip())
                    cur = ""
                continue
            if measure_text(cur + tk, kind, px, bold) <= max_w or not cur:
                if not cur and measure_text(tk, kind, px, bold) > max_w and len(tk) > 1:
                    # 超长词逐字符拆
                    piece = ""
                    for ch in tk:
                        if not piece or measure_text(piece + ch, kind, px, bold) <= max_w:
                            piece += ch
                        else:
                            lines.append(piece)
                            piece = ch
                    cur = piece
                else:
                    cur += tk
                continue
            # 放不下：需换行
            if len(tk) == 1 and tk in _NO_LINE_START and lines:
                lines[-1] = lines[-1] + tk
                continue
            if tk in _NO_LINE_START:
                cur += tk
                lines.append(cur)
                cur = ""
                continue
            lines.append(cur.rstrip())
            cur = "" if tk == " " else tk
        lines.append(cur.rstrip())
    return lines


def draw_text(draw, x, y, text, kind="ui", px=16, bold=False, fill="#000000", anchor="la"):
    """在 (x, y) 画一行混排文本；y 为行顶，anchor 仅支持 'la'（左顶）/ 'ma'（中顶）/ 'ra'（右顶）。"""
    text = str(text or "")
    if not text:
        return
    runs = _runs(text, kind, px, bold)
    total = sum(f.getlength(s) for s, f in runs)
    if anchor == "ma":
        x = x - total / 2.0
    elif anchor == "ra":
        x = x - total
    latin, cjk = font_pair(kind, px, bold)
    asc = max(latin.getmetrics()[0], cjk.getmetrics()[0])
    base = y + asc
    cx = x
    for s, f in runs:
        try:
            draw.text((cx, base), s, font=f, fill=fill, anchor="ls")
        except Exception:
            draw.text((cx, base), s, font=f, fill=fill)
        cx += f.getlength(s)


def draw_paragraph(draw, x, y, text, max_w, kind="ui", px=16, bold=False,
                   fill="#000000", align="left", line_gap=0):
    """折行并绘制段落；返回占用高度（px）。"""
    lines = wrap_text(text, max_w, kind, px, bold)
    lh = line_height(px, kind) + int(line_gap)
    cy = y
    for ln in lines:
        if ln:
            ax = x
            if align == "center":
                ax = x + max_w / 2.0
            elif align == "right":
                ax = x + max_w
            an = {"left": "la", "center": "ma", "right": "ra"}.get(align, "la")
            draw_text(draw, ax, cy, ln, kind, px, bold, fill, an)
        cy += lh
    return cy - y


def paragraph_height(text, max_w, kind="ui", px=16, bold=False, line_gap=0):
    lines = wrap_text(text, max_w, kind, px, bold)
    return len(lines) * (line_height(px, kind) + int(line_gap))


# ------------------------------------------------------------------ shapes
def _ss_canvas(w, h, ss=4):
    return Image.new("RGBA", (int(w) * ss, int(h) * ss), (0, 0, 0, 0)), ss


def rrect_rgba(w, h, radius, fill=None, outline=None, ow=1, ss=4):
    im, k = _ss_canvas(w, h, ss)
    d = ImageDraw.Draw(im)
    d.rounded_rectangle(
        (0, 0, int(w) * k - 1, int(h) * k - 1), radius=max(0, int(radius) * k),
        fill=rgba(fill) if fill is not None else None,
        outline=rgba(outline) if outline is not None else None,
        width=max(1, int(round(ow * k))),
    )
    return im.resize((int(w), int(h)), Image.LANCZOS)


def circle_rgba(d, fill=None, outline=None, ow=1, ss=4):
    im, k = _ss_canvas(d, d, ss)
    dr = ImageDraw.Draw(im)
    dr.ellipse((0, 0, int(d) * k - 1, int(d) * k - 1),
               fill=rgba(fill) if fill is not None else None,
               outline=rgba(outline) if outline is not None else None,
               width=max(1, int(round(ow * k))))
    return im.resize((int(d), int(d)), Image.LANCZOS)


def gradient_rgba(w, h, c0, c1, horizontal=False, radius=None, ss_mask=4):
    """两色线性渐变（可选圆角裁切）→ RGBA。"""
    import numpy as np
    w, h = int(w), int(h)
    a = np.array(hex_rgb(c0) if isinstance(c0, str) else c0[:3], dtype=np.float32)
    b = np.array(hex_rgb(c1) if isinstance(c1, str) else c1[:3], dtype=np.float32)
    if horizontal:
        t = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :, None]
        arr = a[None, None, :] + (b - a)[None, None, :] * t
        arr = np.repeat(arr, h, axis=0)
    else:
        t = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None, None]
        arr = a[None, None, :] + (b - a)[None, None, :] * t
        arr = np.repeat(arr, w, axis=1)
    rgb = np.clip(arr + 0.5, 0, 255).astype(np.uint8)
    im = Image.fromarray(rgb, "RGB").convert("RGBA")
    if radius is not None:
        mask = rrect_rgba(w, h, radius, fill=(255, 255, 255, 255), ss=ss_mask).split()[3]
        im.putalpha(mask)
    return im


def key_flatten(im):
    """RGBA → 键色窗专用 RGB：覆盖率 >=0.5 取原色，否则精确 KEY（杜绝抗锯齿暗边）。"""
    import numpy as np
    arr = np.asarray(im.convert("RGBA"))
    a = arr[..., 3]
    out = np.empty(arr.shape[:2] + (3,), dtype=np.uint8)
    out[...] = np.array(hex_rgb("#010203"), dtype=np.uint8)
    sel = a >= 128
    out[sel] = arr[..., :3][sel]
    return Image.fromarray(out, "RGB")


def flatten_on(im, bg):
    """RGBA 合成到纯色底（hex 或 rgb）→ RGB；底色是透明色键 KEY 时做硬切（避免抗锯齿暗边）。"""
    if im.mode != "RGBA":
        return im.convert("RGB")
    if isinstance(bg, str) and bg.lstrip("#").lower() == "010203":
        return key_flatten(im)
    base = Image.new("RGBA", im.size, rgba(bg))
    base.alpha_composite(im)
    return base.convert("RGB")


def mask_round(w, h, r, ss=4):
    m, k = _ss_canvas(w, h, ss)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, int(w) * k - 1, int(h) * k - 1), radius=int(r) * k,
                                        fill=(255, 255, 255, 255))
    return m.resize((int(w), int(h)), Image.LANCZOS).split()[3]


def rounded_fill(w, h, r, fill, outline=None, ow=1, bg=None, ss=4):
    """圆角实底面板 → RGB（bg 给定时贴在 bg 上，否则透明区落到 KEY）。"""
    im = rrect_rgba(w, h, r, fill=fill, outline=outline, ow=ow, ss=ss)
    if bg is not None:
        return flatten_on(im, bg)
    return flatten_on(im, "#010203")


def _ring_mask(w, h, r, thick, ss=4):
    """圆角矩形环 mask（外圆角 r，环宽 thick）。"""
    m, k = _ss_canvas(w, h, ss)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle((0, 0, int(w) * k - 1, int(h) * k - 1), radius=int(r) * k,
                        outline=(255, 255, 255, 255), width=max(1, int(round(thick * k))))
    return m.resize((int(w), int(h)), Image.LANCZOS).split()[3]


def ring_rounded(w, h, r, thick, color, bg=None):
    """圆角描边环 → RGB（透明处为 bg 或 KEY）。"""
    mask = _ring_mask(w, h, r, thick)
    base = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    col = Image.new("RGBA", (w, h), rgba(color))
    base.paste(col, (0, 0), mask)
    return flatten_on(base, bg if bg is not None else "#010203")


# ------------------------------------------------------------------ icons
def _icon_canvas(size, ss=4):
    k = ss
    im = Image.new("RGBA", (int(size) * k, int(size) * k), (0, 0, 0, 0))
    return im, ImageDraw.Draw(im), k


def icon(name, size, color, bold=False):
    """线性图标（4x 超采样）→ RGBA。坐标用 0..1 归一化。"""
    size = max(6, int(round(size)))
    ss = 4
    im, dr, k = _icon_canvas(size, ss)
    s = size * k
    c = rgba(color)
    w = max(2, int(round(s * (0.092 if bold else 0.08))))

    def p(x, y):
        return (x * s, y * s)

    def L(pts, width=None):
        dr.line([p(x, y) for x, y in pts], fill=c, width=width or w, joint="curve")
        # 端点圆帽
        r = (width or w) / 2.0
        for x, y in (pts[0], pts[-1]):
            dr.ellipse((x * s - r, y * s - r, x * s + r, y * s + r), fill=c)

    def arc(box, a0, a1, width=None):
        dr.arc((box[0] * s, box[1] * s, box[2] * s, box[3] * s), a0, a1, fill=c, width=width or w)

    def ell(box, fill=None, outline=None, width=None):
        dr.ellipse((box[0] * s, box[1] * s, box[2] * s, box[3] * s),
                   fill=(rgba(fill) if fill else None), outline=(rgba(outline) if outline else None),
                   width=width or w)

    def poly(pts, fill=None):
        dr.polygon([p(x, y) for x, y in pts], fill=rgba(fill) if fill else c)

    if name == "arrow_up":
        L([(0.5, 0.78), (0.5, 0.24)])
        L([(0.28, 0.46), (0.5, 0.24), (0.72, 0.46)])
    elif name == "arrow_down":
        L([(0.5, 0.22), (0.5, 0.76)])
        L([(0.28, 0.54), (0.5, 0.76), (0.72, 0.54)])
    elif name == "square":
        dr.rounded_rectangle((0.28 * s, 0.28 * s, 0.72 * s, 0.72 * s), radius=0.08 * s, fill=c)
    elif name == "mic":
        dr.rounded_rectangle((0.40 * s, 0.14 * s, 0.60 * s, 0.55 * s), radius=0.10 * s, fill=c)
        arc((0.28, 0.28, 0.72, 0.66), 0, 180, max(2, int(w * 0.9)))
        L([(0.5, 0.68), (0.5, 0.84)], max(2, int(w * 0.9)))
        L([(0.36, 0.85), (0.64, 0.85)], max(2, int(w * 0.9)))
    elif name == "waveform":
        for i, hgt in enumerate((0.26, 0.52, 0.78, 0.52, 0.30)):
            x = 0.18 + i * 0.16
            L([(x, 0.5 - hgt / 2), (x, 0.5 + hgt / 2)], max(2, int(w * 1.1)))
    elif name == "chevron_down":
        L([(0.26, 0.38), (0.5, 0.64), (0.74, 0.38)])
    elif name == "chevron_up":
        L([(0.26, 0.62), (0.5, 0.36), (0.74, 0.62)])
    elif name == "chevron_right":
        L([(0.38, 0.24), (0.64, 0.5), (0.38, 0.76)])
    elif name == "gear":
        ell((0.20, 0.20, 0.80, 0.80), outline=c)
        ell((0.40, 0.40, 0.60, 0.60), outline=c)
        for i in range(8):
            a = math.pi / 4 * i
            x1, y1 = 0.5 + math.cos(a) * 0.31, 0.5 + math.sin(a) * 0.31
            x2, y2 = 0.5 + math.cos(a) * 0.42, 0.5 + math.sin(a) * 0.42
            L([(x1, y1), (x2, y2)], w)
    elif name == "close":
        L([(0.26, 0.26), (0.74, 0.74)])
        L([(0.74, 0.26), (0.26, 0.74)])
    elif name == "check":
        L([(0.22, 0.52), (0.42, 0.72), (0.78, 0.30)])
    elif name == "x":
        L([(0.26, 0.26), (0.74, 0.74)])
        L([(0.74, 0.26), (0.26, 0.74)])
    elif name == "sparkles":
        L([(0.44, 0.16), (0.50, 0.36), (0.70, 0.42), (0.50, 0.48), (0.44, 0.68),
           (0.38, 0.48), (0.18, 0.42), (0.38, 0.36), (0.44, 0.16)], max(2, int(w * 0.8)))
        L([(0.76, 0.56), (0.79, 0.68), (0.90, 0.72), (0.79, 0.76), (0.76, 0.88),
           (0.73, 0.76), (0.62, 0.72), (0.73, 0.68), (0.76, 0.56)], max(2, int(w * 0.7)))
    elif name == "terminal":
        L([(0.16, 0.28), (0.42, 0.52), (0.16, 0.76)])
        L([(0.50, 0.76), (0.84, 0.76)])
    elif name == "info":
        ell((0.10, 0.10, 0.90, 0.90), outline=c)
        L([(0.5, 0.44), (0.5, 0.68)])
        ell((0.455, 0.27, 0.545, 0.36), fill=c, outline=None)
    elif name == "alert":
        L([(0.5, 0.14), (0.9, 0.82), (0.1, 0.82), (0.5, 0.14)])
        L([(0.5, 0.40), (0.5, 0.60)])
        ell((0.455, 0.68, 0.545, 0.77), fill=c, outline=None)
    elif name == "trash":
        L([(0.18, 0.28), (0.82, 0.28)])
        L([(0.30, 0.28), (0.34, 0.84), (0.66, 0.84), (0.70, 0.28)])
        L([(0.40, 0.18), (0.60, 0.18)])
        L([(0.44, 0.42), (0.44, 0.70)])
        L([(0.56, 0.42), (0.56, 0.70)])
    elif name == "plus":
        L([(0.5, 0.22), (0.5, 0.78)])
        L([(0.22, 0.5), (0.78, 0.5)])
    elif name == "minus":
        L([(0.22, 0.5), (0.78, 0.5)])
    elif name == "monitor":
        dr.rounded_rectangle((0.12 * s, 0.18 * s, 0.88 * s, 0.70 * s), radius=0.07 * s, outline=c, width=w)
        L([(0.5, 0.70), (0.5, 0.82)])
        L([(0.32, 0.84), (0.68, 0.84)])
    elif name == "speaker":
        poly([(0.14, 0.40), (0.32, 0.40), (0.54, 0.22), (0.54, 0.78), (0.32, 0.60), (0.14, 0.60)])
        arc((0.50, 0.32, 0.86, 0.68), -50, 50, max(2, int(w * 0.85)))
        arc((0.56, 0.20, 1.02, 0.80), -48, 48, max(2, int(w * 0.8)))
    elif name == "globe":
        ell((0.12, 0.12, 0.88, 0.88), outline=c)
        dr.ellipse((0.32 * s, 0.12 * s, 0.68 * s, 0.88 * s), outline=c, width=max(2, int(w * 0.8)))
        L([(0.14, 0.5), (0.86, 0.5)])
    elif name == "palette":
        ell((0.12, 0.14, 0.88, 0.86), outline=c)
        ell((0.32, 0.34, 0.42, 0.44), fill=c, outline=None)
        ell((0.52, 0.28, 0.62, 0.38), fill=c, outline=None)
        ell((0.66, 0.44, 0.76, 0.54), fill=c, outline=None)
        ell((0.46, 0.60, 0.56, 0.70), fill=c, outline=None)
    elif name == "sliders":
        for i, (y, kx) in enumerate(((0.28, 0.62), (0.5, 0.38), (0.72, 0.56))):
            L([(0.14, y), (0.86, y)], max(2, int(w * 0.85)))
            ell((kx - 0.07, y - 0.07, kx + 0.07, y + 0.07), fill=c, outline=None)
    elif name == "chat":
        dr.rounded_rectangle((0.12 * s, 0.16 * s, 0.88 * s, 0.72 * s), radius=0.16 * s, outline=c, width=w)
        L([(0.32, 0.72), (0.26, 0.88), (0.50, 0.72)])
    elif name == "bolt":
        poly([(0.54, 0.10), (0.22, 0.56), (0.46, 0.56), (0.40, 0.90), (0.78, 0.42), (0.52, 0.42)])
    elif name == "clock":
        ell((0.12, 0.12, 0.88, 0.88), outline=c)
        L([(0.5, 0.30), (0.5, 0.52), (0.66, 0.62)])
    elif name == "refresh":
        arc((0.16, 0.16, 0.84, 0.84), 40, 330)
        L([(0.72, 0.14), (0.82, 0.36), (0.60, 0.40)])
    elif name == "sun":
        ell((0.32, 0.32, 0.68, 0.68), outline=c)
        for i in range(8):
            a = math.pi / 4 * i
            L([(0.5 + math.cos(a) * 0.30, 0.5 + math.sin(a) * 0.30),
               (0.5 + math.cos(a) * 0.42, 0.5 + math.sin(a) * 0.42)], max(2, int(w * 0.85)))
    elif name == "moon":
        arc((0.16, 0.16, 0.84, 0.84), 70, 290, max(2, int(w * 1.15)))
    elif name == "cpu":
        dr.rounded_rectangle((0.24 * s, 0.24 * s, 0.76 * s, 0.76 * s), radius=0.1 * s, outline=c, width=w)
        dr.rounded_rectangle((0.40 * s, 0.40 * s, 0.60 * s, 0.60 * s), radius=0.04 * s, fill=c)
        for t in (0.34, 0.5, 0.66):
            L([(t, 0.10), (t, 0.24)], max(2, int(w * 0.8)))
            L([(t, 0.76), (t, 0.90)], max(2, int(w * 0.8)))
            L([(0.10, t), (0.24, t)], max(2, int(w * 0.8)))
            L([(0.76, t), (0.90, t)], max(2, int(w * 0.8)))
    elif name == "broadcast":
        ell((0.40, 0.40, 0.60, 0.60), fill=c, outline=None)
        arc((0.22, 0.22, 0.78, 0.78), -50, 50)
        arc((0.22, 0.22, 0.78, 0.78), 130, 230)
        arc((0.08, 0.08, 0.92, 0.92), -45, 45)
        arc((0.08, 0.08, 0.92, 0.92), 135, 225)
    elif name == "wand":
        L([(0.18, 0.82), (0.68, 0.32)])
        L([(0.60, 0.22), (0.64, 0.32), (0.74, 0.36), (0.64, 0.40), (0.60, 0.50),
           (0.56, 0.40), (0.46, 0.36), (0.56, 0.32), (0.60, 0.22)])
    elif name == "circle":
        ell((0.22, 0.22, 0.78, 0.78), fill=c, outline=None)
    elif name == "dot":
        ell((0.36, 0.36, 0.64, 0.64), fill=c, outline=None)
    elif name == "search":
        ell((0.16, 0.16, 0.68, 0.68), outline=c)
        L([(0.62, 0.62), (0.86, 0.86)])
    elif name == "folder":
        L([(0.14, 0.28), (0.42, 0.28), (0.50, 0.38), (0.86, 0.38), (0.86, 0.78), (0.14, 0.78), (0.14, 0.28)])
    else:
        ell((0.28, 0.28, 0.72, 0.72), fill=c, outline=None)
    return im.resize((size, size), Image.LANCZOS)


def icon_on(name, size, color, bg, bold=False):
    """图标贴到底色上（Tk canvas 用，避免 RGBA 与键色混出脏边）。"""
    return flatten_on(icon(name, size, color, bold), bg)


def spinner_frames(size, color, bg, n=8, width_ratio=0.11):
    """SpinningBlossom 风格加载环：8 帧旋转圆弧（渐隐尾迹）。"""
    size = max(10, int(round(size)))
    frames = []
    for i in range(n):
        ss = 4
        s = size * ss
        im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        dr = ImageDraw.Draw(im)
        pad = int(s * 0.12)
        w = max(2, int(s * width_ratio))
        start = (360.0 / n) * i
        # 尾迹：3 段圆弧叠加（alpha 递增）
        for j in range(3):
            a0 = start + j * 26
            dr.arc((pad, pad, s - pad, s - pad), a0, a0 + 58, fill=rgba(color, 70 + j * 70), width=w)
        frames.append(flatten_on(im.resize((size, size), Image.LANCZOS), bg))
    return frames


def waveform_frames(size, color, hover_bg, bg, n=6, active=True):
    """GlassMicrophoneWaveform：按钮内 5 根竖条动画帧（聆听中）。"""
    size = max(12, int(round(size)))
    frames = []
    for i in range(n):
        frames.append(_wave_frame(size, color, hover_bg, bg, i / float(max(1, n)), active))
    return frames


def _wave_frame(size, color, hover_bg, bg, t, active=True):
    ss = 4
    s = size * ss
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    if hover_bg:
        dr.ellipse((ss, ss, s - ss - 1, s - ss - 1), fill=rgba(hover_bg))
    col = rgba(color)
    bars = 5
    bw = max(2, int(s * 0.075))
    gap = s * 0.115
    total = (bars - 1) * gap
    for k in range(bars):
        ph = math.sin(2 * math.pi * (t + k * 0.18))
        hgt = s * (0.22 + 0.26 * (0.5 + 0.5 * ph))
        cx = s / 2.0 - total / 2.0 + k * gap
        dr.rounded_rectangle((cx - bw / 2.0, s / 2.0 - hgt / 2.0, cx + bw / 2.0, s / 2.0 + hgt / 2.0),
                             radius=bw / 2.0, fill=col)
    return flatten_on(im.resize((size, size), Image.LANCZOS), bg)


# ------------------------------------------------------------------ widgets
def capsule_image(w, h, r, pal, state="normal", pulse=0.0):
    """胶囊玻璃面 → RGB（圆角外为 KEY）。

    state: normal / focus（ComposerFocusRing）/ listening（VoicePillReveal 聆听环，pulse 0..1）
    浅色：白玻璃 + 顶部高光细线 + 1px 冷灰描边；深色：深海军蓝玻璃 + 顶部冷光。
    """
    w, h = int(w), int(h)
    base = rounded_fill(w, h, r, pal["capsule"], outline=pal["capsule_border"], ow=1, ss=2)
    # 顶部内高光（圆角内缩一段）
    glint = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glint)
    inset = max(1, int(round(r * 0.9)))
    try:
        gd.line((inset, 1, w - inset, 1), fill=rgba(pal["capsule_glint"], 150), width=1)
    except Exception:
        pass
    base = Image.alpha_composite(base.convert("RGBA"), glint).convert("RGB")
    if state == "focus":
        ring = ring_rounded(w, h, r, max(2, int(round(h * 0.035))), pal["focus_ring"], bg=pal["capsule"])
        mask = ring_mask_keep(w, h, r, max(2, int(round(h * 0.035))))
        base.paste(ring, (0, 0), mask)
    elif state == "listening":
        col = mix(pal["listen_ring"], pal["focus_ring"], max(0.0, min(1.0, 1.0 - pulse)))
        thick = max(2, int(round(h * 0.04)))
        ring = ring_rounded(w, h, r, thick, col, bg=pal["capsule"])
        mask = ring_mask_keep(w, h, r, thick)
        base.paste(ring, (0, 0), mask)
    return base


def ring_mask_keep(w, h, r, thick):
    """只保留环形区域的 mask（用于把环贴回胶囊）。"""
    from PIL import ImageChops
    outer = mask_round(w, h, r)
    inner = mask_round(w, h, max(0, r - thick))
    # 内缩环形：构造中心内缩的圆角矩形 mask
    inset = int(thick)
    w2, h2 = max(1, w - 2 * inset), max(1, h - 2 * inset)
    inner2 = Image.new("L", (w, h), 0)
    inner2.paste(mask_round(w2, h2, max(0, r - inset)), (inset, inset))
    return ImageChops.subtract(outer, inner2)


def pill_button_image(w, h, pal, style="accent", hover=False, bg=None, r=None):
    """通用胶囊按钮底图（确认/设置/停止/思考 chip）。style: accent|ghost|danger|chip|soft。"""
    w, h = int(w), int(h)
    rr = h // 2 if r is None else int(r)
    bgc = bg if bg is not None else pal["panel"]
    if style == "accent":
        c0 = pal["accent_d"] if hover else pal["accent"]
        c1 = darken(c0, 0.10)
        im = gradient_rgba(w, h, lighten(c0, 0.08), c1, radius=rr)
        im = Image.alpha_composite(im, _stroke_layer(w, h, rr, rgba(pal["accent_d"], 120)))
        return flatten_on(im, "#010203" if bg is None else bgc)
    if style == "ghost":
        fill = pal["ghost_hover"] if hover else pal["panel"]
        return rounded_fill(w, h, rr, fill, outline=pal["line"], ow=1, bg=bgc)
    if style == "danger":
        fill = mix(pal["stop_bg"], pal["stop_border"], 0.35 if hover else 0.0)
        return rounded_fill(w, h, rr, fill, outline=pal["stop_border"], ow=1, bg=bgc)
    if style == "soft":
        fill = pal["accent_soft"]
        return rounded_fill(w, h, rr, fill, outline=pal["accent_soft_border"], ow=1, bg=bgc)
    if style == "chip":
        fill = pal["hover"] if hover else pal["chip_bg"]
        return rounded_fill(w, h, rr, fill, outline=pal["chip_border"], ow=1, bg=bgc)
    return rounded_fill(w, h, rr, pal["panel"], outline=pal["line"], ow=1, bg=bgc)


def _stroke_layer(w, h, r, col, ow=1):
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    mask = ring_mask_keep(w, h, r, max(1, int(ow)))
    col_im = Image.new("RGBA", (w, h), col)
    im.paste(col_im, (0, 0), mask)
    return im


def field_image(w, h, r, pal, focus=False, bg=None, placeholder=False):
    """输入框圆角底（设置窗/下拉）。"""
    bgc = pal["panel"] if bg is None else bg
    line = pal["accent"] if focus else pal["field_border"]
    fill = pal["field"]
    return rounded_fill(w, h, r, fill, outline=line, ow=1 if not focus else 2, bg=bgc)


def switch_image(w, h, pal, on, t=1.0, bg=None):
    """开关：轨道+圆钮，t=0(off)..1(on) 可动画。返回 RGB。"""
    w, h = int(w), int(h)
    bgc = bg if bg is not None else pal["panel"]
    t = max(0.0, min(1.0, float(t)))
    ss = 4
    W, H = w * ss, h * ss
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    off_c = hex_rgb(pal["switch_off"])
    on_c = hex_rgb(pal["switch_on"])
    track = tuple(int(round(off_c[i] + (on_c[i] - off_c[i]) * t)) for i in range(3))
    dr.rounded_rectangle((0, 0, W - 1, H - 1), radius=H // 2, fill=track + (255,))
    pad = int(H * 0.12)
    kd = H - 2 * pad
    kx = pad + (W - 2 * pad - kd) * t
    # 轻微底影
    dr.ellipse((kx, pad + ss, kx + kd, pad + kd + ss), fill=(0, 0, 0, 34))
    dr.ellipse((kx, pad, kx + kd, pad + kd), fill=rgba(pal["switch_knob"]))
    return flatten_on(im.resize((w, h), Image.LANCZOS), bgc)


def toggle_on_image(w, h, pal, on, bg=None):
    return switch_image(w, h, pal, on, 1.0 if on else 0.0, bg=bg)


def dots_pattern_fill(im, bg):
    return flatten_on(im, bg)


def ellipsis_mid(text, max_w, kind="ui", px=16, bold=False):
    """保留头尾的中间省略（用于路径/URL）。"""
    text = str(text or "")
    if measure_text(text, kind, px, bold) <= max_w:
        return text
    ell = "…"
    ew = measure_text(ell, kind, px, bold)
    budget = max_w - ew
    if budget <= 0:
        return ell
    # 取头部 60% + 尾部 40%
    lo, hi = 0, len(text)
    head_n = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        if measure_text(text[:mid], kind, px, bold) <= budget * 0.6:
            head_n = mid
            lo = mid + 1
        else:
            hi = mid - 1
    tail_n = 0
    lo, hi = 0, len(text)
    while lo <= hi:
        mid = (lo + hi) // 2
        if measure_text(text[len(text) - mid:], kind, px, bold) <= budget * 0.4:
            tail_n = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return text[:head_n] + ell + (text[len(text) - tail_n:] if tail_n > 0 else "")
