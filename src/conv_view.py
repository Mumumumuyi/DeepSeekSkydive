# -*- coding: utf-8 -*-
"""ConversationView —— 展开卡内部的对话流：布局、块渲染（PIL）与滚动/入场动画状态。

只做数据 + 像素，不碰 Tk：ui.py 负责把返回的图像贴进 canvas、做裁剪遮罩与滚动条。
"""
import time

from PIL import Image, ImageDraw

import dsl
import glassui as g
import motion as om

ENTRY_ANIM_S = 0.5          # 入场动画时长（弹簧收敛窗口，之后视作静止）
STREAM_SCROLL_HZ = 60.0


class ConversationView:
    def __init__(self, pal, S, width, height, avatar_rgba=None, hero_rgba=None):
        self.pal = pal
        self.S = float(S)
        self.W = int(width)
        self.H = int(height)
        self.bg = pal["panel"]
        self.avatar = avatar_rgba
        self.hero = hero_rgba
        self.blocks = []
        self._next_id = 1
        self._cache = {}
        self._layout = []
        self.total_h = 0.0
        self.max_scroll = 0.0
        self.scroll = 0.0
        self.scroll_target = 0.0
        self.auto_follow = True
        self._empty_cache = None
        self.chip_rects = []          # [(x0, y0, x1, y1, text)] view-local
        self._layout_dirty = True

    # ------------------------------------------------------------ scale helpers
    def L(self, v):
        return max(1, int(round(float(v) * self.S)))

    def f(self, pt):
        return max(6, int(round(float(pt) * self.S)))

    # ------------------------------------------------------------ data mutate
    def _new_id(self):
        i = self._next_id
        self._next_id += 1
        return i

    def _add(self, btype, **kw):
        now = time.time()
        b = {"id": self._new_id(), "type": btype, "t": kw.pop("t", now), "t0": now}
        b.update(kw)
        # 只有本来就在底部跟随（auto_follow=True）时才继续跟随；
        # 用户上翻历史时（scroll_by 置 False）新事件不抢滚动位置。
        self.blocks.append(b)
        self._layout_dirty = True
        self._empty_cache = None
        return b

    def _invalidate(self, b):
        self._cache.pop(b["id"], None)
        self._layout_dirty = True

    def append(self, kind, text):
        """把一条 UI 事件并入对话流。返回受影响的 block（无可见变化返回 None）。"""
        kind = str(kind or "")
        text = str(text if text is not None else "")
        last = self.blocks[-1] if self.blocks else None
        if kind in ("user", "user_voice"):
            return self._add("user", kind=kind, text=text)
        if kind == "cmd":
            if last is not None and last["type"] == "activity":
                last["items"].append({"cmd": text, "res": None, "t": time.time()})
                last["t0"] = time.time() - ENTRY_ANIM_S  # 更新不重播整卡入场
                self._invalidate(last)
                return last
            return self._add("activity", items=[{"cmd": text, "res": None, "t": time.time()}])
        if kind in ("ok", "err"):
            if (last is not None and last["type"] == "activity" and last["items"]
                    and last["items"][-1].get("res") is None):
                last["items"][-1]["res"] = (kind, text)
                last["t0"] = time.time() - ENTRY_ANIM_S
                self._invalidate(last)
                return last
            if kind == "err":
                return self._add("notice", kind="err", text=text)
            return self._add("notice", kind="sys", text=text)
        if kind == "model":
            _cmds, texts = dsl.parse_response(text)
            prose = "\n".join(t for t in texts if t and t.strip())
            if not prose.strip():
                return None
            return self._add("ai", kind="model", text=prose.strip())
        if kind == "final":
            return self._add("ai", kind="final", text=text)
        if kind == "sys":
            if text.startswith("结束"):
                return self._add("end", text=text)
            return self._add("notice", kind="sys", text=text)
        if kind == "usage":
            return self._add("usage", text=text)
        return self._add("notice", kind="err" if kind == "err" else "sys", text=text)

    def clear(self):
        self.blocks = []
        self._cache = {}
        self._layout = []
        self.total_h = 0.0
        self.max_scroll = 0.0
        self.scroll = 0.0
        self.scroll_target = 0.0
        self.auto_follow = True
        self._layout_dirty = True
        self._empty_cache = None

    def set_palette(self, pal):
        self.pal = pal
        self.bg = pal["panel"]
        self._cache = {}
        self._empty_cache = None
        self._layout_dirty = True

    def set_avatar(self, avatar_rgba):
        self.avatar = avatar_rgba
        self._cache = {}
        self._layout_dirty = True

    def set_hero(self, hero_rgba):
        self.hero = hero_rgba
        self._empty_cache = None

    # ------------------------------------------------------------ block renderers
    def _rr(self, w, h, r, fill, outline=None, ow=1):
        return g.rrect_rgba(w, h, r, fill=fill, outline=outline, ow=ow)

    def _render_user(self, b):
        P = self.pal
        W = self.W
        px = self.f(13.6)
        lh = g.line_height(px)
        px_s = self.f(10.4)
        lh_s = g.line_height(px_s)
        padx, pady = self.L(14), self.L(9)
        max_bw = int(W * 0.78)
        inner = max(2 * padx, max_bw - 2 * padx)
        lines = g.wrap_text(b.get("text") or "", inner, "ui", px)
        tw = max([g.measure_text(l, "ui", px) for l in lines] or [0.0])
        bw = int(min(max_bw, max(self.L(44), tw + 2 * padx)))
        voice = b.get("kind") == "user_voice"
        vrow = (lh_s + self.L(2)) if voice else 0
        bh = pady * 2 + len(lines) * lh + vrow
        img = Image.new("RGBA", (W, bh), (0, 0, 0, 0))
        bx = W - bw
        img.alpha_composite(g.gradient_rgba(bw, bh, P["user_a"], P["user_b"], radius=self.L(16)), (bx, 0))
        dr = ImageDraw.Draw(img)
        cy = pady
        if voice:
            ic = g.icon("mic", self.L(11), P["user_text"])
            try:
                ic.putalpha(ic.split()[3].point(lambda a: int(a * 0.86)))
            except Exception:
                pass
            img.alpha_composite(ic, (bx + padx, cy + max(0, (lh_s - ic.height) // 2)))
            g.draw_text(dr, bx + padx + ic.width + self.L(4), cy, "语音输入", "ui", px_s, False,
                        P["user_text"])
            cy += vrow
        for ln in lines:
            g.draw_text(dr, bx + padx, cy, ln, "ui", px, False, P["user_text"])
            cy += lh
        return img

    def _render_ai(self, b):
        P = self.pal
        W = self.W
        final = b.get("kind") == "final"
        px = self.f(13.6 if final else 12.7)
        lh = g.line_height(px)
        dpx, dpy = self.L(13), self.L(9)
        av = self.avatar
        av_d = av.height if av is not None else self.L(24)
        gap = self.L(8)
        bx = av_d + gap
        max_bw = int((W - bx) * 0.95)
        inner = max(2 * dpx, max_bw - 2 * dpx)
        lines = g.wrap_text(b.get("text") or "", inner, "ui", px)
        tw = max([g.measure_text(l, "ui", px) for l in lines] or [0.0])
        bw = int(min(max_bw, max(self.L(46), tw + 2 * dpx)))
        bh = dpy * 2 + len(lines) * lh
        h = max(bh, av_d)
        img = Image.new("RGBA", (W, h), (0, 0, 0, 0))
        if av is not None:
            ay = max(0, (bh - av_d) // 2) if bh <= self.L(58) else 0
            img.alpha_composite(av, (0, ay))
        img.alpha_composite(self._rr(bw, bh, self.L(16), P["ai_bg"], P["ai_border"], 1), (bx, 0))
        dr = ImageDraw.Draw(img)
        color = P["ai_text"] if final else P["ai_model_text"]
        cy = dpy
        for ln in lines:
            g.draw_text(dr, bx + dpx, cy, ln, "ui", px, False, color)
            cy += lh
        return img

    def _render_activity(self, b):
        P = self.pal
        W = self.W
        L = self.L
        f = self.f
        pad = L(12)
        icon_d = L(16)
        px_lab = f(10.8)
        lh_lab = g.line_height(px_lab)
        hdr_h = max(icon_d, lh_lab)
        px_cmd = f(12.0)
        lh_cmd = g.line_height(px_cmd)
        px_res = f(11.2)
        lh_res = g.line_height(px_res)
        res_icon = L(12)
        card_max = int(W * 0.88)
        text_x_off = L(14)
        wrap_w = max(L(80), card_max - 2 * pad - text_x_off)

        items = b.get("items") or []
        rows = []
        nat_w = 0.0
        for it in items:
            raw = str(it.get("cmd") or "")
            parsed = dsl.parse_command(raw)
            cmd = dsl.describe(parsed) if parsed is not None else raw
            clines = g.wrap_text(cmd, wrap_w, "ui", px_cmd)
            cw = max([g.measure_text(l, "ui", px_cmd) for l in clines] or [0.0]) + text_x_off
            nat_w = max(nat_w, cw + 2 * pad)
            res = it.get("res")
            rlines, rkind, rmsg = [], "", ""
            if res and res[0] == "ok":
                rkind = "ok"            # 成功只打勾；坐标换算等细节留在会话日志里
            elif res:
                rkind, rmsg = res[0], str(res[1] or "")
                rlines = g.wrap_text(rmsg, max(L(40), wrap_w - res_icon - L(5)), "ui", px_res)
                rw = res_icon + L(5) + max([g.measure_text(l, "ui", px_res) for l in rlines] or [0.0])
                nat_w = max(nat_w, rw + text_x_off + 2 * pad)
            rows.append({"clines": clines, "rkind": rkind, "rlines": rlines,
                         "h": len(clines) * lh_cmd + ((L(3) + max(res_icon, len(rlines) * lh_res)) if rlines else 0)})

        lab = "操作"
        cnt = ("· %d 项" % len(items)) if len(items) > 1 else ""
        lab_w = icon_d + L(6) + g.measure_text(lab, "ui", px_lab, True)
        if cnt:
            lab_w += L(5) + g.measure_text(cnt, "ui", f(10.4))
        tstr = time.strftime("%H:%M", time.localtime(b.get("t") or time.time()))
        time_w = g.measure_text(tstr, "mono", f(9.8))
        nat_w = max(nat_w, lab_w + time_w + L(18) + 2 * pad)
        card_w = int(max(L(196), min(card_max, nat_w)))

        gap_items = L(14)
        items_h = sum(r["h"] for r in rows) + max(0, len(rows) - 1) * gap_items
        total_h = pad + hdr_h + (L(8) if rows else 0) + items_h + pad

        img = Image.new("RGBA", (card_w, total_h), (0, 0, 0, 0))
        img.alpha_composite(self._rr(card_w, total_h, L(14), P["activity_bg"], P["activity_border"], 1))
        dr = ImageDraw.Draw(img)
        # header
        y = pad
        circ = g.circle_rgba(icon_d, fill=P["accent_soft"])
        img.alpha_composite(circ, (pad, y))
        ic = g.icon("terminal", int(icon_d * 0.62), P["accent"], bold=True)
        img.alpha_composite(ic, (pad + (icon_d - ic.width) // 2, y + (icon_d - ic.height) // 2))
        ty = y + (hdr_h - lh_lab) // 2
        g.draw_text(dr, pad + icon_d + L(6), ty, lab, "ui", px_lab, True, P["sub"])
        lx = pad + icon_d + L(6) + g.measure_text(lab, "ui", px_lab, True) + L(5)
        if cnt:
            g.draw_text(dr, lx, ty + L(1), cnt, "ui", f(10.4), False, P["mute"])
        g.draw_text(dr, card_w - pad, ty + L(1), tstr, "mono", f(9.8), False, P["mute"], anchor="ra")
        y += hdr_h + L(8)

        for i, r in enumerate(rows):
            if i > 0:
                ly = y - gap_items // 2
                dr.line((pad, ly, card_w - pad, ly), fill=g.rgba(P["line"]), width=max(1, L(0.6)))
            # 前缀图标 = 状态：执行中 › / 成功 ✓ / 失败 ✕
            nm, col = {"ok": ("check", P["ok"]), "err": ("x", P["err"])}.get(
                r["rkind"], ("chevron_right", P["accent"]))
            chev = g.icon(nm, L(9), col, bold=True)
            c_y = y + max(0, (lh_cmd - chev.height) // 2)
            img.alpha_composite(chev, (pad, c_y))
            cy = y
            for ln in r["clines"]:
                g.draw_text(dr, pad + text_x_off, cy, ln, "ui", px_cmd, False, P["cmd_text"])
                cy += lh_cmd
            if r["rlines"]:
                ry = cy + L(3)
                rcy = ry
                for ln in r["rlines"]:
                    g.draw_text(dr, pad + text_x_off, rcy, ln, "ui", px_res, False, col)
                    rcy += lh_res
            y += r["h"] + (gap_items if i < len(rows) - 1 else 0)
        return img

    def _render_notice(self, b):
        P = self.pal
        W = self.W
        L = self.L
        f = self.f
        kind = b.get("kind") or "sys"
        text = str(b.get("text") or "")
        if kind == "err":
            padx, pady = L(11), L(8)
            px = f(11.8)
            lh = g.line_height(px)
            icon_d = L(13)
            gap = L(7)
            max_w = int(W * 0.92)
            lines = g.wrap_text(text, max(L(60), max_w - 2 * padx - icon_d - gap), "ui", px)
            tw = max([g.measure_text(l, "ui", px) for l in lines] or [0.0])
            bw = int(min(max_w, tw + 2 * padx + icon_d + gap))
            h = max(len(lines) * lh, icon_d) + 2 * pady
            img = Image.new("RGBA", (W, h), (0, 0, 0, 0))
            img.alpha_composite(self._rr(bw, h, L(12), P["err_bg"], P["err_border"], 1))
            ic = g.icon("alert", icon_d, P["err"], bold=True)
            img.alpha_composite(ic, (padx, (h - icon_d) // 2))
            dr = ImageDraw.Draw(img)
            cy = pady
            for ln in lines:
                g.draw_text(dr, padx + icon_d + gap, cy, ln, "ui", px, False, P["err"])
                cy += lh
            return img
        # sys notice：无气泡，左侧 info 图标 + 次级文字
        padx = L(2)
        icon_d = L(12)
        gap = L(6)
        px = f(11.5)
        lh = g.line_height(px)
        lines = g.wrap_text(text, max(L(60), W - 2 * padx - icon_d - gap), "ui", px)
        h = max(len(lines) * lh, icon_d)
        img = Image.new("RGBA", (W, h), (0, 0, 0, 0))
        ic = g.icon("info", icon_d, P["mute"])
        img.alpha_composite(ic, (padx, max(0, (lh - icon_d) // 2)))
        dr = ImageDraw.Draw(img)
        cy = 0
        for ln in lines:
            g.draw_text(dr, padx + icon_d + gap, cy, ln, "ui", px, False, P["notice_text"])
            cy += lh
        return img

    def _render_end(self, b):
        P = self.pal
        W = self.W
        L = self.L
        f = self.f
        px = f(11.2)
        lh = g.line_height(px)
        icon_d = L(12)
        gap = L(5)
        padx, pady = L(14), L(6)
        text = g.fit_text(str(b.get("text") or ""), int(W * 0.8), "ui", px, True)
        tw = g.measure_text(text, "ui", px, True) + icon_d + gap
        w = int(tw + 2 * padx)
        h = lh + 2 * pady
        img = Image.new("RGBA", (W, h), (0, 0, 0, 0))
        x0 = max(0, (W - w) // 2)
        img.alpha_composite(self._rr(w, h, h // 2, P["end_bg"], P["end_border"], 1), (x0, 0))
        ic = g.icon("check", icon_d, P["end_text"], bold=True)
        img.alpha_composite(ic, (x0 + padx, pady + max(0, (lh - icon_d) // 2)))
        dr = ImageDraw.Draw(img)
        g.draw_text(dr, x0 + padx + icon_d + gap, pady, text, "ui", px, True, P["end_text"])
        return img

    def _render_usage(self, b):
        P = self.pal
        W = self.W
        px = self.f(9.8)
        lh = g.line_height(px, "mono")
        text = g.fit_text(str(b.get("text") or ""), W, "mono", px)
        img = Image.new("RGBA", (W, lh), (0, 0, 0, 0))
        dr = ImageDraw.Draw(img)
        g.draw_text(dr, W, 0, text, "mono", px, False, P["usage_text"], anchor="ra")
        return img

    def block_rgba(self, b):
        hit = self._cache.get(b["id"])
        if hit is not None:
            return hit
        t = b["type"]
        if t == "user":
            im = self._render_user(b)
        elif t == "ai":
            im = self._render_ai(b)
        elif t == "activity":
            im = self._render_activity(b)
        elif t == "notice":
            im = self._render_notice(b)
        elif t == "end":
            im = self._render_end(b)
        else:
            im = self._render_usage(b)
        self._cache[b["id"]] = im
        return im

    def block_height(self, b):
        return self.block_rgba(b).height

    def block_image(self, b, alpha=1.0):
        """贴底色后的 RGB 块图（alpha<1 用于入场淡入）。"""
        rgba = self.block_rgba(b)
        if alpha >= 0.999:
            return g.flatten_on(rgba, self.bg)
        try:
            r2 = rgba.copy()
            r2.putalpha(rgba.split()[3].point(lambda v: int(v * alpha)))
            return g.flatten_on(r2, self.bg)
        except Exception:
            return g.flatten_on(rgba, self.bg)

    # ------------------------------------------------------------ layout
    def _gap_between(self, a, b):
        L = self.L
        if b["type"] == "user":
            return L(14)
        if a["type"] == "end" or b["type"] == "end":
            return L(12)
        if b["type"] == "usage" or a["type"] == "usage":
            return L(6)
        if a["type"] == "activity" and b["type"] == "activity":
            return L(8)
        return L(10)

    def layout(self):
        """返回 [(block, y, h)]；y 为内容坐标（0=顶部）。"""
        if not self._layout_dirty:
            return self._layout
        y = 0.0
        out = []
        prev = None
        for b in self.blocks:
            h = self.block_height(b)
            if prev is not None:
                y += self._gap_between(prev, b)
            out.append((b, y, h))
            y += h
            prev = b
        self._layout = out
        self.total_h = y
        self.max_scroll = max(0.0, self.total_h - self.H)
        self.scroll = max(0.0, min(self.max_scroll, self.scroll))
        self.scroll_target = max(0.0, min(self.max_scroll, self.scroll_target))
        self._layout_dirty = False
        if self.auto_follow:
            self.scroll_target = self.max_scroll
        return out

    # ------------------------------------------------------------ animation
    def anim_state(self, b, now):
        """(竖向偏移 px, 淡入 alpha, 是否仍在动)。"""
        t = now - float(b.get("t0") or 0.0)
        if t >= ENTRY_ANIM_S:
            return 0.0, 1.0, False
        if t < 0:
            t = 0.0
        sp = om.spring_of("pill_landing")
        p = sp(t)
        off = (1.0 - p) * self.L(9)
        a = min(1.0, t / 0.16)
        a = a * a * (3.0 - 2.0 * a)
        return off, a, True

    def needs_frame(self, now):
        if abs(self.scroll - self.scroll_target) > 0.25:
            return True
        for b in self.blocks[-6:]:
            if now - float(b.get("t0") or 0.0) < ENTRY_ANIM_S:
                return True
        return False

    def step(self, now, dt):
        self.layout()
        if self.auto_follow:
            self.scroll_target = self.max_scroll
        target = max(0.0, min(self.max_scroll, self.scroll_target))
        if abs(target - self.scroll) < 0.35:
            self.scroll = target
        else:
            k = min(1.0, max(0.0, dt) * 16.0)
            self.scroll += (target - self.scroll) * k
        return self.needs_frame(now)

    def scroll_by(self, dy):
        self.layout()
        self.auto_follow = False
        self.scroll_target = max(0.0, min(self.max_scroll, self.scroll_target + float(dy)))
        if self.scroll_target >= self.max_scroll - 0.5:
            self.auto_follow = True
            self.scroll_target = self.max_scroll

    def scroll_to_bottom(self):
        self.layout()
        self.auto_follow = True
        self.scroll_target = self.max_scroll

    def thumb(self):
        """滚动条滑块（相对视口）：返回 (y, h) 或 None。"""
        self.layout()
        if self.max_scroll <= 1.0:
            return None
        track = float(self.H)
        th = max(self.L(26), track * (track / max(track + self.max_scroll, 1.0)))
        th = min(th, track)
        y = (self.scroll / max(self.max_scroll, 1.0)) * (track - th) if self.max_scroll > 0 else 0.0
        return y, th

    # ------------------------------------------------------------ empty hero
    def render_empty(self):
        """空状态：Blossom hero + 标题 + 副标题 + 建议 chips。返回 (RGB image, chip_rects)。"""
        if self._empty_cache is not None and self._empty_cache[1] == self.chip_rects:
            return self._empty_cache[0], self.chip_rects
        P = self.pal
        W, H = self.W, self.H
        L = self.L
        f = self.f
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dr = ImageDraw.Draw(img)
        cy = int(H * 0.12)
        hero = self.hero
        if hero is not None:
            hx = (W - hero.width) // 2
            img.alpha_composite(hero, (hx, cy))
            cy += hero.height
        else:
            cy += L(8)
        px_t = f(16.5)
        g.draw_text(dr, W // 2, cy + L(4), "需要我做什么？", "ui", px_t, True, P["text"], anchor="ma")
        cy += L(4) + g.line_height(px_t) + L(6)
        px_s = f(11.8)
        sub = "说一句话或输入指令，我会实时看屏幕并操作"
        lines = g.wrap_text(sub, int(W * 0.86), "ui", px_s)
        for ln in lines:
            g.draw_text(dr, W // 2, cy, ln, "ui", px_s, False, P["sub"], anchor="ma")
            cy += g.line_height(px_s)
        cy += L(16)

        chips = ["总结当前屏幕", "打开记事本写一句话", "帮我点击屏幕上的按钮"]
        px_c = f(12.0)
        ch_h = g.line_height(px_c) + L(14)
        padx = L(14)
        gap = L(8)
        rects = []
        # 逐行排布（居中）
        widths = [int(g.measure_text(t, "ui", px_c) + 2 * padx) for t in chips]
        rows, cur, cw = [], [], 0
        max_row_w = int(W * 0.94)
        for t, w in zip(chips, widths):
            if cur and cw + gap + w > max_row_w:
                rows.append(cur)
                cur, cw = [], 0
            cur.append((t, w))
            cw += (gap if len(cur) > 1 else 0) + w
        if cur:
            rows.append(cur)
        for row in rows:
            rw = sum(w for _, w in row) + gap * (len(row) - 1)
            x = (W - rw) // 2
            for t, w in row:
                im = self._rr(w, ch_h, ch_h // 2, P["chip_bg"], P["chip_border"], 1)
                img.alpha_composite(im, (x, cy))
                dr = ImageDraw.Draw(img)
                g.draw_text(dr, x + w // 2, cy + (ch_h - g.line_height(px_c)) // 2, t, "ui", px_c,
                            False, P["chip_text"], anchor="ma")
                rects.append((x, cy, x + w, cy + ch_h, t))
                x += w + gap
            cy += ch_h + gap
        rgb = g.flatten_on(img, self.bg)
        self.chip_rects = rects
        self._empty_cache = (rgb, list(rects))
        return rgb, rects

    def chip_at(self, x, y):
        """视口局部坐标命中的建议 chip 文本；没有返回 None。"""
        for (x0, y0, x1, y1, t) in self.chip_rects:
            if x0 <= x <= x1 and y0 <= y <= y1:
                return t
        return None
