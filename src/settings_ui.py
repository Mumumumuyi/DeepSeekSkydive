# -*- coding: utf-8 -*-
"""设置窗口 + 玻璃下拉（v0.14 重设计）。

全部控件自绘（PIL 预渲染 + canvas 图元 + Tk 透明窗），不使用系统原生控件外观。
"""
import time
import tkinter as tk

from PIL import Image, ImageDraw, ImageTk

import glassui as g
from glass_hud import flower_image

KEY = "#010203"


# ------------------------------------------------------------------ helpers
def _icon_text_button(w, h, pal, label="", style="accent", hover=False, icon=None,
                      px=20, bg=None, text_color=None, r=None, bold=True, icon_left=True,
                      icon_color=None, icon_size=None):
    """带图标+文字的胶囊/圆角按钮 → RGB（贴 bg 底色）。"""
    if bg is None:
        bg = pal["panel"] if style != "chip" else pal["panel"]
    base = g.pill_button_image(w, h, pal, style=style, hover=hover, bg=bg, r=r).convert("RGBA")
    if text_color is None:
        text_color = {"accent": "#FFFFFF", "ghost": pal["text"], "danger": pal["stop_text"],
                      "soft": pal["accent"], "chip": pal["chip_text"]}.get(style, pal["text"])
    tw = g.measure_text(label, "ui", px, bold) if label else 0.0
    ic_d = 0
    gap = 0
    if icon:
        ic_d = int(icon_size if icon_size else round(px * 1.18))
        if label:
            gap = max(3, int(round(px * 0.36)))
    total = tw + (ic_d + gap if icon else 0)
    x = (int(w) - total) / 2.0
    lh = g.line_height(px)
    ty = (int(h) - lh) // 2
    if icon:
        col = icon_color or text_color
        ic = g.icon(icon, ic_d, col, bold=bold)
        base.alpha_composite(ic, (int(round(x)), (int(h) - ic_d) // 2))
        x += ic_d + gap
    if label:
        dr = ImageDraw.Draw(base)
        g.draw_text(dr, x, ty, label, "ui", px, bold, text_color)
    return base.convert("RGB")


def make_header_button(w, h, pal, label, style="ghost", hover=False, icon=None, px=20, bg=None):
    return _icon_text_button(w, h, pal, label, style=style, hover=hover, icon=icon, px=px, bg=bg)


# ------------------------------------------------------------------ dropdown
class GlassDropdown:
    """自绘玻璃下拉菜单：全屏 1% 透明遮罩捕获外部点击，菜单为 key-color 透明窗。"""

    def __init__(self, app, parent, x_root, y_root, width, items, current, on_select):
        self.app = app
        self.pal = app.pal
        self.S = app.S
        self.L = app._L
        self.fp = app._fp
        self.parent = parent
        self.items = [(str(lab), val) for lab, val in items]
        self.current = current
        self.on_select = on_select
        self.closed = False
        self.hover = -1

        L = self.L
        self.pad = L(5)
        self.row_h = L(34)
        self.w = int(width)
        self.h = len(self.items) * self.row_h + 2 * self.pad
        self.px = self.fp(12.5)
        self.px_label = self.fp(10.0)

        sw = parent.winfo_screenwidth()
        sh = parent.winfo_screenheight()
        x = int(x_root)
        y = int(y_root)
        if x + self.w > sw - 8:
            x = max(8, sw - 8 - self.w)
        if y + self.h > sh - 8:
            y = max(8, int(y_root) - self.h - L(40))
        self.x, self.y = x, y

        # 全屏遮罩（点外部关闭）
        self.overlay = tk.Toplevel(parent)
        self.overlay.overrideredirect(True)
        self.overlay.configure(bg="#000000")
        try:
            self.overlay.attributes("-alpha", 0.01)
            self.overlay.attributes("-topmost", True)
        except Exception:
            pass
        self.overlay.geometry("%dx%d+0+0" % (sw, sh))
        self.overlay.bind("<Button-1>", lambda e: self.close())
        self.overlay.bind("<Escape>", lambda e: self.close())

        self.win = tk.Toplevel(parent)
        self.win.overrideredirect(True)
        self.win.configure(bg=KEY)
        try:
            self.win.attributes("-transparentcolor", KEY)
            self.win.attributes("-topmost", True)
        except Exception:
            pass
        self.win.geometry("%dx%d+%d+%d" % (self.w, self.h, x, y))
        self.cv = tk.Canvas(self.win, width=self.w, height=self.h, bg=KEY, highlightthickness=0, bd=0)
        self.cv.pack()
        self._ph = ImageTk.PhotoImage(self._render())
        self.cv.image = self._ph
        self.cv.create_image(0, 0, anchor="nw", image=self._ph)
        self.cv.bind("<Motion>", self._on_motion)
        self.cv.bind("<Button-1>", self._on_click)
        self.cv.bind("<Leave>", self._on_leave)
        self.win.bind("<Escape>", lambda e: self.close())
        try:
            self.win.lift()
            self.overlay.lower(self.win)
        except Exception:
            pass
        try:
            self.overlay.focus_force()
        except Exception:
            pass
        app._open_dropdown = self
        # 打开微动效：自上方 6px 滑落 + 淡入（reduce_motion 时直接落位）
        if not getattr(app, "reduce_motion", False):
            try:
                self._anim_y0 = y - L(6)
                self.win.attributes("-alpha", 0.35)
                self.win.geometry("%dx%d+%d+%d" % (self.w, self.h, x, self._anim_y0))
                steps = 5

                def _step(i=0):
                    if self.closed:
                        return
                    t = (i + 1) / float(steps)
                    t = 1.0 - (1.0 - t) ** 3
                    yy = int(round(self._anim_y0 + (y - self._anim_y0) * t))
                    try:
                        self.win.geometry("%dx%d+%d+%d" % (self.w, self.h, x, yy))
                        self.win.attributes("-alpha", 0.35 + 0.65 * t)
                    except Exception:
                        return
                    if i + 1 < steps:
                        self.win.after(16, lambda: _step(i + 1))

                self.win.after(1, _step)
            except Exception:
                pass

    def _render(self):
        pal = self.pal
        L = self.L
        w, h = self.w, self.h
        img = g.rounded_fill(w, h, L(12), pal["popup"], pal["popup_border"], ow=1, bg=KEY).convert("RGBA")
        pad = self.pad
        row_h = self.row_h
        px = self.px
        lh = g.line_height(px)
        sel_i = -1
        for i, (_lab, val) in enumerate(self.items):
            if val == self.current and type(val) == type(self.current):
                sel_i = i
        if sel_i < 0:
            for i, (_lab, val) in enumerate(self.items):
                if str(val) == str(self.current):
                    sel_i = i
                    break
        for i, (lab, _val) in enumerate(self.items):
            ry = pad + i * row_h
            hovered = i == self.hover
            selected = i == sel_i
            if hovered or selected:
                fill = pal["sel_bg"] if selected else pal["hover"]
                rim = g.rrect_rgba(w - 2 * pad, row_h - L(2), L(8), fill=fill)
                img.alpha_composite(rim, (pad, ry + L(1)))
            dr = ImageDraw.Draw(img)
            col = pal["sel_text"] if selected else pal["text"]
            ty = ry + (row_h - lh) // 2
            g.draw_text(dr, pad + L(12), ty, lab, "ui", px, selected, col)
            if selected:
                ic = g.icon("check", L(14), pal["sel_text"], bold=True)
                img.alpha_composite(ic, (w - pad - L(12) - ic.width, ry + (row_h - ic.height) // 2))
        return img.convert("RGB")

    def _refresh(self):
        try:
            self._ph = ImageTk.PhotoImage(self._render())
            self.cv.itemconfig(1, image=self._ph)
        except Exception:
            pass

    def _idx(self, y):
        i = int((y - self.pad) // self.row_h)
        if i < 0 or i >= len(self.items):
            return -1
        return i

    def _on_motion(self, e):
        i = self._idx(e.y)
        if i != self.hover:
            self.hover = i
            self._refresh()

    def _on_leave(self, _e):
        if self.hover != -1:
            self.hover = -1
            self._refresh()

    def _on_click(self, e):
        i = self._idx(e.y)
        if i < 0:
            self.close()
            return "break"
        val = self.items[i][1]
        self.close()
        try:
            self.on_select(val)
        except Exception:
            pass
        return "break"

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if getattr(self.app, "_open_dropdown", None) is self:
                self.app._open_dropdown = None
        except Exception:
            pass
        for w in (self.win, self.overlay):
            try:
                w.destroy()
            except Exception:
                pass


# ------------------------------------------------------------------ settings schema
def build_tabs():
    """设置标签页 schema（options 为 (label, value)；number 可带 float=True）。"""
    mon_opts = [("1 · 主屏", 1)]
    try:
        import capture
        mons = capture.list_monitors()
        if mons:
            mon_opts = []
            for m in mons:
                tag = "%d · %s%dx%d" % (m["index"], "主屏 " if m.get("is_primary") else "",
                                        m["width"], m["height"])
                mon_opts.append((tag, int(m["index"])))
    except Exception:
        pass
    return [
        {"key": "general", "title": "通用", "icon": "sliders", "desc": "基础行为、显示器与快捷键",
         "rows": [
             {"key": "theme", "label": "设置窗口外观", "desc": "胶囊会自动适应背景明暗，无需设置",
              "type": "select", "options": [("浅色", "light"), ("深色", "dark")]},
             {"key": "monitor", "label": "显示器", "desc": "截屏目标屏幕，1 = 主屏",
              "type": "select", "options": mon_opts},
             {"key": "hotkey_toggle", "label": "唤起 / 收起热键", "desc": "默认 Ctrl+Alt+Space",
              "type": "text"},
             {"key": "hotkey_voice", "label": "语音热键", "desc": "默认 Ctrl+Alt+V", "type": "text"},
             {"key": "hotkey_stop", "label": "停止热键", "desc": "默认 Ctrl+Alt+End", "type": "text"},
             {"key": "tray_icon", "label": "系统托盘图标", "desc": "托盘常驻，可快速显示 / 停止 / 退出",
              "type": "toggle"},
             {"key": "reduce_motion", "label": "减少动效", "desc": "关闭弹簧、入场与呼吸动画",
              "type": "toggle"},
         ]},
        {"key": "model", "title": "模型", "icon": "cpu", "desc": "DeepSeek 接口与生成参数",
         "rows": [
             {"key": "base_url", "label": "接口地址", "desc": "默认 DeepSeek 官方，失败自动走备用",
              "type": "text"},
             {"key": "api_key", "label": "API Key", "desc": "env:变量名 = 从环境变量读取", "type": "text"},
             {"key": "model", "label": "模型 ID", "desc": "接口请求的 model 字段", "type": "text"},
             {"key": "model_display", "label": "显示名称", "desc": "界面中展示的模型名", "type": "text"},
             {"key": "thinking", "label": "思考模式", "desc": "操作电脑请保持关闭；自动模式首字约慢十几秒",
              "type": "select", "options": [("关闭（更快）", "disabled"), ("自动", "auto")]},
             {"key": "max_steps", "label": "最大步数", "desc": "单任务最多执行的动作步数", "type": "number"},
             {"key": "max_tokens", "label": "最大输出 tokens", "desc": "单次回复上限", "type": "number"},
             {"key": "max_retries", "label": "重试次数", "desc": "429 / 5xx / 网络错误重试",
              "type": "number"},
         ]},
        {"key": "voice", "title": "语音", "icon": "mic", "desc": "本地语音识别、连续对话与朗读",
         "rows": [
             {"key": "asr_engine", "label": "语音识别引擎", "desc": "自动优先本机 cc-voice 本地模型",
              "type": "select", "options": [("自动", "auto"), ("cc-voice 本地模型", "ccvoice"),
                                            ("Windows SAPI", "sapi")]},
             {"key": "ccvoice_model", "label": "识别模型", "desc": "推荐：边说边出字，说完再用大模型复核",
              "type": "select", "options": [("实时 + 复核（推荐）", "x-asr-480ms"),
                                            ("FunASR-Nano-LLM", "funasr-nano-llm"),
                                            ("FunASR-Nano", "funasr-nano"),
                                            ("SenseVoice", "sense-voice")]},
             {"key": "ccvoice_language", "label": "识别语言", "desc": "自动可识别中英日粤混说",
              "type": "select", "options": [("自动", "auto"), ("中文", "zh"), ("英文", "en"),
                                            ("日文", "ja"), ("粤语", "yue"), ("韩语", "ko")]},
             {"key": "ccvoice_hotwords", "label": "常用词", "desc": "容易听错的名字，用逗号隔开", "type": "text"},
             {"key": "voice_early", "label": "提前打开应用", "desc": "说“打开微信，然后…”时先打开微信", "type": "toggle"},
             {"key": "voice_loop", "label": "连续对话", "desc": "回答朗读完后自动继续聆听",
              "type": "toggle"},
             {"key": "voice_stream", "label": "常驻语音流", "desc": "实时麦克风电平与听写",
              "type": "toggle"},
             {"key": "voice_cues", "label": "提示音", "desc": "开始 / 结束聆听时播放提示音",
              "type": "toggle"},
             {"key": "tts_final", "label": "朗读回答", "desc": "最终回答用系统语音读出", "type": "toggle"},
             {"key": "voice_listen_seconds", "label": "聆听时长（秒）", "desc": "一次听写的等待上限",
              "type": "number"},
         ]},
        {"key": "control", "title": "操控", "icon": "wand", "desc": "响应速度与指针行为",
         "rows": [
             {"key": "quick_actions", "label": "本地秒执行", "desc": "打开软件、滚动、复制等简单指令直接做",
              "type": "toggle"},
             {"key": "read_controls", "label": "读取控件", "desc": "点得更准；点发送 / 删除 / 付款前强制确认",
              "type": "toggle"},
             {"key": "prefetch", "label": "提前思考", "desc": "话还没说完就先问模型，更快但多用些额度",
              "type": "toggle"},
             {"key": "cursor_speed", "label": "指针速度", "desc": "放慢更容易看清和打断",
              "type": "select", "options": [("快速", "fast"), ("均衡", "balanced"), ("从容", "deliberate")]},
             {"key": "user_takeover", "label": "随时接管", "desc": "你动鼠标或键盘时自动暂停，停手后继续",
              "type": "toggle"},
         ]},
        {"key": "realtime", "title": "实时流", "icon": "broadcast", "desc": "连续屏幕视频流与观察循环",
         "rows": [
             {"key": "realtime_observe", "label": "连续观察", "desc": "实时流循环：连续看屏幕并边生成边执行",
              "type": "toggle"},
             {"key": "stream_fps", "label": "视频流帧率", "desc": "每秒抓取的屏幕帧数", "type": "number"},
             {"key": "stream_width", "label": "视频流宽度", "desc": "帧缩放宽度（像素）", "type": "number"},
             {"key": "picture_width", "label": "截图宽度", "desc": "单帧截图宽度（像素）", "type": "number"},
             {"key": "stream_frames_per_turn", "label": "每回合帧数", "desc": "模型每回合看到的时间帧数",
              "type": "number"},
             {"key": "realtime_max_cycles", "label": "最大回合数", "desc": "单任务观察回合上限",
              "type": "number"},
             {"key": "send_system_audio", "label": "发送系统音频", "desc": "把系统播放声也送入实时流",
              "type": "toggle"},
             {"key": "system_audio_device", "label": "系统音频设备", "desc": "留空 = 自动选择回环设备",
              "type": "text"},
         ]},
        {"key": "appearance", "title": "外观", "icon": "palette", "desc": "收起方式与屏幕标注",
         "rows": [
             {"key": "auto_orb", "label": "空闲自动缩回", "desc": "无操作后缩回语音花球", "type": "toggle"},
             {"key": "auto_orb_ms", "label": "自动缩回延时（毫秒）", "desc": "默认 4000", "type": "number"},
             {"key": "show_annotations", "label": "屏幕标注", "desc": "在执行位置显示高亮框",
              "type": "toggle"},
             {"key": "overlay_seconds", "label": "标注显示时长（秒）", "desc": "默认 4.0",
              "type": "number", "float": True},
             {"key": "save_sessions", "label": "保存会话", "desc": "把每轮指令与结果写入 runs/",
              "type": "toggle"},
         ]},
        {"key": "advanced", "title": "高级", "icon": "wand", "desc": "技能、抓屏与调试参数",
         "rows": [
             {"key": "use_skills", "label": "应用技能", "desc": "按前台窗口注入 skills 提示",
              "type": "toggle"},
             {"key": "skills_dir", "label": "技能目录", "desc": "默认 skills（相对程序目录）", "type": "text"},
             {"key": "runs_dir", "label": "会话目录", "desc": "默认 runs", "type": "text"},
             {"key": "jpeg_quality", "label": "截图 JPEG 质量", "desc": "默认 80", "type": "number"},
             {"key": "action_settle_ms", "label": "动作后稳定等待（毫秒）", "desc": "默认 200",
              "type": "number"},
             {"key": "keep_images", "label": "保留历史截图数", "desc": "更早的图替换为文字占位省 token",
              "type": "number"},
             {"key": "stream", "label": "流式响应", "desc": "SSE 边收边执行，速度快", "type": "toggle"},
             {"key": "hotkey_note", "label": "配置保存位置", "desc": "程序目录 config.json · 大多数选项下次任务生效",
              "type": "info"},
         ]},
    ]


# ------------------------------------------------------------------ settings window
class SettingsWindow:
    SW_L = 740
    SH_L = 610
    SB_L = 196
    ROW_H_L = 50
    CTRL_W_L = 212
    FIELD_H_L = 28
    TOGGLE_W_L = 38
    TOGGLE_H_L = 22

    def __init__(self, app):
        self.app = app
        dark = g.hex_rgb(app.pal["panel"])[0] < 128
        # panel = 分组卡底色（控件都画在卡上）；win_bg = 窗口底色
        self.win_bg = "#1E1F24" if dark else "#F3F3F6"
        self.pal = dict(app.pal, **(
            {"panel": "#2A2B31", "sidebar": "#26272C", "sidebar_border": "#1A1B1F", "line": "#3A3B42",
             "field": "#36373E", "field_border": "#44454D", "text": "#F2F2F5", "sub": "#A0A1AA", "mute": "#85868F",
             "accent": "#0A84FF", "switch_on": "#0A84FF", "switch_off": "#55565E", "panel_border": "#3A3B42"} if dark else
            {"panel": "#FFFFFF", "sidebar": "#E9E9EE", "sidebar_border": "#DCDCE2", "line": "#ECECEF",
             "field": "#F1F1F4", "field_border": "#F1F1F4", "text": "#1D1D1F", "sub": "#86868B", "mute": "#9A9AA0",
             "accent": "#0A7AFF", "switch_on": "#0A7AFF", "switch_off": "#DCDCE1", "panel_border": "#D2D2D8"}))
        self.S = app.S
        self.L = app._L
        self.fp = app._fp
        self.cfg = dict(app.cfg)
        self.vals = {}
        self.tabs = build_tabs()
        self.tab_idx = 0
        self._entries = {}
        self._toggles = {}
        self._selects = {}
        self._nav_items = []
        self._nav_imgs = {}
        self._closed = False
        self._drag = None
        self._row_images = []

        L = self.L
        fp = self.fp
        SW, SH = L(self.SW_L), L(self.SH_L)
        self.SW, self.SH = SW, SH
        self.SB = L(self.SB_L)
        self.CX = self.SB + L(30)
        self.CR = SW - L(30)
        self.CW = self.CR - self.CX
        self.ROWS_Y0 = L(78)
        self.ROW_H = L(self.ROW_H_L)
        self.CTRL_W = L(self.CTRL_W_L)
        self.FIELD_H = L(self.FIELD_H_L)
        self.TOG_W = L(self.TOGGLE_W_L)
        self.TOG_H = L(self.TOGGLE_H_L)

        sw, sh = app.root.winfo_screenwidth(), app.root.winfo_screenheight()
        wx = max(0, (sw - SW) // 2)
        wy = max(0, (sh - SH) // 2)
        self.win = tk.Toplevel(app.root)
        self.win.overrideredirect(True)
        self.win.configure(bg=KEY)
        try:
            self.win.attributes("-transparentcolor", KEY)
            self.win.attributes("-topmost", True)
        except Exception:
            pass
        self.win.geometry("%dx%d+%d+%d" % (SW, SH, wx, wy))
        self.cv = tk.Canvas(self.win, width=SW, height=SH, bg=KEY, highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)

        self._photos = []
        self._build_static()
        self._bind_drag()
        self._show_tab(0)

    # ------------------------------------------------------------ static chrome
    def _img_item(self, im, x=0, y=0, tags=None):
        ph = ImageTk.PhotoImage(im)
        self._photos.append(ph)
        return self.cv.create_image(x, y, anchor="nw", image=ph, tags=tags or ())

    def _build_static(self):
        L, fp, pal = self.L, self.fp, self.pal
        SW, SH, SB = self.SW, self.SH, self.SB
        cv = self.cv
        # 主卡片背景
        bg = g.rounded_fill(SW, SH, L(16), self.win_bg, pal["panel_border"], ow=1, bg=KEY)
        self._bg_item = self._img_item(bg, 0, 0)
        # 侧栏（左圆角）
        sb_full = g.rounded_fill(SB + L(22), SH, L(16), pal["sidebar"], pal["panel_border"], ow=1, bg=KEY)
        sb = Image.new("RGB", (SB, SH), g.hex_rgb(KEY))
        sb.paste(sb_full.crop((0, 0, SB, SH)), (0, 0))
        self._img_item(sb, 0, 0)
        cv.create_line(SB, 0, SB, SH, fill=pal["sidebar_border"], width=1)

        # 品牌
        av = flower_image(L(36))
        self._img_item(g.flatten_on(av, pal["sidebar"]), L(16), L(20))
        cv.create_text(L(58), L(21), anchor="nw", text="Skydive",
                       font=(self.app.f_disp, -fp(14.0), "bold"), fill=pal["text"])
        cv.create_text(L(58), L(40), anchor="nw", fill=pal["sub"], font=(self.app.f_ui, -fp(10.4)),
                       text=g.fit_text(str(self.cfg.get("model_display") or self.cfg.get("model") or ""),
                                       SB - L(66), "ui", fp(10.4)))

        # 导航项
        nav_w = SB - L(24)
        nav_h = L(34)
        nav_y0 = L(74)
        for i, tab in enumerate(self.tabs):
            y = nav_y0 + i * (nav_h + L(2))
            base_img = self._nav_image(i, "normal")
            ph = ImageTk.PhotoImage(base_img)
            self._photos.append(ph)
            item = cv.create_image(L(12), y, anchor="nw", image=ph)
            self._nav_items.append({"item": item, "y": y, "w": nav_w, "h": nav_h, "ph": ph})
            self._bind_nav(i, item, nav_w, nav_h)

        # 标题区
        self.title_item = cv.create_text(self.CX, L(22), anchor="nw", text="",
                                         font=(self.app.f_disp, -fp(17), "bold"), fill=pal["text"])
        self.desc_item = cv.create_text(self.CX, L(48), anchor="nw", text="",
                                        font=(self.app.f_ui, -fp(11.2)), fill=pal["sub"])
        self._hdr_items = [self.title_item, self.desc_item]

        # 关闭按钮（右上角圆形）
        self._close_xy = (SW - L(30) - L(30), L(22))
        self._close_imgs = {
            False: self._circle_btn(False), True: self._circle_btn(True)}
        self._close_ph = ImageTk.PhotoImage(self._close_imgs[False])
        self._photos.append(self._close_ph)
        self._close_item = cv.create_image(self._close_xy[0], self._close_xy[1], anchor="nw",
                                           image=self._close_ph)
        cv.tag_bind(self._close_item, "<Button-1>", lambda e: (self.close(), "break")[1])
        cv.tag_bind(self._close_item, "<Enter>", lambda e: cv.itemconfig(self._close_item, image=self._ph_of(self._close_imgs[True])))
        cv.tag_bind(self._close_item, "<Leave>", lambda e: cv.itemconfig(self._close_item, image=self._close_ph))

        # 底部分隔线 + 提示 + 按钮
        cv.create_text(self.CX, SH - L(38), anchor="nw", text="下次任务生效",
                       font=(self.app.f_ui, -fp(10.6)), fill=pal["mute"])
        bh = L(36)
        by = SH - L(18) - bh
        self._save_w, self._cancel_w = L(96), L(86)
        self._save_x = self.CR - self._save_w
        self._cancel_x = self._save_x - L(10) - self._cancel_w
        self._btn_imgs = {
            "save": [make_header_button(self._save_w, bh, pal, "保存", "accent", False, None, fp(12.5), bg=self.win_bg),
                     make_header_button(self._save_w, bh, pal, "保存", "accent", True, None, fp(12.5), bg=self.win_bg)],
            "cancel": [make_header_button(self._cancel_w, bh, pal, "取消", "ghost", False, None, fp(12.5), bg=self.win_bg),
                       make_header_button(self._cancel_w, bh, pal, "取消", "ghost", True, None, fp(12.5), bg=self.win_bg)],
        }
        self._btn_ph = {k: [ImageTk.PhotoImage(v[0]), ImageTk.PhotoImage(v[1])] for k, v in self._btn_imgs.items()}
        for k, v in self._btn_ph.items():
            self._photos.extend(v)
        self._save_item = cv.create_image(self._save_x, by, anchor="nw", image=self._btn_ph["save"][0])
        self._cancel_item = cv.create_image(self._cancel_x, by, anchor="nw", image=self._btn_ph["cancel"][0])
        cv.tag_bind(self._save_item, "<Button-1>", lambda e: (self._save(), "break")[1])
        cv.tag_bind(self._cancel_item, "<Button-1>", lambda e: (self.close(), "break")[1])
        for item, phs in ((self._save_item, self._btn_ph["save"]), (self._cancel_item, self._btn_ph["cancel"])):
            cv.tag_bind(item, "<Enter>", lambda e, it=item, p=phs: cv.itemconfig(it, image=p[1]))
            cv.tag_bind(item, "<Leave>", lambda e, it=item, p=phs: cv.itemconfig(it, image=p[0]))
        self._err_item = cv.create_text(self._save_x - L(16), SH - L(32), anchor="ne", text="",
                                        font=(self.app.f_ui, -fp(11.0)), fill=pal["err"])

    def _ph_of(self, im):
        ph = ImageTk.PhotoImage(im)
        self._photos.append(ph)
        return ph

    def _circle_btn(self, hover):
        pal, L = self.pal, self.L
        d = L(30)
        bgc = self.win_bg
        if hover:
            base = g.rounded_fill(d, d, d // 2, pal["err_bg"], None, bg=bgc)
            col = pal["err"]
        else:
            base = g.rounded_fill(d, d, d // 2, bgc, None, bg=bgc)
            col = pal["sub"]
        icon_im = g.icon("close", int(d * 0.50), col)
        base_rgba = base.convert("RGBA")
        base_rgba.alpha_composite(icon_im, ((d - icon_im.width) // 2, (d - icon_im.height) // 2))
        return base_rgba.convert("RGB")

    def _nav_image(self, i, state):
        key = (i, state)
        hit = self._nav_imgs.get(key)
        if hit is not None:
            return hit
        pal, L, fp = self.pal, self.L, self.fp
        tab = self.tabs[i]
        w, h = self.SB - L(24), L(34)
        fill = {"sel": pal["accent"], "hover": g.mix(pal["sidebar"], pal["text"], 0.07)}.get(state)
        im = (g.rounded_fill(w, h, L(8), fill, None, bg=pal["sidebar"]) if fill
              else Image.new("RGB", (w, h), g.hex_rgb(pal["sidebar"]))).convert("RGBA")
        d = L(22)
        tile = g.rrect_rgba(d, d, L(6), fill=("#8E8E93", "#5E5CE6", "#FF375F", "#0A84FF", "#FF9F0A", "#48484A")[i % 6])
        ic = g.icon(tab["icon"], L(14), "#FFFFFF", bold=True)
        tile.alpha_composite(ic, ((d - ic.width) // 2, (d - ic.height) // 2))
        im.alpha_composite(tile, (L(8), (h - d) // 2))
        px = fp(12.8)
        g.draw_text(ImageDraw.Draw(im), L(39), (h - g.line_height(px)) // 2, tab["title"], "ui", px, False,
                    "#FFFFFF" if state == "sel" else pal["text"])
        out = im.convert("RGB")
        self._nav_imgs[key] = out
        return out

    def _bind_nav(self, i, item, w, h):
        cv = self.cv

        def enter(_e):
            if self.tab_idx != i:
                cv.itemconfig(item, image=self._ph_of(self._nav_image(i, "hover")))

        def leave(_e):
            if self.tab_idx != i:
                cv.itemconfig(item, image=self._ph_of(self._nav_image(i, "normal")))

        def click(_e):
            self._show_tab(i)
            return "break"

        cv.tag_bind(item, "<Enter>", enter)
        cv.tag_bind(item, "<Leave>", leave)
        cv.tag_bind(item, "<Button-1>", click)

    def _bind_drag(self):
        cv = self.cv

        def start(e):
            self._drag = (e.x_root - self.win.winfo_x(), e.y_root - self.win.winfo_y())

        def move(e):
            if self._drag is not None:
                self.win.geometry("+%d+%d" % (e.x_root - self._drag[0], e.y_root - self._drag[1]))

        def end(_e):
            self._drag = None

        cv.bind("<ButtonPress-1>", start)
        cv.bind("<B1-Motion>", move)
        cv.bind("<ButtonRelease-1>", end)

    # ------------------------------------------------------------ tabs
    def _clear_tab(self):
        self.cv.delete("tabitem")
        for e in self._entries.values():
            try:
                e["widget"].place_forget()
                e["widget"].destroy()
            except Exception:
                pass
        self._entries.clear()
        self._toggles.clear()
        self._selects.clear()
        self._row_images = []

    def _show_tab(self, idx):
        idx = max(0, min(len(self.tabs) - 1, int(idx)))
        self.tab_idx = idx
        for i, nav in enumerate(self._nav_items):
            st = "sel" if i == idx else "normal"
            self.cv.itemconfig(nav["item"], image=self._ph_of(self._nav_image(i, st)))
        tab = self.tabs[idx]
        self.cv.itemconfig(self.title_item, text=tab["title"])
        self.cv.itemconfig(self.desc_item, text=tab["desc"])
        self._clear_tab()
        n = len(tab["rows"])
        card = g.rounded_fill(self.CW + self.L(28), n * self.ROW_H + self.L(4), self.L(12), self.pal["panel"],
                              None, bg=self.win_bg)
        self.cv.create_image(self.CX - self.L(14), self.ROWS_Y0 - self.L(2), anchor="nw", image=self._ph_of(card),
                             tags=("tabitem",))
        for r, row in enumerate(tab["rows"]):
            self._build_row(row, self.ROWS_Y0 + r * self.ROW_H)
        self._lift_header_footer()

    def _lift_header_footer(self):
        for it in (self.title_item, self.desc_item, self._close_item, self._save_item,
                   self._cancel_item, self._err_item):
            try:
                self.cv.tag_raise(it)
            except Exception:
                pass

    def _ctrl_x(self, ctrl_w):
        return self.CR - ctrl_w

    def _build_row(self, row, y):
        cv, pal, L, fp = self.cv, self.pal, self.L, self.fp
        kind = row["type"]
        key = row["key"]
        title_px = fp(13.0)
        desc_px = fp(10.6)
        ctrl_w = self.CTRL_W if kind != "toggle" else self.TOG_W
        desc_wrap = max(L(120), self.CW - ctrl_w - L(24))
        # 左侧标签 + 描述
        cv.create_text(self.CX, y + L(7), anchor="nw", text=row["label"],
                       font=(self.app.f_ui, -title_px), fill=pal["text"], tags=("tabitem",))
        cv.create_text(self.CX, y + L(26), anchor="nw", text=row.get("desc", ""),
                       font=(self.app.f_ui, -desc_px), fill=pal["sub"], width=desc_wrap, tags=("tabitem",))
        # 行分隔线
        if row is not self.tabs[self.tab_idx]["rows"][-1]:
            cv.create_line(self.CX, y + self.ROW_H, self.CR + L(14), y + self.ROW_H,
                           fill=pal["line"], width=1, tags=("tabitem",))
        cur = self.cfg.get(key)
        if kind == "toggle":
            self._add_toggle(key, bool(cur), y)
        elif kind in ("text", "number"):
            self._add_text(key, cur, y, row)
        elif kind == "select":
            self._add_select(key, cur, y, row)
        # info：只读行，无控件

    # ------------------------------------------------------------ controls
    def _add_toggle(self, key, on, y):
        pal, L = self.pal, self.L
        w, h = self.TOG_W, self.TOG_H
        x = self._ctrl_x(w)
        yy = y + (self.ROW_H - h) // 2
        # 预渲染：off / on（贴面板底色）
        img_off = g.switch_image(w, h, pal, False, 0.0, bg=pal["panel"])
        img_on = g.switch_image(w, h, pal, True, 1.0, bg=pal["panel"])
        ph = ImageTk.PhotoImage(img_on if on else img_off)
        self._photos.append(ph)
        item = self.cv.create_image(x, yy, anchor="nw", image=ph, tags=("tabitem",))
        rec = {"key": key, "on": bool(on), "item": item, "x": x, "y": yy, "w": w, "h": h,
               "ph": ph, "imgs": (img_off, img_on), "anim": None}
        self._toggles[key] = rec
        self.vals[key] = bool(on)

        def click(_e):
            self._toggle_anim(rec)
            return "break"

        self.cv.tag_bind(item, "<Button-1>", click)

    def _toggle_anim(self, rec):
        if self._closed:
            return
        if rec.get("anim") is not None:
            try:
                self.win.after_cancel(rec["anim"])
            except Exception:
                pass
            rec["anim"] = None
        rec["on"] = not rec["on"]
        self.vals[rec["key"]] = rec["on"]
        on = rec["on"]
        frames = 5

        def step(i=0):
            if self._closed:
                return
            t = (i / float(frames)) if on else (1.0 - i / float(frames))
            t = max(0.0, min(1.0, t))
            im = g.switch_image(rec["w"], rec["h"], self.pal, on, t, bg=self.pal["panel"])
            ph = ImageTk.PhotoImage(im)
            self._photos.append(ph)
            rec["ph"] = ph
            try:
                self.cv.itemconfig(rec["item"], image=ph)
            except Exception:
                return
            if i < frames:
                rec["anim"] = self.win.after(18, lambda: step(i + 1))
            else:
                rec["anim"] = None

        step(0)

    def _add_text(self, key, cur, y, row):
        pal, L, fp = self.pal, self.L, self.fp
        w, h = self.CTRL_W, self.FIELD_H
        x = self._ctrl_x(w)
        yy = y + (self.ROW_H - h) // 2
        bg = pal["panel"]
        fimg = g.field_image(w, h, L(9), pal, focus=False, bg=bg)
        ph = ImageTk.PhotoImage(fimg)
        self._photos.append(ph)
        item = self.cv.create_image(x, yy, anchor="nw", image=ph, tags=("tabitem",))
        var = tk.StringVar(value="" if cur is None else str(cur))
        self.vals[key] = var
        entry_h = L(24)
        e = tk.Entry(self.cv, textvariable=var, bg=pal["field"], fg=pal["text"],
                     insertbackground=pal["accent"], relief="flat", bd=0, highlightthickness=0,
                     selectbackground=pal["sel_bg"], selectforeground=pal["text"],
                     font=(self.app.f_mono if row.get("type") == "number" else self.app.f_ui, -fp(12.2)))
        e.place(x=x + L(10), y=yy + (h - entry_h) // 2, width=w - L(20), height=entry_h)
        rec = {"key": key, "widget": e, "item": item, "x": x, "y": yy, "w": w, "h": h, "var": var,
               "ph": ph, "type": row.get("type"), "float": bool(row.get("float"))}
        self._entries[key] = rec

        def focus_in(_e):
            fh = g.field_image(w, h, L(9), pal, focus=True, bg=bg)
            p2 = ImageTk.PhotoImage(fh)
            rec["ph2"] = p2
            self.cv.itemconfig(item, image=p2)

        def focus_out(_e):
            self.cv.itemconfig(item, image=ph)

        e.bind("<FocusIn>", focus_in, add="+")
        e.bind("<FocusOut>", focus_out, add="+")

    def _field_label(self, key, row, val):
        opts = row.get("options") or []
        for lab, v in opts:
            if v == val and type(v) == type(val):
                return lab
        for lab, v in opts:
            if str(v) == str(val):
                return lab
        return str(val if val is not None else "")

    def _select_image(self, label, w, h, hover):
        pal, L, fp = self.pal, self.L, self.fp
        bg = pal["panel"]
        line = pal["accent"] if hover else pal["field_border"]
        im = g.rounded_fill(w, h, L(9), pal["field"], line, ow=1, bg=bg).convert("RGBA")
        px = fp(12.2)
        dr = ImageDraw.Draw(im)
        g.draw_text(dr, L(11), (h - g.line_height(px)) // 2, g.fit_text(label, w - L(40), "ui", px),
                    "ui", px, False, pal["text"])
        ic = g.icon("chevron_down", L(13), pal["sub"])
        im.alpha_composite(ic, (w - L(10) - ic.width, (h - ic.height) // 2))
        return im.convert("RGB")

    def _add_select(self, key, cur, y, row):
        pal, L, fp = self.pal, self.L, self.fp
        w, h = self.CTRL_W, self.FIELD_H
        x = self._ctrl_x(w)
        yy = y + (self.ROW_H - h) // 2
        self.vals[key] = cur
        label = self._field_label(key, row, cur)
        ph = ImageTk.PhotoImage(self._select_image(label, w, h, False))
        self._photos.append(ph)
        item = self.cv.create_image(x, yy, anchor="nw", image=ph, tags=("tabitem",))
        rec = {"key": key, "item": item, "x": x, "y": yy, "w": w, "h": h, "ph": ph, "row": row}
        self._selects[key] = rec

        def refresh():
            lab = self._field_label(key, row, self.vals.get(key))
            p2 = ImageTk.PhotoImage(self._select_image(lab, w, h, False))
            rec["ph"] = p2
            self.cv.itemconfig(item, image=p2)

        rec["refresh"] = refresh

        def enter(_e):
            p2 = ImageTk.PhotoImage(self._select_image(self._field_label(key, row, self.vals.get(key)), w, h, True))
            rec["ph_h"] = p2
            self.cv.itemconfig(item, image=p2)

        def leave(_e):
            self.cv.itemconfig(item, image=rec["ph"])

        def click(_e):
            self._open_dropdown(rec)
            return "break"

        self.cv.tag_bind(item, "<Enter>", enter)
        self.cv.tag_bind(item, "<Leave>", leave)
        self.cv.tag_bind(item, "<Button-1>", click)

    def _open_dropdown(self, rec):
        key = rec["key"]
        row = rec["row"]
        cur = self.vals.get(key)
        try:
            if getattr(self.app, "_open_dropdown", None) is not None:
                self.app._open_dropdown.close()
        except Exception:
            pass
        x_root = self.win.winfo_rootx() + rec["x"]
        y_root = self.win.winfo_rooty() + rec["y"] + rec["h"] + self.L(5)

        def on_pick(val):
            self.vals[key] = val
            rec["refresh"]()

        try:
            GlassDropdown(self.app, self.win, x_root, y_root, rec["w"], row.get("options") or [],
                          cur, on_pick)
        except Exception:
            pass

    # ------------------------------------------------------------ save / close
    def _save(self):
        pal = self.pal
        errs = []
        new_cfg = dict(self.app.cfg)
        for key, v in self.vals.items():
            # 找到该 row 的 schema
            row = None
            for tab in self.tabs:
                for r in tab["rows"]:
                    if r["key"] == key:
                        row = r
                        break
                if row:
                    break
            if row is None:
                continue
            typ = row["type"]
            if typ == "toggle":
                new_cfg[key] = bool(v)
            elif typ == "select":
                new_cfg[key] = v
            elif typ == "text":
                new_cfg[key] = str(v.get()).strip() if hasattr(v, "get") else str(v)
            elif typ == "number":
                raw = str(v.get()).strip() if hasattr(v, "get") else str(v)
                try:
                    new_cfg[key] = float(raw) if row.get("float") else int(float(raw))
                except Exception:
                    errs.append("%s 需要数字" % row["label"])
        if errs:
            try:
                self.cv.itemconfig(self._err_item, text="；".join(errs[:2]))
            except Exception:
                pass
            return
        try:
            self.app.cfg.update(new_cfg)
            import config as cfgmod
            cfgmod.save_config(self.app.cfg)
        except Exception as ex:
            try:
                self.cv.itemconfig(self._err_item, text="保存失败: %s" % ex)
            except Exception:
                pass
            return
        # 运行时立即生效的轻量项
        try:
            self.app.reduce_motion = bool(self.app.cfg.get("reduce_motion", False))
            self.app._auto_orb = bool(self.app.cfg.get("auto_orb", True))
            self.app._auto_orb_ms = int(self.app.cfg.get("auto_orb_ms", 4000) or 4000)
        except Exception:
            pass
        try:
            self.app._append("sys", "设置已保存 · 下次任务生效")
        except Exception:
            pass
        try:
            self.app._update_header()
        except Exception:
            pass
        self.close()

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if getattr(self.app, "_open_dropdown", None) is not None:
                self.app._open_dropdown.close()
        except Exception:
            pass
        try:
            self.win.destroy()
        except Exception:
            pass
        try:
            if getattr(self.app, "_settings_win", None) is self:
                self.app._settings_win = None
        except Exception:
            pass


def open_settings(app):
    """打开设置窗（若已开则前置）。返回 SettingsWindow 实例。"""
    old = getattr(app, "_settings_win", None)
    if old is not None and not getattr(old, "_closed", True):
        try:
            old.win.lift()
            old.win.focus_force()
        except Exception:
            pass
        return old
    win = SettingsWindow(app)
    app._settings_win = win
    return win
