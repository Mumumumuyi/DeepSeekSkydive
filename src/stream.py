# -*- coding: utf-8 -*-
"""实时连续流内核：连续屏幕视频流 + 连续麦克风/音频流。

DeepSeek /v1/messages 是文本 + 图片的回合制接口，所以把「流」做在本地：

- VideoStream：独立线程按 stream_fps 连续抓屏（mss，仅 PIL+numpy，不引 cv2）→ 缩到 stream_width
  编 JPEG → 帧环形缓冲；同时做变化检测（64×36 灰度差 → motion 0..1 + changed bbox）；
  `latest()` 始终是「当下最新帧」，模型请求发起瞬间取帧（不再提前抓一张旧图），
  命令执行后可用 `wait_newer(sent_seq)` 等到动作后的新帧 → 采集与推理/执行流水线重叠。
- MicrophoneStream：常驻 PowerShell + System.Speech 持续听写（RecognizeAsync Multiple，C# 事件直写
  stdout JSON 行）：level(真实麦克风电平 20Hz) / hyp(部分转写) / rec(成句) / ready / error。
  用途：真实麦克风电平驱动 Blossom orb、
  聆听时实时字幕、语音成句直接提交/打断（语音对话）。进程常驻，一次启动后可反复聆听。
- SystemAudioStream：可选系统音频回环采集（ffmpeg dshow → s16le mono → RMS 电平 0..1）。
  本机若没有「立体声混音 / virtual-audio-capturer」等回环输入（dshow 只列麦克风）则 alive=False，不阻塞。

所有类都可注入 fake（frame_fn / spawn / feed_line）→ 离线单元测试。
"""
import base64
import collections
import io
import json
import math
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass

import numpy as np
from PIL import Image

from capture import ScreenShot, _new_sct
from motion import Meter

CREATE_NO_WINDOW = 0x08000000
POWERSHELL = shutil.which("powershell") or "powershell"


# ---------------------------------------------------------------- 连续视频流
@dataclass
class StreamFrame:
    seq: int
    ts: float              # 抓帧完成时刻（time.time()）
    shot: ScreenShot
    motion: float = 0.0    # 与上一帧的灰度平均差 / 255（0..1）
    bbox: tuple = None     # 变化区域 (x, y, w, h) 画面像素；None=无显著变化
    thumb: object = None   # 160×90 灰度图（int16），用于跨帧比较
    changed: int = 0       # 与上一帧相比变化的 thumb 格子数


_THUMB = (160, 90)
_QUIET_CELLS = 3           # 变化格子不超过它就算安静（光标闪烁、时钟跳秒）


def change_between(a, b):
    """两帧之间变化的区域 (x1,y1,x2,y2)，0..1000 归一化；无变化返回 ()；无法比较返回 None。"""
    if a is None or b is None or a.thumb is None or b.thumb is None:
        return None
    if a.shot.desktop_rect() != b.shot.desktop_rect():
        return None
    ys, xs = np.where(np.abs(b.thumb - a.thumb) > 4)
    if len(xs) == 0:
        return ()
    w, h = _THUMB
    return (int(xs.min() * 1000 / w), int(ys.min() * 1000 / h),
            int((xs.max() + 1) * 1000 / w), int((ys.max() + 1) * 1000 / h))


def reaction(a, b, before, now, point):
    """点击前后两帧，被点程序的反应：'none' 没变 / 'local' 只有落点附近变了（悬停变色、复选框）/ 'window' 有实质变化。
    before / now：点击前后该程序露在屏幕上的格子（90×160 布尔网格）；None = 整屏。point：桌面坐标落点。"""
    if change_between(a, b) is None:
        return "window"                         # 换了显示器 / 无法比较：不做限制
    ox, oy, sw, sh = a.shot.desktop_rect()
    w, h = _THUMB
    diff = np.abs(b.thumb - a.thumb) > 4
    if before is not None and now is not None:
        before, now = np.asarray(before, bool), np.asarray(now, bool)
        if (now & ~before & diff).sum() > 12:
            return "window"                     # 它自己弹出了新窗口 / 菜单
        inner = before & now
        for ax in (0, 1):                       # 去掉边缘一圈：那里混着旁边窗口的像素
            inner = inner & np.roll(inner, 1, ax) & np.roll(inner, -1, ax)
        diff = diff & inner
    ys, xs = np.where(diff)
    if len(xs) <= 1:
        return "none"
    px, py = (point[0] - ox) * w / sw, (point[1] - oy) * h / sh
    near = (np.abs(xs - px) <= 0.075 * w) & (np.abs(ys - py) <= 0.06 * h)
    return "local" if near.all() else "window"


def changed_fraction(a, b):
    """两帧之间变化面积占比 0..1；无法比较返回 1。"""
    if change_between(a, b) is None:
        return 1.0
    return float((np.abs(b.thumb - a.thumb) > 4).mean())


def same_around(a, b, x, y, margin=45):
    """(x, y)（0..1000）附近这一小块在两帧里是否一样。margin 约为屏幕的 4.5%。"""
    if change_between(a, b) is None:
        return False
    w, h = _THUMB
    xs = slice(max(0, int((x - margin) * w / 1000)), int((x + margin) * w / 1000) + 1)
    ys = slice(max(0, int((y - margin) * h / 1000)), int((y + margin) * h / 1000) + 1)
    return not (np.abs(b.thumb[ys, xs] - a.thumb[ys, xs]) > 4).any()


class VideoStream:
    """连续屏幕视频流：后台线程按 fps 持续抓帧 → JPEG 帧环；latest() 永远是最新一帧。"""

    def __init__(self, monitor=1, fps=10.0, width=960, quality=65, frame_fn=None,
                 on_frame=None, max_frames=12, adaptive_encode=True, coord_space=0):
        self.adaptive_encode = bool(adaptive_encode)
        self.coord_space = int(coord_space)
        self._last_jpeg = None           # (raw_jpg, 缩放后的像素字节, (ox, oy, sw_, sh_))
        self._last_full = None           # (原分辨率 PIL 图, ox, oy)，供 crop_frame 放大局部
        self._prev_thumb = None
        self.monitor = monitor
        self.fps = max(1.0, float(fps))
        self.width = max(160, int(width))
        self.quality = max(20, min(95, int(quality)))
        self._frame_fn = frame_fn          # 测试注入：返回 RGB ndarray（或 (rgb, origin, origin, sw, sh)）
        self.on_frame = on_frame
        self._max_frames = max(2, int(max_frames))
        self._frames = collections.deque(maxlen=self._max_frames)
        self._latest = None
        self._seq = 0
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._stop = threading.Event()
        self._thread = None
        self._sct = None
        self._mon = None
        self._prev_small = None
        self._t_start = 0.0
        self._stats = {"frames": 0, "fps": 0.0, "motion_last": 0.0, "errors": 0,
                       "encodes": 0, "reused": 0}

    # ---- 采集 ----
    def _grab_raw(self):
        if self._frame_fn is not None:
            out = self._frame_fn()
            if isinstance(out, tuple):
                rgb, ox, oy, sw_, sh_ = out
            else:
                rgb = out
                h, w = rgb.shape[:2]
                ox = oy = 0
                sw_, sh_ = w, h
            img = Image.fromarray(np.ascontiguousarray(np.asarray(rgb, dtype=np.uint8)), "RGB")
            return img, int(ox), int(oy), int(sw_), int(sh_)
        if self._sct is None:
            self._sct = _new_sct()
            mons = self._sct.monitors
            idx = int(self.monitor)
            if idx < 0 or idx >= len(mons):
                idx = 1
            self._mon = mons[idx]
        raw = self._sct.grab(self._mon)
        img = Image.frombytes("RGB", (raw.width, raw.height), raw.bgra, "raw", "BGRX")
        return img, int(self._mon.get("left", 0)), int(self._mon.get("top", 0)), int(raw.width), int(raw.height)

    def capture_once(self):
        """同步抓一帧并处理（也可用于单帧调试）；返回 StreamFrame。
        adaptive_encode=True 时：缩放后的像素逐字节相同才复用上一帧 JPEG 字节，只推进 seq/ts（省编码 CPU）。"""
        t_grab = time.time()             # 帧时间 = 抓屏开始时刻（不含编码耗时）
        full, ox, oy, sw_, sh_ = self._grab_raw()
        w, h = full.size
        img = full
        pw = min(self.width, w)
        ph = max(1, int(round(h * pw / float(w))))
        if (pw, ph) != (w, h):
            img = img.resize((pw, ph), Image.BILINEAR)
        small = np.asarray(img.resize((64, 36), Image.BILINEAR).convert("L"), dtype=np.float32)
        thumb = np.asarray(img.resize(_THUMB, Image.BILINEAR).convert("L"), dtype=np.int16)
        changed = 0 if self._prev_thumb is None else int((np.abs(thumb - self._prev_thumb) > 4).sum())
        self._prev_thumb = thumb
        motion = 0.0
        bbox = None
        if self._prev_small is not None and self._prev_small.shape == small.shape:
            diff = np.abs(small - self._prev_small)
            motion = float(diff.mean() / 255.0)
            if motion > 0.0006:
                ys, xs = np.where(diff > 9.0)
                if len(xs) >= 6:
                    x0, x1 = int(xs.min()), int(xs.max()) + 1
                    y0, y1 = int(ys.min()), int(ys.max()) + 1
                    bbox = (int(x0 * pw / 64.0), int(y0 * ph / 36.0),
                            max(1, int((x1 - x0) * pw / 64.0)), max(1, int((y1 - y0) * ph / 36.0)))
        reused = False
        pixels = img.tobytes() if self.adaptive_encode else None
        geom = (ox, oy, sw_, sh_)
        # 不能用灰度均差判静止：小输入框里多几个字的均差低于任何安全阈值，会把旧图当新图发给模型
        if (self.adaptive_encode and self._last_jpeg is not None
                and self._last_jpeg[2] == geom and self._last_jpeg[1] == pixels):
            raw_jpg = self._last_jpeg[0]
            reused = True
        else:
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=self.quality)
            raw_jpg = buf.getvalue()
            self._last_jpeg = (raw_jpg, pixels, geom)
        self._prev_small = small
        shot = ScreenShot(
            data=base64.b64encode(raw_jpg).decode("ascii"),
            picture_w=pw, picture_h=ph, screen_w=sw_, screen_h=sh_,
            jpeg_bytes=len(raw_jpg), origin_x=ox, origin_y=oy, coord_space=self.coord_space)
        with self._cond:
            self._seq += 1
            self._last_full = (full, ox, oy)
            fr = StreamFrame(self._seq, t_grab, shot, motion, bbox, thumb, changed)
            self._frames.append(fr)
            self._latest = fr
            self._stats["frames"] = self._seq
            self._stats["motion_last"] = motion
            if reused:
                self._stats["reused"] = int(self._stats.get("reused", 0)) + 1
            else:
                self._stats["encodes"] = int(self._stats.get("encodes", 0)) + 1
            self._cond.notify_all()
        if self.on_frame is not None:
            try:
                self.on_frame(fr)
            except Exception:
                pass
        return fr

    def _run(self):
        self._t_start = time.time()
        while not self._stop.is_set():
            t0 = time.time()
            period = 1.0 / self.fps             # fps 可在运行中调（待命低、执行高）
            try:
                self.capture_once()
            except Exception:
                self._stats["errors"] += 1
                self._stop.wait(0.05)
                continue
            el = time.time() - self._t_start
            if el > 0.2:
                self._stats["fps"] = round(self._seq / el, 2)
            remain = period - (time.time() - t0)
            if remain > 0:
                self._stop.wait(min(remain, 0.5))

    # ---- 控制/读取 ----
    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="VideoStream", daemon=True)
        self._thread.start()
        return self

    def latest(self):
        with self._lock:
            return self._latest

    def wait_first(self, timeout=4.0):
        deadline = time.time() + timeout
        with self._cond:
            while self._latest is None:
                left = deadline - time.time()
                if left <= 0:
                    return None
                self._cond.wait(left)
            return self._latest

    def wait_newer(self, seq, timeout=0.8):
        """等到出现 seq 之后的新帧（命令执行后用，确保拿到动作后的画面）。"""
        deadline = time.time() + timeout
        with self._cond:
            while self._latest is None or self._latest.seq <= seq:
                left = deadline - time.time()
                if left <= 0:
                    return self._latest
                self._cond.wait(left)
            return self._latest

    def wait_settled(self, after_ts, baseline=None, timeout=1.5, nochange_timeout=0.9):
        """动作在 after_ts 完成后，等界面反应并稳定下来，返回该帧（超时返回最新帧）。

        稳定 = after_ts 之后连续两帧几乎不变。若画面相对 baseline（动作前那帧）毫无变化，
        说明应用可能还没反应（例如正在启动程序），最多多等到 nochange_timeout。"""
        t0 = time.time()
        quiet, seen = 0, 0
        with self._cond:
            while not self._stop.is_set():
                fr = self._latest
                if fr is not None and fr.seq != seen and fr.ts > after_ts:
                    quiet = quiet + 1 if fr.changed <= _QUIET_CELLS else 0
                    seen = fr.seq
                    if quiet >= 2 and (change_between(baseline, fr) != ()
                                       or time.time() - t0 >= nochange_timeout):
                        return fr
                left = timeout - (time.time() - t0)
                if left <= 0:
                    return fr
                self._cond.wait(min(left, 0.2))
            return self._latest

    def crop_frame(self, rect):
        """把当前画面的一块桌面区域 (x1,y1,x2,y2) 按原分辨率裁出来当作一帧（zoom 命令）。"""
        with self._lock:
            if self._last_full is None:
                return None
            (full, ox, oy), last = self._last_full, self._latest
        x1, y1, x2, y2 = rect
        sw_, sh_ = last.shot.screen_w, last.shot.screen_h
        cw = int(min(sw_, max(320, abs(x2 - x1))))
        ch = int(min(sh_, max(200, abs(y2 - y1))))
        left = int(min(max((x1 + x2) / 2 - ox - cw / 2, 0), sw_ - cw))
        top = int(min(max((y1 + y2) / 2 - oy - ch / 2, 0), sh_ - ch))
        img = full.crop((left, top, left + cw, top + ch))
        k = min(self.width / float(cw), 2.0)
        img = img.resize((max(1, int(cw * k)), max(1, int(ch * k))), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=max(80, self.quality))
        raw = buf.getvalue()
        shot = ScreenShot(data=base64.b64encode(raw).decode("ascii"), picture_w=img.size[0],
                          picture_h=img.size[1], screen_w=cw, screen_h=ch, jpeg_bytes=len(raw),
                          origin_x=ox + left, origin_y=oy + top, coord_space=self.coord_space)
        return StreamFrame(last.seq, last.ts, shot)

    def recent(self, n=8):
        with self._lock:
            return list(self._frames)[-int(n):]

    def stats(self):
        with self._lock:
            s = dict(self._stats)
            s["seq"] = self._seq
            return s

    def stop(self):
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        try:
            with self._cond:
                self._cond.notify_all()
        except Exception:
            pass
        try:
            if self._sct is not None:
                self._sct.close()
        except Exception:
            pass
        self._sct = None


# ---------------------------------------------------------------- 连续麦克风流
_MIC_STREAM_PS = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech
$code = @'
using System;
using System.Speech.Recognition;
public class DS_MicStream {
    static string J(string s) {
        return "\"" + s.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\r", "").Replace("\n", "\\n") + "\"";
    }
    public static void Run() {
        try {
            var r = new SpeechRecognitionEngine();
            r.SetInputToDefaultAudioDevice();
            r.LoadGrammar(new DictationGrammar());
            r.AudioLevelUpdated += (s, e) => {
                try { Console.WriteLine("{\"type\":\"level\",\"v\":" + e.AudioLevel + "}"); } catch {}
            };
            r.SpeechHypothesized += (s, e) => {
                try { var t = e.Result != null ? e.Result.Text : null;
                      if (!string.IsNullOrEmpty(t)) Console.WriteLine("{\"type\":\"hyp\",\"text\":" + J(t) + "}"); } catch {}
            };
            r.SpeechRecognized += (s, e) => {
                try { if (e.Result != null && !string.IsNullOrEmpty(e.Result.Text))
                      Console.WriteLine("{\"type\":\"rec\",\"text\":" + J(e.Result.Text) + ",\"conf\":" + e.Result.Confidence.ToString(System.Globalization.CultureInfo.InvariantCulture) + "}"); } catch {}
            };
            r.RecognizeAsync(RecognizeMode.Multiple);
            Console.WriteLine("{\"type\":\"ready\"}");
            Console.Out.Flush();
            System.Threading.Thread.Sleep(System.Threading.Timeout.Infinite);
        } catch (Exception ex) {
            Console.WriteLine("{\"type\":\"error\",\"msg\":" + J(ex.Message) + "}");
            Console.Out.Flush();
        }
    }
}
'@
Add-Type -TypeDefinition $code -ReferencedAssemblies System.Speech
[DS_MicStream]::Run()
"""


class MicrophoneStream:
    """常驻麦克风流：真实电平（20Hz）+ 部分转写（hyp）+ 成句（rec）。
    一次启动进程常驻；stop() 才结束。可注入 spawn / 用 feed_line 离线喂事件。"""

    def __init__(self, on_level=None, on_partial=None, on_utterance=None, on_ready=None,
                 spawn=None, echo=print):
        self.on_level = on_level
        self.on_partial = on_partial
        self.on_utterance = on_utterance
        self.on_ready = on_ready
        self._spawn = spawn
        self._echo = echo
        self.level = 0.0          # 平滑后 0..1（Meter attack/release）
        self.raw_level = 0.0      # 最近一次原始电平 0..1
        self.partial = ""
        self.utterance_seq = 0
        self.utterances = collections.deque(maxlen=32)
        self.counts = {"level": 0, "hyp": 0, "rec": 0, "ready": 0, "error": 0}
        self.last_error = ""
        self.alive = False
        self.ready = threading.Event()
        self._proc = None
        self._reader = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._meter = Meter()
        self._last_level_ts = time.time()

    # ---- 生命周期 ----
    def start(self):
        if self.alive:
            return True
        try:
            if self._spawn is not None:
                proc = self._spawn()
            else:
                proc = subprocess.Popen(
                    [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", _MIC_STREAM_PS],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW)
        except Exception as e:
            self.last_error = repr(e)
            self.alive = False
            return False
        if proc is None:
            self.alive = False
            return False
        self._proc = proc
        self.alive = True
        self._stop.clear()
        self._reader = threading.Thread(target=self._read_loop, name="MicStream", daemon=True)
        self._reader.start()
        return True

    def _read_loop(self):
        proc = self._proc
        try:
            out = getattr(proc, "stdout", None)
            if out is None:
                return
            for raw in out:
                if self._stop.is_set():
                    break
                if isinstance(raw, bytes):
                    line = raw.decode("utf-8", errors="ignore").strip()
                else:
                    line = str(raw).strip()
                if line:
                    self.feed_line(line)
        except Exception as e:
            self.last_error = repr(e)
        finally:
            self.alive = False

    def stop(self):
        self._stop.set()
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
        self.alive = False
        self.ready.clear()

    # ---- 事件解析（测试可直接喂行）----
    def feed_line(self, line):
        try:
            obj = json.loads(line)
        except Exception:
            return False
        typ = obj.get("type")
        if typ == "level":
            now = time.time()
            dt = max(0.0, min(0.5, now - self._last_level_ts))
            self._last_level_ts = now
            raw = max(0.0, min(1.0, float(obj.get("v", 0)) / 100.0))
            raw = min(1.0, raw * 1.25)
            self.raw_level = raw
            self.level = self._meter.step(raw, dt) if dt > 0 else self._meter.step(raw, 0.05)
            self.counts["level"] += 1
            if self.on_level is not None:
                try:
                    self.on_level(self.level, raw)
                except Exception:
                    pass
            return True
        if typ == "hyp":
            text = str(obj.get("text") or "").strip()
            if text:
                self.partial = text
                self.counts["hyp"] += 1
                if self.on_partial is not None:
                    try:
                        self.on_partial(text)
                    except Exception:
                        pass
            return True
        if typ == "rec":
            text = str(obj.get("text") or "").strip()
            if not text:
                return True
            conf = obj.get("conf", 0.0)
            with self._lock:
                self.utterance_seq += 1
                seq = self.utterance_seq
                self.utterances.append((seq, text, conf))
            self.partial = ""
            self.counts["rec"] += 1
            if self.on_utterance is not None:
                try:
                    self.on_utterance(text, conf)
                except Exception:
                    pass
            return True
        if typ == "ready":
            self.counts["ready"] += 1
            self.ready.set()
            if self.on_ready is not None:
                try:
                    self.on_ready()
                except Exception:
                    pass
            return True
        if typ == "error":
            self.last_error = str(obj.get("msg") or "")
            self.counts["error"] += 1
            return True
        return False

    def speaking(self, threshold=0.06):
        return self.level >= threshold

    def pop_utterance(self):
        try:
            return self.utterances.popleft()
        except Exception:
            return None


# ---------------------------------------------------------------- 可选系统音频回环
class SystemAudioStream:
    """系统音频回环采集（可选）：ffmpeg dshow 抓音频设备 → s16le 16k mono → RMS 电平 0..1。
    本机 dshow 无立体声混音/虚拟回环设备时 configure(device='') → start() 返回 False（alive=False）。
    有设备（Stereo Mix / virtual-audio-capturer / VoiceMeeter 等）时把设备名填进 config
    `stream_system_audio_device` 即可把系统播放的声音也变成实时电平（未来可再接 ASR/音频上行）。"""

    def __init__(self, device="", on_level=None, spawn=None, rate=16000, chunk_ms=100):
        self.device = str(device or "").strip()
        self.on_level = on_level
        self._spawn = spawn
        self.rate = int(rate)
        self.chunk_ms = int(chunk_ms)
        self.level = 0.0
        self.alive = False
        self.last_error = ""
        self._proc = None
        self._reader = None
        self._stop = threading.Event()
        self._meter = Meter()

    def start(self):
        if not self.device and self._spawn is None:
            self.alive = False
            return False
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        args = [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "dshow",
                "-i", "audio=" + self.device, "-ac", "1", "-ar", str(self.rate), "-f", "s16le", "-"]
        try:
            self._proc = self._spawn() if self._spawn is not None else subprocess.Popen(
                args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW, bufsize=0)
        except Exception as e:
            self.last_error = repr(e)
            self.alive = False
            return False
        if self._proc is None:
            self.alive = False
            return False
        self.alive = True
        self._stop.clear()
        self._reader = threading.Thread(target=self._read_loop, name="SystemAudio", daemon=True)
        self._reader.start()
        return True

    def _read_loop(self):
        proc = self._proc
        nbytes = max(2, int(self.rate * 2 * self.chunk_ms / 1000.0))
        out = getattr(proc, "stdout", None)
        if out is None:
            return
        dt_chunk = max(0.02, self.chunk_ms / 1000.0)
        try:
            while not self._stop.is_set():
                data = out.read(nbytes)
                if not data:
                    break
                if len(data) % 2:
                    data = data[:-1]
                pcm = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
                if pcm.size == 0:
                    continue
                rms = float(np.sqrt(np.mean(pcm * pcm)))
                raw = max(0.0, min(1.0, rms * 4.0))
                self.level = self._meter.step(raw, dt_chunk)
                if self.on_level is not None:
                    try:
                        self.on_level(self.level, raw)
                    except Exception:
                        pass
        except Exception as e:
            self.last_error = repr(e)
        finally:
            self.alive = False

    def stop(self):
        self._stop.set()
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
        self.alive = False


# ---------------------------------------------------------------- 系统音频回环（WASAPI loopback / soundcard）
class LoopbackAudioStream:
    """系统播放声音的回环采集：
    soundcard（WASAPI loopback）抓默认扬声器输出 → 16k mono RMS 电平 0..1（Meter 平滑）。
    DeepSeek 通道下把 system_level 写进实时观察文本；
    可注入 soundcard_mod 做离线测试；默认设备不可用时 alive=False 优雅降级。"""

    def __init__(self, on_level=None, samplerate=16000, chunk_ms=100, device=None,
                 soundcard_mod=None):
        self.on_level = on_level
        self.samplerate = int(samplerate)
        self.chunk_ms = int(chunk_ms)
        self.device = device
        self._sc_mod = soundcard_mod
        self.level = 0.0
        self.raw_level = 0.0
        self.alive = False
        self.last_error = ""
        self.device_name = ""
        self.counts = {"level": 0}
        self._mic = None
        self._thread = None
        self._stop = threading.Event()
        self._meter = Meter()

    def _pick_loopback(self, sc):
        if self.device:
            return sc.get_microphone(id=str(self.device), include_loopback=True)
        spk = None
        try:
            spk = sc.default_speaker()
        except Exception:
            spk = None
        if spk is not None:
            try:
                loop = sc.get_microphone(id=str(spk.id), include_loopback=True)
                if getattr(loop, "isloopback", False):
                    return loop
            except Exception:
                pass
        cands = []
        try:
            for m in sc.all_microphones(include_loopback=True):
                if getattr(m, "isloopback", False):
                    cands.append(m)
        except Exception:
            cands = []
        if not cands:
            return None
        if spk is not None and getattr(spk, "name", ""):
            for m in cands:
                if spk.name in getattr(m, "name", ""):
                    return m
        return cands[0]

    def start(self):
        if self.alive:
            return True
        sc = self._sc_mod
        if sc is None:
            try:
                import soundcard as sc  # type: ignore
            except Exception as e:
                self.last_error = repr(e)
                self.alive = False
                return False
        try:
            mic = self._pick_loopback(sc)
            if mic is None:
                raise RuntimeError("no loopback device")
            self._mic = mic
            self.device_name = str(getattr(mic, "name", "") or "")
        except Exception as e:
            self.last_error = repr(e)
            self.alive = False
            return False
        self._stop.clear()
        self.alive = True
        self._thread = threading.Thread(target=self._run, name="LoopbackAudio", daemon=True)
        self._thread.start()
        return True

    def _run(self):
        mic = self._mic
        n = max(160, int(self.samplerate * self.chunk_ms / 1000.0))
        dt = max(0.02, self.chunk_ms / 1000.0)
        try:
            with mic.recorder(samplerate=self.samplerate, channels=1) as rec:
                while not self._stop.is_set():
                    data = rec.record(numframes=n)
                    x = np.asarray(data, dtype=np.float32)
                    if x.ndim > 1:
                        x = x[:, 0]
                    if x.size == 0:
                        continue
                    rms = float(np.sqrt(np.mean(x * x)))
                    raw = max(0.0, min(1.0, rms * 4.0))
                    self.raw_level = raw
                    self.level = self._meter.step(raw, dt)
                    self.counts["level"] += 1
                    if self.on_level is not None:
                        try:
                            self.on_level(self.level, raw)
                        except Exception:
                            pass
        except Exception as e:
            self.last_error = repr(e)
        finally:
            self.alive = False

    def speaking(self, threshold=0.03):
        return self.level >= threshold

    def stop(self):
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.0)
        self.alive = False
