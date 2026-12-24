# -*- coding: utf-8 -*-
"""本地离线语音识别：复用 cc-voice 项目（~/.claude-voice）的 FunASR-Nano-LLM / SenseVoice 模型。

Windows 自带的 SAPI 听写中英文都不准，所以复用 cc-voice 的离线模型与运行环境
（https://github.com/Mumumumuyi/cc-voice，sherpa-onnx）：

  1. `resolve_ccvoice()`：定位 cc-voice 根目录（默认 ~/.claude-voice）：venv python、daemon/asr.py、
     models/<model>（默认 funasr-nano-llm，回退 funasr-nano / sense-voice）。
  2. `CcVoiceRunnerClient`：常驻子进程（cc-voice venv python 跑内嵌 runner，load 模型一次 ~4-6s），
     stdin/stdout JSON 行：{"id":..,"wav":path} → {"id":..,"ok":true,"text":..,"sec":..}。
  3. `VadSegmenter`：自适应底噪 VAD —— 512 样本(32ms) 块流，近期 RMS 15 分位当底噪，
     起音 2 帧确认 + pre-roll 250ms + 尾部静音 ~800ms 断句 + 最短 250ms + 最长 12s。
  4. `CcVoiceStream`：与 `stream.MicrophoneStream` 同接口（alive/ready/start/stop/
     pop_utterance/level/speaking/partial/utterance_seq），sounddevice 16k 采集 → VAD →
     runner 识别 → on_utterance；真实 RMS 电平驱动 Blossom orb。
  5. `create_voice_stream(cfg, ...)`：`asr_engine=auto|ccvoice|sapi` 自动选 cc-voice（可用时），
     否则回退 `stream.MicrophoneStream`（SAPI 常驻听写，最后兜底）。

离线可测：VadSegmenter 纯函数；RunnerClient 可注入 spawn；CcVoiceStream 可注入 transcribe_fn。
"""
import base64
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from collections import deque

import numpy as np

import paths
from motion import Meter

CREATE_NO_WINDOW = 0x08000000
STREAM_MODEL = "x-asr-480ms"
_MODEL_FALLBACKS = ("funasr-nano-llm", "funasr-nano", "sense-voice")
_SKIP_TEXTS = ("", "[BLANK_AUDIO]", "(blank)", "blank", "。", ".", "嗯。")


class AsrError(Exception):
    pass


# ---------------------------------------------------------------- 定位 cc-voice
def resolve_ccvoice(root=None, python=None, model=None):
    """解析 cc-voice 项目路径。返回 dict：available / root / python / daemon_dir / asr_py /
    model_dir / model / error。"""
    root = os.path.expanduser(str(root or os.environ.get("CCVOICE_ROOT") or "~/.claude-voice"))
    info = {"root": root, "python": "", "daemon_dir": os.path.join(root, "daemon"),
            "asr_py": os.path.join(root, "daemon", "asr.py"),
            "model_dir": "", "model": "", "available": False, "error": ""}
    py = str(python or "").strip() or os.path.join(root, ".venv", "Scripts", "python.exe")
    info["python"] = py
    missing = []
    if not os.path.isfile(py):
        missing.append("python:" + py)
    if not os.path.isfile(info["asr_py"]):
        missing.append("asr.py")
    models_root = os.path.join(root, "models")
    wanted = str(model or "").strip()
    order = ([wanted] if wanted else []) + [m for m in _MODEL_FALLBACKS if m != wanted]
    picked = ""
    for m in order:
        if not m:
            continue
        d = os.path.join(models_root, m)
        if os.path.isdir(d) and any(f.endswith(".onnx") for f in os.listdir(d)) or (
                os.path.isdir(d) and any(f.endswith(".onnx") for f in _walk_names(d))):
            picked = m
            info["model_dir"] = d
            break
    if not picked:
        missing.append("models")
    info["model"] = picked
    if missing:
        info["error"] = "cc-voice 不可用: " + ", ".join(missing)
        return info
    info["available"] = True
    return info


def _walk_names(d):
    out = []
    for base, _dirs, files in os.walk(d):
        for f in files:
            if f.endswith(".onnx"):
                out.append(os.path.relpath(os.path.join(base, f), d))
        if out:
            break
    return out


# ---------------------------------------------------------------- 内嵌 runner（用 cc-voice venv python 跑）
_RUNNER_SOURCE = r'''# -*- coding: utf-8 -*-
"""DeepSeek Skydive × cc-voice 识别 runner（由 cc-voice venv python 运行；load 模型一次常驻）。"""
import argparse
import json
import sys
import time
import wave

import numpy as np


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdin.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--daemon-dir", required=True)
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--language", default="auto")
    ap.add_argument("--hotwords", default="")
    ap.add_argument("--once", default="")
    a = ap.parse_args()
    sys.path.insert(0, a.daemon_dir)
    try:
        import asr as cc_asr
    except Exception as e:
        print(json.dumps({"type": "error", "msg": "import asr failed: %r" % (e,)}), flush=True)
        return 2
    hw = [w.strip() for w in a.hotwords.replace(";", ",").replace("\\n", ",").split(",") if w.strip()]
    t0 = time.time()
    try:
        rec = cc_asr.Recognizer(a.model_dir, num_threads=a.threads, language=a.language,
                                use_itn=True, hotwords=hw)
    except Exception as e:
        print(json.dumps({"type": "error", "msg": "load failed: %r" % (e,)}), flush=True)
        return 3
    print(json.dumps({"type": "ready", "load_s": round(time.time() - t0, 2),
                      "kind": getattr(rec, "kind", "?")}), flush=True)

    def do_wav(path):
        with wave.open(path, "rb") as w:
            sr = w.getframerate()
            ch = w.getnchannels()
            sw = w.getsampwidth()
            raw = w.readframes(w.getnframes())
        if sw == 2:
            x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        else:
            x = np.frombuffer(raw, dtype=np.uint8).astype(np.float32) / 128.0 - 1.0
        if ch > 1:
            x = x.reshape(-1, ch)[:, 0]
        if sr != 16000:
            step = sr / 16000.0
            idx = (np.arange(int(len(x) / step)) * step).astype(int)
            x = x[idx].astype(np.float32)
            sr = 16000
        t = time.time()
        text, _ms = rec.transcribe(x, 16000)
        return (text or "").strip(), time.time() - t

    if a.once:
        try:
            text, sec = do_wav(a.once)
            print(json.dumps({"id": 0, "ok": True, "text": text, "sec": round(sec, 2)},
                             ensure_ascii=False), flush=True)
            return 0
        except Exception as e:
            print(json.dumps({"id": 0, "ok": False, "error": repr(e)}, ensure_ascii=False), flush=True)
            return 4
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        rid = req.get("id")
        try:
            text, sec = do_wav(req["wav"])
            print(json.dumps({"id": rid, "ok": True, "text": text, "sec": round(sec, 2)},
                             ensure_ascii=False), flush=True)
        except Exception as e:
            print(json.dumps({"id": rid, "ok": False, "error": repr(e)}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def runner_script_path():
    """把内嵌 runner 落到临时目录（项目专属子目录），返回路径。"""
    d = os.path.join(tempfile.gettempdir(), "DeepSeekSkydive")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "ccvoice_runner.py")
    try:
        old = open(p, "r", encoding="utf-8").read() if os.path.exists(p) else ""
        if old != _RUNNER_SOURCE:
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(_RUNNER_SOURCE)
    except Exception:
        pass
    return p


# ---------------------------------------------------------------- 常驻识别子进程客户端
class CcVoiceRunnerClient:
    """常驻 runner 子进程：load 模型一次；transcribe(samples) 走 JSON 行协议。"""

    def __init__(self, python, daemon_dir, model_dir, threads=4, language="auto", hotwords="",
                 spawn=None, runner_script=None):
        self.python = python
        self.daemon_dir = daemon_dir
        self.model_dir = model_dir
        self.threads = int(threads)
        self.language = language or "auto"
        self.hotwords = hotwords or ""
        self._spawn = spawn
        self._runner_script = runner_script
        self._proc = None
        self._reader = None
        self._lock = threading.Lock()
        self._resp_q = queue.Queue()
        self.ready = threading.Event()
        self.failed = threading.Event()
        self.last_error = ""
        self.load_s = 0.0
        self.kind = ""
        self.alive = False
        self._next_id = 0
        self._tmpdir = None

    def start(self):
        if self.alive and self._proc is not None:
            return True
        self.ready.clear()
        self.failed.clear()
        self.last_error = ""
        cmd = None
        if self._spawn is not None:
            try:
                proc = self._spawn()
            except Exception as e:
                self.last_error = repr(e)
                self.failed.set()
                return False
        else:
            script = self._runner_script or runner_script_path()
            cmd = [self.python, script, "--daemon-dir", self.daemon_dir, "--model-dir", self.model_dir,
                   "--threads", str(self.threads), "--language", str(self.language),
                   "--hotwords", self.hotwords]
            try:
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                        errors="replace", bufsize=1, creationflags=CREATE_NO_WINDOW)
            except Exception as e:
                self.last_error = repr(e)
                self.failed.set()
                return False
        if proc is None:
            self.last_error = "spawn returned None"
            self.failed.set()
            return False
        self._proc = proc
        self.alive = True
        self._reader = threading.Thread(target=self._read_loop, name="CcVoiceRunner", daemon=True)
        self._reader.start()
        return True

    def _read_loop(self):
        proc = self._proc
        try:
            out = getattr(proc, "stdout", None)
            if out is None:
                return
            for line in out:
                if isinstance(line, bytes):
                    line = line.decode("utf-8", errors="replace")
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                typ = obj.get("type")
                if typ == "ready":
                    self.load_s = float(obj.get("load_s") or 0.0)
                    self.kind = str(obj.get("kind") or "")
                    self.ready.set()
                elif typ == "error":
                    self.last_error = str(obj.get("msg") or "runner error")
                    self.failed.set()
                    self.ready.set()
                elif "id" in obj:
                    self._resp_q.put(obj)
        except Exception as e:
            self.last_error = repr(e)
        finally:
            self.alive = False
            self.failed.set()
            self._resp_q.put({"id": -1, "ok": False, "error": "runner closed"})

    def wait_ready(self, timeout=60.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.ready.is_set():
                return bool(self.kind) and not self.failed.is_set() and self.alive
            if self.failed.is_set():
                return False
            time.sleep(0.05)
        return False

    def transcribe(self, samples, sample_rate=16000):
        """samples: float32 [-1,1] mono；返回识别文本（可能为空）。异常抛 AsrError。"""
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        if samples.size == 0:
            return ""
        with self._lock:
            if not self.alive or self._proc is None:
                raise AsrError(self.last_error or "runner not alive")
            if self._tmpdir is None or not os.path.isdir(self._tmpdir):
                self._tmpdir = tempfile.mkdtemp(prefix="ds_asr_")
            self._next_id += 1
            rid = self._next_id
            wav = os.path.join(self._tmpdir, "u_%d.wav" % rid)
            pcm = np.clip(samples, -1.0, 1.0) * 32767.0
            with wave.open(wav, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(int(sample_rate))
                w.writeframes(pcm.astype(np.int16).tobytes())
            try:
                stdin = self._proc.stdin
                stdin.write(json.dumps({"id": rid, "wav": wav}) + "\n")
                stdin.flush()
                deadline = time.time() + 30.0
                while True:
                    left = deadline - time.time()
                    if left <= 0:
                        raise AsrError("transcribe timeout")
                    try:
                        resp = self._resp_q.get(timeout=min(left, 0.5))
                    except queue.Empty:
                        if not self.alive:
                            raise AsrError(self.last_error or "runner closed")
                        continue
                    if resp.get("id") == rid:
                        if not resp.get("ok"):
                            raise AsrError(str(resp.get("error") or "transcribe failed"))
                        return str(resp.get("text") or "").strip()
                    if resp.get("id") == -1:
                        raise AsrError(str(resp.get("error") or "runner closed"))
            finally:
                try:
                    os.remove(wav)
                except Exception:
                    pass

    def stop(self):
        self.alive = False
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
        self.ready.clear()
        if self._tmpdir and os.path.isdir(self._tmpdir):
            try:
                shutil.rmtree(self._tmpdir, ignore_errors=True)
            except Exception:
                pass
        self._tmpdir = None


# ---------------------------------------------------------------- 自适应能量 VAD
class VadSegmenter:
    """把 16k float32 的 32ms 块流切成「一句人声」。push(block) -> None | (audio, sr)。"""

    def __init__(self, sample_rate=16000, block_ms=32, base_threshold=0.012,
                 speech_factor=2.8, silence_ms=800, min_speech_ms=250,
                 max_ms=12000, pre_roll_ms=250):
        self.sr = int(sample_rate)
        self.block_ms = int(block_ms)
        self.base = float(base_threshold)
        self.speech_factor = float(speech_factor)
        self.silence_ms = float(silence_ms)
        self.min_speech_ms = float(min_speech_ms)
        self.max_ms = float(max_ms)
        self._idle = deque(maxlen=max(1, int(round(pre_roll_ms / float(block_ms)))))
        self._hist = deque(maxlen=80)
        self._rec = []
        self._rec_ms = 0.0
        self._speech_ms = 0.0
        self._sil = 0.0
        self._onset = 0
        self._seen = 0
        self.recording = False
        self.noise_floor = 0.0

    def reset(self):
        self._idle.clear()
        self._hist.clear()
        self._rec = []
        self._rec_ms = self._speech_ms = self._sil = 0.0
        self._onset = 0
        self._seen = 0
        self.recording = False

    @property
    def trailing_silence_ms(self):
        return self._sil if self.recording else 0.0

    @property
    def speech_ms(self):
        return self._speech_ms if self.recording else 0.0

    def snapshot(self):
        """正在录的这句到目前为止的音频。"""
        return np.concatenate(self._rec) if self._rec else np.zeros(0, dtype=np.float32)

    def finish(self):
        """不等静音满时长，立即结束这一句。"""
        self.recording = False
        self._rec = []
        self._rec_ms = self._speech_ms = self._sil = 0.0
        self._idle.clear()
        self._onset = 0

    def push(self, block):
        x = np.asarray(block, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return None
        rms = float(np.sqrt(np.mean(x * x)))
        # 底噪样本只收「安静块」（rms <= base*2.5）：说话声不会把底噪顶高，稳态环境噪声会被学进去
        if not self.recording and rms <= self.base * 2.5:
            self._hist.append(rms)
        noise = float(np.percentile(self._hist, 15)) if len(self._hist) >= 6 else 0.0
        self.noise_floor = noise
        onset_th = max(self.base, noise * self.speech_factor)
        quiet_th = max(self.base * 0.7, noise * 1.5)
        dur_ms = x.size * 1000.0 / float(self.sr)
        if not self.recording:
            self._idle.append(x.copy())
            self._seen += 1
            # 开头 ~256ms 只学底噪不判起音；这些块留在 pre-roll(idle deque) 里，起音不会丢
            if self._seen <= 8:
                return None
            if rms > onset_th:
                self._onset += 1
            else:
                self._onset = 0
            if self._onset >= 2:
                self.recording = True
                pre = list(self._idle)
                self._rec = pre[:]
                self._rec_ms = len(pre) * dur_ms
                self._speech_ms = 2.0 * dur_ms
                self._sil = 0.0
                self._idle.clear()
                self._onset = 0
            return None
        self._rec.append(x.copy())
        self._rec_ms += dur_ms
        if rms > quiet_th:
            self._speech_ms += dur_ms
            self._sil = 0.0
        else:
            self._sil += dur_ms
        done = False
        if self._sil >= self.silence_ms and self._speech_ms >= self.min_speech_ms:
            done = True
        elif self._rec_ms >= self.max_ms:
            done = True
        if not done:
            return None
        audio = np.concatenate(self._rec) if self._rec else np.zeros(0, dtype=np.float32)
        speech_ms = self._speech_ms
        self.recording = False
        self._rec = []
        self._rec_ms = self._speech_ms = self._sil = 0.0
        self._idle.clear()
        self._onset = 0
        if speech_ms < self.min_speech_ms:
            return None
        return audio, self.sr


# ---------------------------------------------------------------- 与 MicrophoneStream 同接口的识别流
class CcVoiceStream:
    mic_on_start = True         # False：只预载识别模型，等 open_mic() 再开麦克风
    _transcribe_live = True     # False：关闭边说边识别

    """cc-voice 本地 ASR 流。接口与 stream.MicrophoneStream 兼容（UI 直接替换）。"""

    def __init__(self, on_level=None, on_partial=None, on_utterance=None, on_ready=None,
                 python=None, daemon_dir=None, model_dir=None, threads=4, language="auto",
                 hotwords="", device=None, vad_threshold=0.012, silence_ms=800,
                 min_speech_ms=250, max_seconds=12.0, transcribe_fn=None,
                 runner_factory=None, stream_factory=None, on_settled=None, is_complete=None):
        self.on_settled = on_settled        # on_settled(text)：说话停顿、尚未判定结束时的整句识别结果
        self.is_complete = is_complete      # is_complete(text)：True 则不等静音满时长，立即结束本句
        self.on_level = on_level
        self.on_partial = on_partial
        self.on_utterance = on_utterance
        self.on_ready = on_ready
        self.python = python
        self.daemon_dir = daemon_dir
        self.model_dir = model_dir
        self.threads = int(threads)
        self.language = language
        self.hotwords = hotwords
        self.device = device
        self.vad_threshold = float(vad_threshold)
        self.silence_ms = float(silence_ms)
        self.min_speech_ms = float(min_speech_ms)
        self.max_seconds = float(max_seconds)
        self._transcribe_fn = transcribe_fn
        self._runner_factory = runner_factory
        self._stream_factory = stream_factory
        # 公开状态（与 MicrophoneStream 对齐）
        self.level = 0.0
        self.raw_level = 0.0
        self.partial = ""
        self.utterance_seq = 0
        self.utterances = deque(maxlen=32)
        self.counts = {"level": 0, "hyp": 0, "rec": 0, "ready": 0, "error": 0}
        self.last_error = ""
        self.alive = False
        self.ready = threading.Event()
        self.load_s = 0.0
        self.kind = ""
        self._runner = None
        self._in_stream = None
        self._boot_thread = None
        self._proc_thread = None
        self._blocks = queue.Queue(maxsize=400)
        self._stop = threading.Event()
        self._rec_order = 1
        self._meter = Meter()
        self._mic_lock = threading.Lock()
        self._live_q = queue.Queue(maxsize=1)   # 边说边识别：只保留最新一份
        self._live = None                       # (语音毫秒数, 文本, 是否停顿后识别的)
        self._live_cost = 0.0                   # 最近一次识别耗时（秒）
        self._gen = 0                           # 句子代数，丢弃上一句迟到的结果

    # ---- 麦克风开关（识别进程常驻，麦克风只在聆听时打开）----
    def open_mic(self):
        with self._mic_lock:
            if self._in_stream is not None:
                return
            if self._stream_factory is not None:
                st = self._stream_factory(self._on_block)
            else:
                import sounddevice as sd
                st = sd.InputStream(samplerate=16000, channels=1, dtype="float32", blocksize=512,
                                    device=self.device, callback=self._sd_cb)
            st.start()
            self._in_stream = st

    def close_mic(self):
        with self._mic_lock:
            st, self._in_stream = self._in_stream, None
        if st is not None:
            try:
                st.stop()
                st.close()
            except Exception:
                pass
        self.level = self.raw_level = 0.0
        try:
            self._blocks.put_nowait(None)       # 通知断句器：丢弃半句
        except queue.Full:
            pass

    # ---- 生命周期 ----
    def start(self):
        if self.alive:
            return True
        if self._transcribe_fn is None:
            if not (self.python and self.daemon_dir and self.model_dir):
                self.last_error = "cc-voice 参数不全"
                return False
            if not (os.path.isfile(self.python) and os.path.isfile(os.path.join(self.daemon_dir, "asr.py"))
                    and os.path.isdir(self.model_dir)):
                self.last_error = "cc-voice 文件缺失"
                return False
        self._stop.clear()
        self.ready.clear()
        self.alive = True          # 启动中即视为 alive（UI 轮询等到 ready）
        self._boot_thread = threading.Thread(target=self._boot, name="CcVoiceBoot", daemon=True)
        self._boot_thread.start()
        return True

    def _boot(self):
        try:
            if self._transcribe_fn is None:
                if self._runner_factory is not None:
                    self._runner = self._runner_factory()
                else:
                    self._runner = CcVoiceRunnerClient(
                        self.python, self.daemon_dir, self.model_dir, threads=self.threads,
                        language=self.language, hotwords=self.hotwords)
                if not self._runner.start():
                    raise AsrError(self._runner.last_error or "runner start failed")
                if not self._runner.wait_ready(timeout=60.0):
                    raise AsrError(self._runner.last_error or "runner not ready")
                self.load_s = float(getattr(self._runner, "load_s", 0.0) or 0.0)
                self.kind = str(getattr(self._runner, "kind", "") or "")
            if self.mic_on_start:
                self.open_mic()
            if not self._stop.is_set():
                self.alive = True
                self.ready.set()
                self.counts["ready"] += 1
                self._proc_thread = threading.Thread(target=self._proc_loop, name="CcVoiceProc",
                                                     daemon=True)
                self._proc_thread.start()
                threading.Thread(target=self._live_loop, name="CcVoiceLive", daemon=True).start()
                if self.on_ready is not None:
                    try:
                        self.on_ready()
                    except Exception:
                        pass
        except Exception as e:
            self.last_error = repr(e)
            self.alive = False
            self.ready.clear()
            self.counts["error"] += 1
            if self._runner is not None:
                try:
                    self._runner.stop()
                except Exception:
                    pass

    def _sd_cb(self, indata, frames, time_info, status):
        try:
            block = indata[:, 0].copy()
        except Exception:
            return
        self._on_block(block)

    def _on_block(self, block):
        try:
            self._blocks.put_nowait(block)
        except Exception:
            pass

    def _proc_loop(self):
        seg = VadSegmenter(sample_rate=16000, base_threshold=self.vad_threshold,
                           silence_ms=self.silence_ms, min_speech_ms=self.min_speech_ms,
                           max_ms=float(self.max_seconds) * 1000.0)
        last_live = 0.0
        while not self._stop.is_set():
            try:
                block = self._blocks.get(timeout=0.1)
            except queue.Empty:
                continue
            if block is None:
                seg.reset()
                self._gen += 1
                self._live = None
                continue
            x = np.asarray(block, dtype=np.float32).reshape(-1)
            rms = float(np.sqrt(np.mean(x * x))) if x.size else 0.0
            raw = min(1.0, rms * 4.0)
            self.raw_level = raw
            self.level = self._meter.step(raw, max(0.01, x.size / 16000.0))
            self.counts["level"] += 1
            if self.on_level is not None:
                try:
                    self.on_level(self.level, raw)
                except Exception:
                    pass
            speech = seg.speech_ms
            ev = seg.push(x)
            if ev is not None:
                live, self._live = self._live, None
                self._gen += 1
                last_live = 0.0
                if live is not None and live[2] and live[0] >= speech - 1:
                    self._emit_text(live[1])        # 停顿后已经识别过整句：直接用，不再等一次
                else:
                    self._emit_audio(*ev)
                continue
            if not seg.recording or self._transcribe_live is False:
                continue
            # 边说边识别（字幕）；一停顿就把整句识别好，供提前问 / 立即结束
            now = time.monotonic()
            paused = seg.trailing_silence_ms >= 160
            live = self._live
            fresh = live is not None and live[2] and live[0] >= seg.speech_ms - 1
            if paused and fresh:
                if self.is_complete is not None and seg.trailing_silence_ms >= 260 and self.is_complete(live[1]):
                    seg.finish()
                    self._live = None
                    self._gen += 1
                    self._emit_text(live[1])
                continue
            gap = 0.06 if paused else max(0.28, self._live_cost * 2)
            if seg.speech_ms >= self.min_speech_ms and now - last_live >= gap and self._live_q.empty():
                last_live = now
                self._live_q.put((self._gen, seg.speech_ms, paused, seg.snapshot()))

    def _live_loop(self):
        while not self._stop.is_set():
            try:
                gen, speech, paused, audio = self._live_q.get(timeout=0.2)
            except queue.Empty:
                continue
            t0 = time.monotonic()
            try:
                text = (self._transcribe(audio, 16000) or "").strip()
            except Exception as e:
                self.last_error = repr(e)
                continue
            self._live_cost = time.monotonic() - t0
            if gen != self._gen or not text or text in _SKIP_TEXTS:
                continue
            self._live = (speech, text, paused)
            self.partial = text
            for cb in (self.on_partial, self.on_settled if paused else None):
                if cb is not None:
                    try:
                        cb(text)
                    except Exception:
                        pass

    def _emit_audio(self, audio, sr=16000):
        """把一段人声送识别并作为 utterance 发出（可直接单测）。"""
        try:
            text = self._transcribe(audio, sr)
        except Exception as e:
            self.last_error = repr(e)
            self.counts["error"] += 1
            return ""
        return self._emit_text(text)

    def _emit_text(self, text):
        text = (text or "").strip()
        if not text or text in _SKIP_TEXTS:
            return ""
        self.utterance_seq += 1
        seq = self.utterance_seq
        self.utterances.append((seq, text, 0.0))
        self.counts["rec"] += 1
        self.partial = ""
        if self.on_utterance is not None:
            try:
                self.on_utterance(text, 0.0)
            except Exception:
                pass
        return text

    def _transcribe(self, audio, sr=16000):
        if self._transcribe_fn is not None:
            return self._transcribe_fn(audio, sr)
        return self._runner.transcribe(audio, sr)

    def stop(self):
        self._stop.set()
        self.close_mic()
        if self._runner is not None:
            try:
                self._runner.stop()
            except Exception:
                pass
            self._runner = None
        self.alive = False
        self.ready.clear()

    # ---- 与 MicrophoneStream 兼容的读取接口 ----
    def speaking(self, threshold=0.06):
        return self.level >= threshold

    def pop_utterance(self):
        try:
            return self.utterances.popleft()
        except Exception:
            return None

    def feed_line(self, line):
        """兼容占位：cc-voice 流不走 JSON 行；返回 False。"""
        return False


# ---------------------------------------------------------------- 流式识别（X-ASR 出字 + 大模型复核）
def resolve_stream_model():
    """流式模型目录与 VAD 模型；没有则返回 None。打包版也能用上级项目目录里的模型。"""
    for base in (paths.APP_DIR, os.path.dirname(paths.APP_DIR)):
        d, vad = os.path.join(base, "models", STREAM_MODEL), os.path.join(base, "models", "silero_vad.onnx")
        if os.path.isfile(os.path.join(d, "encoder.int8.onnx")) and os.path.isfile(vad):
            return d, vad
    return None


class LiveVoiceStream(CcVoiceStream):
    """识别、断句都在 assets/voice_runner.py 进程里做；这里只送音频、收事件。"""

    def __init__(self, vad_path="", root="", refine_dir="", on_start=None, spawn=None, **kw):
        super().__init__(**kw)
        self.vad_path, self.root, self.refine_dir = vad_path, root, refine_dir
        self.on_start = on_start            # on_start()：确认有人开口
        self._spawn = spawn
        self._proc = None
        self._wlock = threading.Lock()

    def start(self):
        if self.alive:
            return True
        self._stop.clear()
        self.ready.clear()
        cmd = [self.python, paths.asset_path("voice_runner.py"), "--model-dir", self.model_dir, "--vad", self.vad_path,
               "--root", self.root, "--refine-dir", self.refine_dir, "--threads", str(self.threads),
               "--silence-ms", str(self.silence_ms), "--words", self.hotwords]
        try:
            self._proc = self._spawn() if self._spawn is not None else subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                encoding="utf-8", errors="replace", bufsize=1,
                creationflags=CREATE_NO_WINDOW | subprocess.ABOVE_NORMAL_PRIORITY_CLASS)
        except Exception as e:
            self.last_error = repr(e)
            return False
        self.alive = True
        threading.Thread(target=self._read_events, args=(self._proc,), name="LiveVoiceEvents", daemon=True).start()
        threading.Thread(target=self._send_audio, name="LiveVoiceAudio", daemon=True).start()
        return True

    def _send(self, **msg):
        proc = self._proc
        if proc is None:
            return
        try:
            with self._wlock:
                proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                proc.stdin.flush()
        except Exception as e:
            self.last_error = repr(e)
            self.alive = False

    def set_words(self, words):
        """本机应用名、屏幕上的按钮名：用来按读音纠正同音字。"""
        self._send(op="words", words=[w for w in words if w][:400])

    def _send_audio(self):
        while not self._stop.is_set():
            try:
                block = self._blocks.get(timeout=0.1)
            except queue.Empty:
                continue
            if block is None:
                self._send(op="reset")
                continue
            x = np.asarray(block, dtype=np.float32).reshape(-1)
            raw = min(1.0, float(np.sqrt(np.mean(x * x))) * 4.0) if x.size else 0.0
            self.raw_level = raw
            self.level = self._meter.step(raw, max(0.01, x.size / 16000.0))
            self.counts["level"] += 1
            pcm = (np.clip(x, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
            self._send(op="audio", pcm=base64.b64encode(pcm).decode("ascii"))
            self._call(self.on_level, self.level, raw)

    @staticmethod
    def _call(cb, *a):
        if cb is not None:
            try:
                cb(*a)
            except Exception:
                pass

    def _read_events(self, proc):
        done = False                        # 本句已提前结束：丢弃它迟到的事件，直到下一次开口
        try:
            for line in proc.stdout:
                try:
                    m = json.loads(line)
                except Exception:
                    continue
                kind, text = m.get("type"), str(m.get("text") or "").strip()
                if kind == "ready":
                    self.load_s, self.kind = float(m.get("load_s") or 0), str(m.get("kind") or "")
                    if self.mic_on_start:
                        self.open_mic()
                    self.counts["ready"] += 1
                    self.ready.set()
                    self._call(self.on_ready)
                elif kind in ("error", "warn"):
                    self.last_error = str(m.get("msg") or "")
                    self.counts["error"] += 1
                    if kind == "error":
                        break
                elif kind == "start":
                    done = False
                    self._call(self.on_start)
                elif done:
                    continue
                elif kind == "final":
                    if not self._emit_text(text):
                        self._call(self.on_utterance, "", 0.0)      # 有声音但没听出话：让界面解除等待
                elif kind in ("partial", "settled") and text and text not in _SKIP_TEXTS:
                    self.partial = text
                    self._call(self.on_partial, text)
                    if kind == "settled":
                        if self.is_complete is not None and self.is_complete(text):
                            done = True
                            self._send(op="reset")
                            self._emit_text(text)
                        else:
                            self._call(self.on_settled, text)
        except Exception as e:
            self.last_error = repr(e)
        if self._proc is proc:
            self.alive = False
            self.ready.clear()

    def stop(self):
        proc, self._proc = self._proc, None
        super().stop()
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass


# ---------------------------------------------------------------- 工厂
def _parse_device(v):
    if v is None or v == "":
        return None
    try:
        return int(v)
    except Exception:
        return str(v)


def create_voice_stream(cfg, on_level=None, on_partial=None, on_utterance=None, on_ready=None,
                        on_settled=None, is_complete=None, on_start=None):
    """按 cfg.asr_engine（auto|ccvoice|sapi）创建语音流。
    auto/ccvoice 且 cc-voice 可用 → CcVoiceStream；否则回退 SAPI MicrophoneStream。"""
    cfg = cfg or {}
    engine = str(cfg.get("asr_engine", "auto") or "auto").strip().lower()
    if engine in ("auto", "ccvoice"):
        info = resolve_ccvoice(cfg.get("ccvoice_root") or None, cfg.get("ccvoice_python") or None,
                               cfg.get("ccvoice_model") or None)
        if info["available"]:
            live = resolve_stream_model() if cfg.get("ccvoice_model") == STREAM_MODEL else None
            if live:
                refine = os.path.join(info["root"], "models", "funasr-nano-llm")
                return LiveVoiceStream(
                    on_level=on_level, on_partial=on_partial, on_utterance=on_utterance, on_ready=on_ready,
                    on_settled=on_settled, is_complete=is_complete, on_start=on_start, python=info["python"],
                    model_dir=live[0], vad_path=live[1], root=info["root"],
                    refine_dir=refine if cfg.get("voice_refine", True) and os.path.isdir(refine) else "",
                    threads=int(cfg.get("ccvoice_threads", 4) or 4),
                    hotwords=str(cfg.get("ccvoice_hotwords", "") or ""), device=_parse_device(cfg.get("mic_device", "")),
                    silence_ms=float(cfg.get("mic_silence_ms", 450) or 450))
            listen_s = max(3.0, float(cfg.get("voice_listen_seconds", 8) or 8))
            return CcVoiceStream(
                on_level=on_level, on_partial=on_partial, on_utterance=on_utterance,
                on_ready=on_ready, on_settled=on_settled, is_complete=is_complete, python=info["python"], daemon_dir=info["daemon_dir"],
                model_dir=info["model_dir"], threads=int(cfg.get("ccvoice_threads", 4) or 4),
                language=str(cfg.get("ccvoice_language", "auto") or "auto"),
                hotwords=str(cfg.get("ccvoice_hotwords", "") or ""),
                device=_parse_device(cfg.get("mic_device", "")),
                vad_threshold=float(cfg.get("mic_vad_threshold", 0.012) or 0.012),
                silence_ms=float(cfg.get("mic_silence_ms", 550) or 550),
                max_seconds=min(30.0, listen_s + 4.0))
    from stream import MicrophoneStream
    return MicrophoneStream(on_level=on_level, on_partial=on_partial, on_utterance=on_utterance)
