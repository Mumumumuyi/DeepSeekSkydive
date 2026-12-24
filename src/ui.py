# -*- coding: utf-8 -*-
"""App：任务 / 语音 / 热键 / 托盘的调度。界面全部由 glass_hud.GlassHud 绘制。

形态：
  orb       待机：屏幕顶部一朵小花。左键说话，右键打字
  composer  打字：玻璃胶囊；执行中下方长出状态药丸，输入框随时可以补充或纠正指令
  voice     说话：花球 + 「正在听」药丸
回答显示为一张玻璃气泡，读完自动收起；敏感操作在同一位置问「允许 / 拒绝」。

输入框是一个完全透明的 Tk Entry（负责光标、选区、剪贴板、输入法），文字由 HUD 画出来。
线程约束：Tk 与 HUD 只在主线程；工作线程一律经 self.q 投递事件。
"""
import ctypes
import os
import queue
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from ctypes import wintypes

from PIL import Image

import asr as asrmod
import controls
import config as cfgmod
import glassui as g
import paths
import quick
import settings_ui
import user_guard
import voice
from agent import AgentRun
from conv_view import ConversationView
from dsl import parse_response
from glass_hud import GlassHud
from llm import shared_client
from input_win import WindowsInput, key_name_to_vk
from overlay import AnnotationOverlay
from realtime import RealtimeRun
from session import SessionRecorder, resolve_runs_dir
from stream import VideoStream

ASSETS = os.path.join(paths.RESOURCE_DIR, "assets")

# ---- module palette（对外兼容：测试/旧代码读 COL_*） -------------------------
KEY = "#010203"
COL_BG = "#FBFCFE"
COL_CARD = "#FFFFFF"
COL_TEXT = "#101418"
COL_SUB = "#5A6472"
COL_MUTE = "#9AA3B0"
COL_LINE = "#E4E8EE"
COL_ACCENT = "#3566F0"
COL_ACCENT_D = "#2550D8"
COL_OK = "#1C8C5A"
COL_ERR = "#C62F2F"
COL_CMD = "#8A5A00"
COL_BLUE = COL_ACCENT
COL_SEL_BG = "#D9E4FF"
COL_FINAL_BG = "#EDF3FF"

_LIGHT_PALETTE = {
    "bg": "#FBFCFE", "card": "#FFFFFF", "text": "#0F172A", "sub": "#5B6779", "mute": "#94A0B4",
    "line": "#E4EAF4", "accent": "#3566F0", "accent_d": "#2550D8",
    "ok": "#158A56", "err": "#C62828", "cmd": "#8A5A00", "sel": "#D9E4FF", "final": "#EDF3FF",
}
_DARK_PALETTE = {
    "bg": "#1C2542", "card": "#141B33", "text": "#F2F5FF", "sub": "#B4C0DD", "mute": "#7E8BAE",
    "line": "#2A375A", "accent": "#5B8CFF", "accent_d": "#7CA3FF",
    "ok": "#4BD08B", "err": "#FF7A7A", "cmd": "#F2C46B", "sel": "#2C3B68", "final": "#243561",
}


def _apply_theme(name):
    """切换模块级调色板：light / dark（深色玻璃）。返回是否 dark。"""
    global COL_BG, COL_CARD, COL_TEXT, COL_SUB, COL_MUTE, COL_LINE, COL_ACCENT, COL_ACCENT_D
    global COL_OK, COL_ERR, COL_CMD, COL_BLUE, COL_SEL_BG, COL_FINAL_BG
    nm = str(name or "light").strip().lower()
    dark = nm in ("dark", "dark-glass", "glass-dark")
    pal = _DARK_PALETTE if dark else _LIGHT_PALETTE
    COL_BG = pal["bg"]
    COL_CARD = pal["card"]
    COL_TEXT = pal["text"]
    COL_SUB = pal["sub"]
    COL_MUTE = pal["mute"]
    COL_LINE = pal["line"]
    COL_ACCENT = pal["accent"]
    COL_ACCENT_D = pal["accent_d"]
    COL_OK = pal["ok"]
    COL_ERR = pal["err"]
    COL_CMD = pal["cmd"]
    COL_BLUE = COL_ACCENT
    COL_SEL_BG = pal["sel"]
    COL_FINAL_BG = pal["final"]
    return dark


MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000


def parse_hotkey(spec):
    parts = [p.strip().lower() for p in str(spec or "").replace(" ", "").split("+") if p.strip()]
    if not parts:
        return 0, 0
    mods = 0
    key = None
    modmap = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "alt": MOD_ALT,
              "shift": MOD_SHIFT, "win": MOD_WIN}
    for p in parts:
        if p in modmap:
            mods |= modmap[p]
        else:
            key = p
    if not key:
        return 0, 0
    try:
        return mods, key_name_to_vk(key)
    except Exception:
        return 0, 0


class HotkeyThread(threading.Thread):
    def __init__(self, specs, on_hotkey):
        super().__init__(daemon=True)
        self.specs = specs
        self.on_hotkey = on_hotkey
        self.results = {}

    def run(self):
        user32 = ctypes.windll.user32
        for hid, (mods, vk) in self.specs.items():
            if not vk:
                self.results[hid] = False
                continue
            ok = user32.RegisterHotKey(None, int(hid), int(mods) | MOD_NOREPEAT, int(vk))
            self.results[hid] = bool(ok)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                try:
                    self.on_hotkey(int(msg.wParam))
                except Exception:
                    pass
        for hid in self.specs:
            try:
                user32.UnregisterHotKey(None, int(hid))
            except Exception:
                pass


def _hex(hx):
    hx = hx.lstrip("#")
    return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))


def _flatten(im, bg=None):
    """RGBA 合成到指定底色成 RGB（Tk PhotoImage alpha 与 canvas 背景混合出脏边，先拍平）。"""
    if bg is None:
        bg = COL_BG
    if im.mode != "RGBA":
        return im
    base = Image.new("RGBA", im.size, _hex(bg) + (255,))
    base.alpha_composite(im)
    return base.convert("RGB")


def sc(v, s):
    """按 DPI 缩放一个像素尺寸（几何/字号/图像）。"""
    return max(1, int(round(v * s)))


def _system_dpi_scale():
    """主屏 DPI 缩放因子（96=100%）。进程 DPI 感知失败时回退注册表 AppliedDPI。"""
    dpi = 0
    try:
        hdc = ctypes.windll.user32.GetDC(0)
        dpi = ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)  # LOGPIXELSX
        ctypes.windll.user32.ReleaseDC(0, hdc)
    except Exception:
        dpi = 0
    if dpi and dpi > 96:
        return dpi / 96.0
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Control Panel\Desktop\WindowMetrics") as k:
            v, _ = winreg.QueryValueEx(k, "AppliedDPI")
            if v and v > 96:
                return float(v) / 96.0
    except Exception:
        pass
    if dpi and dpi > 0:
        return dpi / 96.0
    return 1.0


class App:
    _STOP_WORDS = ("停止", "停下", "停", "停一下", "取消", "别动了", "stop", "cancel")

    def __init__(self):
        self.cfg = cfgmod.load_config()
        self.pal = g.get_palette("dark" if _apply_theme(self.cfg.get("theme", "light")) else "light")
        self.reduce_motion = bool(self.cfg.get("reduce_motion", False))
        self._auto_orb = bool(self.cfg.get("auto_orb", True))
        self._auto_orb_ms = int(self.cfg.get("auto_orb_ms", 4000))
        self.S = max(1.0, min(2.5, _system_dpi_scale()))

        # ---- 隐形输入宿主 ----
        self.root = tk.Tk()
        self.root.title("DeepSeek Skydive")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.0)
        self.root.withdraw()
        self.f_ui = self._pick_font(("Microsoft YaHei UI", "Segoe UI"))   # Tk 不做中英混排，Segoe 打头会回退成宋体
        self.f_disp = self.f_ui
        self.f_mono = self._pick_font(("Cascadia Mono", "Consolas", "Courier New"))
        self.canvas = tk.Canvas(self.root, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.entry = tk.Entry(self.canvas, relief="flat", bd=0, highlightthickness=0, font=(self.f_ui, -self._fp(17.5)))
        self.entry.pack(fill="both", expand=True)
        self.entry.bind("<Return>", self._on_submit)
        self.entry.bind("<Escape>", self._on_escape)
        self.entry.bind("<KeyPress>", lambda e: self._poke_activity(), add="+")
        self.status_var = tk.StringVar(value="")

        # ---- 状态 ----
        self.q = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self._agent = None              # 正在跑的 Runner（执行中补充指令用）
        self._mode = "orb"              # orb | composer | voice
        self._working = False
        self._auto_job = None
        self._reply_job = None
        self._confirm = None            # 等待用户决定的 (box, event)
        self._last_model_text = ""
        self._view = ConversationView(self.pal, self.S, self._L(400), self._L(300))   # 本次运行的对话记录
        self._open_dropdown = None
        self._settings_win = None
        self._voice_active = False
        self._early_action = None       # 本句话里已经提前做掉的动作
        self._voice_cancelled = False
        self._voice_thread = None
        self._voice_timeout_job = None
        self._voice_wait_job = None
        self._voice_wait_t0 = 0.0
        self._voice_stream_mode = False
        self._voice_stream_ok = None
        self._last_voice_activity = 0.0
        self._pending_voice_submit = False
        self._current_from_voice = False
        self._mic_stream = None
        self._mic_level = 0.0
        self._tts_thread = None

        # ---- 提速：本地秒执行 / 提前问 / 预热 ----
        self._quick = quick.QuickActions()
        self._quick.load_apps_async()
        self._target = 0                # 用户最近操作的（非自家）窗口
        self._video = None              # 待命视频流：打开输入框 / 聆听时就开始看屏幕
        self._pre = None                # 在途的提前问
        self._pre_seen, self._pre_t, self._pre_count = "", 0.0, 0

        self.hud = GlassHud(self.S, self.root.winfo_screenwidth(),
                            on_click=lambda name, button: self.q.put(("hud", name, button)),
                            hide_from_capture=self.cfg.get("hide_from_capture", True),
                            reduce_motion=self.reduce_motion)
        self.hud.form = "orb"
        self._own_hwnds = frozenset((self.hud.hwnd, user_guard.root_hwnd(self.root.winfo_id())))
        controls._exposed.skip = lambda: self._own_hwnds
        self.overlay = AnnotationOverlay(self.root, self.root.winfo_screenwidth(), self.root.winfo_screenheight(),
                                         self.cfg.get("overlay_seconds", 4.0))

        self._hotkey_thread = HotkeyThread({
            1: parse_hotkey(self.cfg.get("hotkey_toggle", "ctrl+alt+space")),
            2: parse_hotkey(self.cfg.get("hotkey_stop", "ctrl+alt+end")),
            3: parse_hotkey(self.cfg.get("hotkey_voice", "ctrl+alt+v")),
        }, self._on_hotkey)
        self._hotkey_thread.start()

        self.tray = None
        if self.cfg.get("tray_icon", True):
            try:
                from tray import TrayIcon
                self.tray = TrayIcon(on_show=lambda: self.q.put(("toggle", None)),
                                     on_stop=lambda: self.q.put(("stop", None)),
                                     on_exit=lambda: self.q.put(("tray_exit", None)),
                                     on_settings=lambda: self.q.put(("settings", None)),
                                     icon_path=os.path.join(ASSETS, "app_icon.ico"),
                                     tooltip="DeepSeek Skydive")
                self.tray.start()
            except Exception:
                self.tray = None

        self.root.after(300, self._report_hotkeys)
        self.root.after(800, self._preload_voice)
        self.root.after(30, self._drain)
        self._tick()

    # ------------------------------------------------------------ 形态切换
    @property
    def _expanded(self):
        """回答气泡是否正在显示。"""
        return self.hud.reply is not None

    def _set_mode(self, mode):
        self._mode = mode
        self._standby(mode != "orb")
        self.hud.form = mode
        self._cancel_auto_orb()

    def _show_composer(self, focus=True):
        self._set_mode("composer")
        self._sync_entry_host()
        self.root.deiconify()
        if focus:
            self._focus_entry()
        self._schedule_auto_orb()

    # ------------------------------------------------------------ 提速
    def _standby(self, on):
        """打开输入框 / 开始聆听时：先看着屏幕、建好到模型的连接；收起时停掉。"""
        if on and self._video is None:
            self._video = VideoStream(monitor=self.cfg.get("monitor", 1), fps=4,
                                      width=int(self.cfg.get("stream_width", 1600)),
                                      quality=int(self.cfg.get("stream_jpeg_quality", 80)),
                                      coord_space=1000).start()
            threading.Thread(target=lambda: shared_client(self.cfg).prewarm(), daemon=True).start()
        elif not on and self._video is not None and not self._working:
            video, self._video = self._video, None
            threading.Thread(target=video.stop, daemon=True).start()
            self._drop_prefetch()
        if not on and self._mic_stream is not None and hasattr(self._mic_stream, "close_mic"):
            threading.Thread(target=self._mic_stream.close_mic, daemon=True).start()

    def _preload_voice(self):
        """后台预载识别模型（不打开麦克风），第一次点花球就不用等加载。"""
        if self.cfg.get("voice_stream", True) and self._mic_stream is None:
            ms = self._make_voice_stream()
            if hasattr(ms, "open_mic"):
                ms.mic_on_start = False
                if ms.start():
                    self._mic_stream = ms

    def _make_voice_stream(self):
        return asrmod.create_voice_stream(
            self.cfg, on_level=self._mic_on_level, on_partial=self._mic_on_partial,
            on_utterance=self._mic_on_utterance,
            on_settled=lambda text: self.q.put(("voice_settled", text)), on_start=self._mic_on_start,
            is_complete=self._is_stop_word)

    def _match_quick(self, text):
        return self._quick.match(text) if self.cfg.get("quick_actions", True) else None

    def _is_stop_word(self, text):
        return str(text).strip("。！!？?，,. ~").lower() in self._STOP_WORDS

    def _drop_prefetch(self):
        if self._pre is not None:
            self._pre.cancel()
            self._pre = None

    def _start_prefetch(self, text):
        """用已有内容提前问模型；真正提交时内容和画面都没变才会采用。"""
        text = text.strip()
        if (not self.cfg.get("prefetch", True) or self._working or self._video is None or len(text) < 4
                or self._pre_count >= 4 or self._match_quick(text) or self._is_stop_word(text)):
            return
        if self._pre is not None and self._pre.instruction == text:
            return
        self._drop_prefetch()
        rt = RealtimeRun(self.cfg.copy(), lambda *a: None, lambda *a: None, None, threading.Event(),
                         llm=shared_client(self.cfg), video=self._video)
        rt.target_title, rt.target_hwnd = self._target_title, self._target_hwnd
        rt.from_voice, rt.hint = self._voice_active, self._early_note()
        self._pre = rt.speculate(text)
        self._pre_count += 1

    def _poll_prefetch(self, text):
        """打字停顿 0.35 秒就提前问。"""
        now = time.monotonic()
        if text != self._pre_seen:
            if not self._pre_seen:
                self._warm_controls()
            self._pre_seen, self._pre_t = text, now
        elif text and self._pre_t and now - self._pre_t > 0.35:
            self._pre_t = 0.0
            self._start_prefetch(text)

    def _target_hwnd(self):
        fg = user_guard.foreground()
        return self._target if fg in self._own_hwnds else fg

    def _warm_controls(self):
        """用户开始说话 / 打字时就在后台读目标窗口的按钮。"""
        frame = self._video.latest() if self._video is not None else None
        hwnd = self._target_hwnd()
        if hwnd and frame is not None and self.cfg.get("read_controls", True):
            controls.reader.request(hwnd, frame)

    def _early_act(self, text, settled=False):
        """听到能马上做的就先做，同时继续听：后面没话了就算完成，还有话就把整句交给模型。"""
        if (self._early_action or self._working or not self.cfg.get("voice_early", True)
                or not self.cfg.get("quick_actions", True)):
            return
        action = self._quick.early(text) or (self._quick.settled(text) if settled else None)
        if action is None:
            return
        self._early_action = action
        self._drop_prefetch()
        target = self._target
        threading.Thread(target=lambda: quick.run(action, WindowsInput(cursor_speed="fast"), target), daemon=True).start()

    def _early_note(self):
        a = self._early_action
        return ("" if a is None else "'%s' was ALREADY done for the user a moment ago. Do not do that step again; if a "
                "window is still opening, use `sleep 500` and look again" % a[0])

    def _target_title(self):
        fg = user_guard.foreground()
        return user_guard.window_title(self._target if fg in self._own_hwnds else fg) if (fg or self._target) else None

    def _run_quick(self, action, text):
        self._append("user_voice" if self._current_from_voice else "user", text)
        self._drop_prefetch()
        target = self._target
        did, self._early_action = self._early_action == action, None

        def work():
            t0 = time.perf_counter()
            try:
                if not did:                     # 说话停顿时已经做过了
                    quick.run(action, WindowsInput(cursor_speed="fast"), target)
                msg = action[0]
            except Exception as e:
                msg = "没有成功：%s" % e
            self.q.put(("quick_done", msg, (time.perf_counter() - t0) * 1000.0))

        threading.Thread(target=work, daemon=True).start()

    def _sync_entry_host(self):
        rect = self.hud.entry_rect()
        if rect != getattr(self, "_host_rect", None):
            self._host_rect = rect
            x, y, w, h = rect
            self.root.geometry("%dx%d+%d+%d" % (w, h, x, y))

    def _focus_entry(self):
        self.root.lift()
        self.root.focus_force()
        self.entry.focus_set()

    def _show_voice(self):
        self._clear_reply()
        self._set_mode("voice")
        self.root.withdraw()

    def _collapse_to_orb(self):
        self._clear_reply()
        self._set_mode("orb")
        self.root.withdraw()

    def _show_window(self):
        """唤起热键 / 托盘左键：打开输入胶囊；已经打开且空闲时收起。"""
        if self._mode == "composer" and not self._working and self.root.focus_get() is self.entry:
            self._collapse_to_orb()
            return
        if self._voice_active:
            self._voice_cancelled = True
            self._cancel_voice_listen()
        self._clear_reply()
        self._show_composer()

    def _schedule_auto_orb(self, ms=None):
        self._cancel_auto_orb()
        if self._auto_orb and self._mode != "orb":
            self._auto_job = self.root.after(int(ms if ms is not None else self._auto_orb_ms), self._auto_orb_fire)

    def _auto_orb_fire(self):
        self._auto_job = None
        if self._working or self._voice_active or self._expanded or self._confirm is not None:
            return
        if self._entry_text().strip() and self.root.focus_get() is self.entry:
            self._schedule_auto_orb()
            return
        self._collapse_to_orb()

    def _poke_activity(self):
        if self._expanded and not self._working and self._confirm is None:
            self._clear_reply()
        self._schedule_auto_orb()

    # ------------------------------------------------------------ 回答气泡
    def _show_reply(self, text):
        if self._mode == "orb":
            self._set_mode("voice" if self._current_from_voice else "composer")
        self.hud.reply, self.hud.buttons = text, ()
        self._cancel_reply_job()
        ms = int(max(5000, min(20000, 2500 + 130 * len(text))))
        self._reply_job = self.root.after(ms, self._reply_expired)

    def _reply_expired(self):
        self._reply_job = None
        self.hud.reply = None
        self._schedule_auto_orb(900)

    def _cancel_reply_job(self):
        if self._reply_job is not None:
            self.root.after_cancel(self._reply_job)
            self._reply_job = None

    def _clear_reply(self):
        self._cancel_reply_job()
        if self._confirm is None:
            self.hud.reply = None

    def _show_confirm(self, text, box, ev):
        """敏感操作：在 HUD 里问「允许 / 拒绝」。急停或关闭按拒绝处理。"""
        if self._mode == "orb":
            self._set_mode("composer")
        self._cancel_reply_job()
        self._confirm = (box, ev)
        self.hud.reply = text
        self.hud.buttons = (("deny", "拒绝", False), ("allow", "允许", True))

    def _answer_confirm(self, allowed):
        if self._confirm is None:
            return
        box, ev = self._confirm
        self._confirm = None
        self.hud.reply, self.hud.buttons = None, ()
        box["result"] = bool(allowed)
        ev.set()

    # ------------------------------------------------------------ 每帧
    def _tick(self):
        hud = self.hud
        delay = 60
        try:
            if self._confirm is not None and self.stop_event.is_set():
                self._answer_confirm(False)
            if self._mode == "composer":
                self._sync_entry_host()
            hud.focused = self._mode == "composer" and self.root.focus_get() is self.entry
            hud.text = self.entry.get()
            fg = user_guard.foreground()
            if fg and fg not in self._own_hwnds:
                self._target = fg
            if hud.focused and not self._working:
                self._poll_prefetch(hud.text.strip())
            hud.cursor = self.entry.index("insert")
            hud.sel = ((self.entry.index("sel.first"), self.entry.index("sel.last"))
                       if self.entry.selection_present() else None)
            hud.working = self._working
            hud.status = self.status_var.get() if (self._working or self._voice_active) else None
            if self._voice_active:
                hud.energy = min(1.0, self._mic_level * 2.2)
            else:
                hud.energy = 1.0 if self._working or self._speaking() else 0.0
            delay = hud.tick()
        except tk.TclError:
            pass
        self._tick_job = self.root.after(delay, self._tick)

    def _speaking(self):
        return self._tts_thread is not None and self._tts_thread.is_alive()

    def _update_header(self):
        """设置窗保存后的回调；HUD 每帧自取状态，这里无事可做。"""

    def _set_mic_visual(self, active):
        self._voice_active = bool(active)
        if not active:
            self._mic_level = 0.0
            self._schedule_auto_orb()

    # ------------------------------------------------------------ HUD 点击
    def _on_hud_click(self, name, button):
        if button == 2:
            if name == "orb":
                self._show_window()
            else:
                self._popup_menu()
        elif name == "orb" or name == "mic":
            self._on_voice_click()
        elif name == "blossom":
            if not self._working:
                self._on_voice_click()
        elif name == "entry":
            self.entry.icursor(self.hud.caret_index(user_guard.cursor_pos()[0]))
            self.entry.selection_clear()
            self._focus_entry()
            self._schedule_auto_orb()
        elif name == "stop":
            self._on_stop()
            if not self._working:
                self._collapse_to_orb()
        elif name in ("allow", "deny"):
            self._answer_confirm(name == "allow")
        elif name == "pill" and self._confirm is None and self._expanded:
            self._reply_expired()

    def _popup_menu(self):
        m = tk.Menu(self.root, tearoff=0)
        m.add_command(label="停止当前任务" if self._working else "开始说话",
                      command=self._on_stop if self._working else self._on_voice_click)
        m.add_command(label="设置", command=self._open_settings)
        m.add_command(label="打开会话记录", command=self._open_runs)
        m.add_separator()
        m.add_command(label="收起", command=self._collapse_to_orb)
        m.add_command(label="退出", command=self._on_close)
        m.tk_popup(*user_guard.cursor_pos())

    def _open_runs(self):
        d = resolve_runs_dir(self.cfg)
        os.makedirs(d, exist_ok=True)
        os.startfile(d)

    def _on_escape(self, _e=None):
        if self._working or self._voice_active:
            self._on_stop()
        elif self._entry_text():
            self.entry.delete(0, "end")
        else:
            self._collapse_to_orb()
        return "break"

    # ------------------------------------------------------------ 任务
    def _append(self, kind, text):
        """记入对话；需要用户看到的错误直接显示成气泡。"""
        if kind == "usage" or (kind == "sys" and str(text).startswith(("[rt]", "会话已保存"))):
            return
        if kind == "model":
            # 只记真正的文字；"done 答案" 属于命令行，最终由 done 事件显示
            self._last_model_text = "\n".join(parse_response(str(text))[1])
        self._view.append(kind, text)

    def _set_working(self, on):
        self._working = bool(on)
        if on:
            self._cancel_auto_orb()

    def _submit_text(self, text):
        self.entry.delete(0, "end")
        self.entry.insert(0, text)
        if self._mode == "orb":
            self._show_composer(focus=False)
        self._on_submit()

    def _on_submit(self, event=None):
        text = self._entry_text().strip()
        if not text:
            return "break"
        if self.worker is not None and self.worker.is_alive():
            if self._is_stop_word(text):
                self.entry.delete(0, "end")
                return self._on_stop()
            self._steer_task(text)
            return "break"
        self.entry.delete(0, "end")
        self._current_from_voice, self._pending_voice_submit = self._pending_voice_submit, False
        self.stop_event = threading.Event()
        self._last_model_text = ""
        self._clear_reply()
        self._pre_seen, self._pre_t, self._pre_count = "", 0.0, 0
        action = self._match_quick(text)
        if action is not None:
            self._run_quick(action, text)
            return "break"
        self._append("user_voice" if self._current_from_voice else "user", text)
        self.status_var.set("正在看屏幕")
        self._set_working(True)
        if self._video is not None:
            self._video.fps = float(self.cfg.get("stream_fps", 10))
        self.hud.bump()
        self.worker = threading.Thread(target=self._worker, args=(text,), daemon=True)
        self.worker.start()
        return "break"

    def _on_done(self, res):
        res = res or {}
        if self._video is not None:
            self._video.fps = 4.0
        final = (res.get("final_text") or "").strip()
        if final and final != self._last_model_text.strip():
            self._append("final", final)
        self._append("sys", "结束 · %s 步" % res.get("steps", "?"))
        self._set_working(False)
        self.status_var.set("")
        agent, self._agent = self._agent, None
        left = agent.pending_steer() if hasattr(agent, "pending_steer") else []
        if left and not self.stop_event.is_set():       # 收尾瞬间补的话：当作新任务接着做
            self.worker.join(timeout=1.0)
            self._submit_text("；".join(left))
            return
        if final:
            self._show_reply(final)
        else:
            self._schedule_auto_orb()
        if self.cfg.get("voice_loop", True) and self._current_from_voice and not self.stop_event.is_set():
            self._schedule_voice_followup()

    def _L(self, v):
        """逻辑 px → 物理 px。"""
        return sc(v, self.S)

    def _fp(self, pt):
        """逻辑字号 → 物理像素字号（正值，供 PIL / canvas 负数字体）。"""
        return max(6, int(round(float(pt) * self.S)))

    def _sc(self, v):
        return sc(v, self.S)

    def _pick_font(self, names):
        try:
            fams = set(tkfont.families(self.root))
        except Exception:
            fams = set()
        for n in names:
            if n in fams:
                return n
        return names[-1]

    def _entry_text(self):
        return self.entry.get()

    def _steer_task(self, text, voice_src=False):
        """任务执行中追加 / 纠正指令。"""
        steer = getattr(self._agent, "steer", None)
        if steer is None:
            self._append("sys", "当前任务不支持中途补充，请先停止")
            return
        steer(text)
        self._append("user_voice" if voice_src else "user", text)
        self.entry.delete(0, "end")
        self.status_var.set("收到，正在调整")
        self.hud.bump()

    def _worker(self, instruction):
        q = self.q

        rec = None
        if self.cfg.get("save_sessions", True):
            try:
                rec = SessionRecorder(resolve_runs_dir(self.cfg), instruction, self.cfg)
            except Exception:
                rec = None

        def log(kind, text):
            if rec is not None:
                try:
                    rec.write(kind, text)
                except Exception:
                    pass
            q.put(("log", kind, text))

        def status(text):
            q.put(("status", text))

        def overlay_show(items):
            q.put(("overlay", items))

        def viewport(rect):
            q.put(("viewport", rect))

        def confirm(text):
            ev = threading.Event()
            box = {"result": False}
            q.put(("confirm", text, box, ev))
            while not ev.wait(0.1):
                if self.stop_event.is_set():
                    return False
            return bool(box.get("result"))

        res = None
        try:
            Runner = RealtimeRun if self.cfg.get("realtime_observe", True) else AgentRun
            agent = Runner(self.cfg.copy(), log, status, overlay_show, self.stop_event,
                           confirm_cb=confirm, viewport_cb=viewport)
            agent.own_hwnds = lambda: self._own_hwnds
            agent.focus_target = lambda: user_guard.activate(self._target)
            agent.target_title, agent.target_hwnd = self._target_title, self._target_hwnd
            agent.from_voice, agent.hint = self._current_from_voice, self._early_note()
            self._early_action = None
            agent._video = self._video
            agent.prefetch, self._pre = self._pre, None
            self._agent = agent
            res = agent.run(instruction)
        except Exception as e:
            log("err", "崩溃: %r" % (e,))
            res = {"ok": False, "final_text": "", "steps": 0}
        finally:
            if rec is not None:
                try:
                    rec.finish(res or {})
                    rec.close()
                except Exception:
                    pass
        if rec is not None and rec.path:
            log("sys", "会话已保存: %s" % rec.path)
        try:
            self._tts_thread = None
            speak_flag = bool(getattr(self, "_current_from_voice", False) or self.cfg.get("tts_final"))
            if speak_flag and res and (res.get("final_text") or "").strip():
                self._tts_thread = voice.speak_async(res["final_text"].strip(),
                                                      voice=(self.cfg.get("tts_voice") or None))
        except Exception:
            pass
        q.put(("done", res))

    def _report_hotkeys(self):
        try:
            th = self._hotkey_thread
            if th is None:
                self._append("sys", "全局热键不可用；窗口内 Enter/停止 仍可操作")
                return
            res = getattr(th, "results", {}) or {}
            if not res:
                return
            names = {1: self.cfg.get("hotkey_toggle", "ctrl+alt+space"),
                     2: self.cfg.get("hotkey_stop", "ctrl+alt+end"),
                     3: self.cfg.get("hotkey_voice", "ctrl+alt+v")}
            bad = [k for k, v in res.items() if not v]
            if bad:
                self._append("sys", "热键注册失败（可能被占用）: %s —— 可在 config.json 换 hotkey_toggle / hotkey_stop / hotkey_voice"
                             % ", ".join(str(names.get(k, k)) for k in bad))
        except Exception:
            pass

    def _on_stop(self, event=None):
        if getattr(self, "_voice_active", False) or (getattr(self, "_voice_thread", None) is not None
                                                     and self._voice_thread.is_alive()):
            try:
                if getattr(self, "_voice_thread", None) is not None and self._voice_thread.is_alive():
                    voice.cancel_listen()
            except Exception:
                pass
            self._voice_cancelled = True
            self._cancel_voice_listen("已停止聆听")
            return "break"
        if self.worker is not None and self.worker.is_alive():
            self.stop_event.set()
            self.status_var.set("正在停止")
        self.hud.bump()
        return "break"

    def _on_hotkey(self, hid):
        if hid == 2:
            self.q.put(("stop", None))
        elif hid == 3:
            self.q.put(("voice_start", None))
        else:
            self.q.put(("toggle", None))

    def _on_voice_click(self):
        if getattr(self, "_voice_active", False):
            try:
                if getattr(self, "_voice_thread", None) is not None and self._voice_thread.is_alive():
                    voice.cancel_listen()
            except Exception:
                pass
            self._voice_cancelled = True
            self._cancel_voice_listen("就绪")
            return "break"
        if getattr(self, "_voice_thread", None) is not None and self._voice_thread.is_alive():
            try:
                voice.cancel_listen()
            except Exception:
                pass
            self._voice_cancelled = True
            return "break"
        self._voice_cancelled = False
        self._early_action = None
        if hasattr(self._mic_stream, "set_words"):
            self._mic_stream.set_words(self._quick.app_names() + controls.reader.names())
        self._cancel_auto_orb()
        self._show_voice()
        self._set_mic_visual(True)
        if self.cfg.get("voice_cues", True):
            try:
                voice.play_cue("start")
            except Exception:
                pass
        if self.cfg.get("voice_stream", True) and self._voice_stream_ok is not False:
            self._voice_stream_mode = True
            self.status_var.set("正在打开麦克风")
            self._start_voice_listening()
            return "break"
        self._voice_stream_mode = False
        self.status_var.set("正在听")
        self._voice_thread = threading.Thread(target=self._voice_worker_fn, daemon=True)
        self._voice_thread.start()
        return "break"

    def _start_voice_listening(self):
        if self._mic_stream is None:
            self._mic_stream = self._make_voice_stream()
        elif self._mic_stream.alive and hasattr(self._mic_stream, "open_mic"):
            if self._mic_stream.ready.is_set():
                try:
                    self._mic_stream.open_mic()
                except Exception:
                    self.q.put(("voice_stream_failed", None))
                    return False
            else:
                self._mic_stream.mic_on_start = True        # 模型还在加载：加载完自动开麦克风
        self._voice_wait_t0 = time.monotonic()
        if self._mic_stream.alive:
            if self._mic_stream.ready.is_set():
                self.q.put(("voice_stream_ready", None))
            else:
                self._poll_mic_ready()
            return True
        if not self._mic_stream.start():
            self.q.put(("voice_stream_failed", None))
            return False
        self._poll_mic_ready()
        return True

    def _poll_mic_ready(self):
        ms = self._mic_stream

        def check():
            self._voice_wait_job = None
            if not getattr(self, "_voice_active", False):
                return
            if ms is not None and ms.ready.is_set():
                self.q.put(("voice_stream_ready", None))
                return
            wait_s = float(self.cfg.get("voice_ready_timeout_s", 14) or 14)
            if ms is None or (not ms.alive) or (time.monotonic() - self._voice_wait_t0) > wait_s:
                self.q.put(("voice_stream_failed", None))
                return
            self._voice_wait_job = self.root.after(120, check)

        self._voice_wait_job = self.root.after(120, check)

    def _mic_on_level(self, level, raw):
        self._mic_level = float(level)
        now = time.monotonic()
        if (getattr(self, "_voice_active", False) and level >= 0.12
                and now - getattr(self, "_last_voice_activity", 0.0) > 0.7):
            self._last_voice_activity = now
            self.q.put(("voice_activity", None))

    def _mic_on_partial(self, text):
        if getattr(self, "_voice_active", False):
            self.q.put(("voice_partial", text))

    def _mic_on_start(self):
        """开口了。任务进行中：先停住还没做的动作，听清楚再决定；否则趁说话的工夫把按钮读好。"""
        if self._voice_active:
            self.q.put(("voice_begin", None))
        if not self._voice_active and self._mode == "voice" and self._working and not self._speaking():
            hold = getattr(self._agent, "hold", None)
            if hold is not None:
                hold(True)
                self.q.put(("status", "在听你说"))

    def _mic_on_utterance(self, text, conf):
        if self._voice_active:
            if text:                                # 没听出字的杂音不打断聆听
                self.q.put(("voice_text", text))
        elif self._mode == "voice" and self._working and (quick.is_filler(text) or self._speaking()):
            hold = getattr(self._agent, "hold", None)
            if hold is not None:
                hold(False)                         # 「嗯」「好的」或自己的朗读声：接着做
        elif self._mode == "voice" and self._working:
            self.q.put(("voice_steer", text))       # 执行中继续听：随时补充、纠正或喊停

    def _arm_voice_timeout(self):
        self._cancel_voice_timeout()
        sec = max(1, int(self.cfg.get("voice_listen_seconds", 8)))

        def fire():
            self._voice_timeout_job = None
            if getattr(self, "_voice_active", False):
                self.q.put(("voice_text", ""))

        try:
            self._voice_timeout_job = self.root.after(sec * 1000, fire)
        except Exception:
            self._voice_timeout_job = None

    def _cancel_voice_timeout(self):
        if self._voice_timeout_job is not None:
            try:
                self.root.after_cancel(self._voice_timeout_job)
            except Exception:
                pass
            self._voice_timeout_job = None
        if self._voice_wait_job is not None:
            try:
                self.root.after_cancel(self._voice_wait_job)
            except Exception:
                pass
            self._voice_wait_job = None

    def _cancel_voice_listen(self, status_text=None):
        self._cancel_voice_timeout()
        self._set_mic_visual(False)
        if status_text is not None:
            self.status_var.set(status_text)

    def _voice_worker_fn(self):
        text = ""
        try:
            text = voice.listen(int(self.cfg.get("voice_listen_seconds", 8)))
        except Exception:
            text = ""
        self.q.put(("voice_text", text))

    def _handle_voice_text(self, raw):
        was_voice = bool(getattr(self, "_voice_active", False))
        cancelled = bool(getattr(self, "_voice_cancelled", False))
        self._voice_cancelled = False
        try:
            self._cancel_voice_timeout()
        except Exception:
            pass
        self._set_mic_visual(False)
        if was_voice and self.cfg.get("voice_cues", True):
            try:
                voice.play_cue("end")
            except Exception:
                pass
        if cancelled and not str(raw or "").strip():
            self.status_var.set("就绪")
            return
        text = " ".join(str(raw or "").split()).strip()
        busy = self.worker is not None and self.worker.is_alive()
        if not text:
            if busy:
                self._append("sys", "未识别到语音（任务仍在进行；说“停止”可急停）")
            else:
                self._show_reply("没有听清，点花球再说一次")
            return
        norm = text.strip("。！!？?，,. ~").lower()
        if norm in self._STOP_WORDS:
            self._append("sys", "语音指令: %s → 急停" % text)
            self._on_stop()
            return
        if busy:
            self._steer_task(text, voice_src=True)
            return
        try:
            self.entry.delete(0, "end")
            self.entry.insert(0, text)
        except Exception:
            pass
        self._pending_voice_submit = True
        self._on_submit()

    def _schedule_voice_followup(self):
        if getattr(self, "_voice_thread", None) is not None and self._voice_thread.is_alive():
            return

        def poll(n=0):
            try:
                if self.stop_event.is_set():
                    return
            except Exception:
                pass
            t = getattr(self, "_tts_thread", None)
            try:
                alive = bool(t is not None and t.is_alive())
            except Exception:
                alive = False
            if alive and n < 240:
                self.root.after(150, lambda: poll(n + 1))
                return
            self.root.after(180, self._on_voice_click)

        self.root.after(450, poll)

    def _cancel_auto_orb(self):
        if self._auto_job is not None:
            try:
                self.root.after_cancel(self._auto_job)
            except Exception:
                pass
            self._auto_job = None

    def _open_settings(self):
        try:
            return settings_ui.open_settings(self)
        except Exception:
            return None

    def run(self):
        self.root.mainloop()

    # ------------------------------------------------------------ 事件队列
    def _drain(self):
        try:
            while True:
                ev = self.q.get_nowait()
                kind = ev[0]
                if kind == "log":
                    self._append(ev[1], ev[2])
                elif kind == "status":
                    if self._working and not self.stop_event.is_set():
                        self.status_var.set(str(ev[1]).rstrip("…"))
                elif kind == "hud":
                    self._on_hud_click(ev[1], ev[2])
                elif kind == "overlay":
                    if self.cfg.get("show_annotations", True):
                        self.overlay.show(ev[1])
                elif kind == "viewport":
                    self.overlay.set_rect(*ev[1])
                elif kind == "confirm":
                    self._show_confirm(ev[1], ev[2], ev[3])
                elif kind == "done":
                    self._on_done(ev[1])
                elif kind == "stop":
                    self._on_stop()
                elif kind == "toggle":
                    self._show_window()
                elif kind == "settings":
                    self._open_settings()
                elif kind == "voice_start":
                    self._on_voice_click()
                elif kind == "voice_partial":
                    if self._voice_active and str(ev[1]).strip():
                        self.status_var.set(str(ev[1])[-26:])
                        self._early_act(str(ev[1]))
                elif kind == "voice_begin":
                    self._warm_controls()
                elif kind == "voice_stream_ready":
                    self._voice_stream_ok = True
                    if self._voice_active:
                        self.status_var.set("正在听")
                        self._arm_voice_timeout()
                elif kind == "voice_activity":
                    if self._voice_active and self._mic_stream is not None and self._mic_stream.ready.is_set():
                        self._arm_voice_timeout()
                elif kind == "voice_stream_failed":
                    self._voice_stream_ok = False
                    if self._voice_active:
                        self._voice_stream_mode = False
                        self._append("sys", "实时麦克风流不可用，已回退一次性听写")
                        self.status_var.set("正在听")
                        self._voice_thread = threading.Thread(target=self._voice_worker_fn, daemon=True)
                        self._voice_thread.start()
                elif kind == "voice_settled":
                    if self._voice_active:
                        self._early_act(ev[1], settled=True)
                        self._start_prefetch(ev[1])
                elif kind == "voice_steer":
                    if self._working:
                        self._on_stop() if self._is_stop_word(ev[1]) else self._steer_task(ev[1], voice_src=True)
                elif kind == "quick_done":
                    self._append("final", ev[1])
                    self._show_reply(ev[1])
                    self._cancel_reply_job()
                    self._reply_job = self.root.after(1600, self._reply_expired)
                    if self.cfg.get("voice_loop", True) and self._current_from_voice:
                        self._schedule_voice_followup()
                elif kind == "voice_text":
                    self._handle_voice_text(ev[1])
                elif kind == "tray_exit":
                    self._on_close()
                    return
        except queue.Empty:
            pass
        self._drain_job = self.root.after(30, self._drain)

    def _on_close(self):
        self.stop_event.set()
        self._working = False
        self._standby(False)
        self._answer_confirm(False)
        for job in (getattr(self, "_tick_job", None), getattr(self, "_drain_job", None),
                    self._auto_job, self._reply_job):
            if job is not None:
                self.root.after_cancel(job)
        self._cancel_voice_timeout()
        for closer in (getattr(self._open_dropdown, "close", None), getattr(self._settings_win, "close", None),
                       self.overlay.clear, getattr(self.tray, "stop", None),
                       getattr(self._mic_stream, "stop", None), self.hud.destroy):
            if closer is not None:
                try:
                    closer()
                except Exception:
                    pass
        self.root.destroy()
