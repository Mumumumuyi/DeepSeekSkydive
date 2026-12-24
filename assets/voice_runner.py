# -*- coding: utf-8 -*-
"""流式语音识别进程（由 cc-voice 的 python 运行，与界面进程隔离，不影响界面帧率）。

stdin  每行一个 JSON：{"op":"audio","pcm":base64(int16 16k)} | {"op":"reset"} | {"op":"words","words":[...]}
stdout 每行一个 JSON：
  ready                       模型已加载
  start                       确认有人开口
  partial  text               边说边出的文字
  settled  text               停顿了，到目前为止的完整文字（可能还会接着说）
  final    text               一句说完（经大模型复核）

silero 判断人声；X-ASR 480ms 流式 transducer 识别。停顿时往识别流里垫一段静音把尾字逼出来；
接着说就用原始录音重建识别流（垫过静音的流继续用会把半个词认两遍）。话明显没说完（以「然后 / 把 / 在」等结尾）就多等一会儿再断句。
"""
import argparse
import base64
import json
import re
import sys
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np

SR = 16000
BLOCK = 512
PRE_ROLL_MS = 480
SETTLE_MS = 96
REFINE_AT_MS = 256               # 再安静一会儿才启动复核：字间小停顿不值得占 CPU
REFINE_WAIT_MS = 300             # 复核没回来时，断句后最多再等多久
REFINE_WAIT_EN_MS = 1200         # 夹英文的句子最容易听错，多等一会儿
FLUSH = np.zeros(int(SR * 1.1), dtype=np.float32)       # 少于约 1 秒会丢最后一两个字
# 以这些词结尾，多半只是在想下一个词
_UNFINISHED = re.compile(
    r"(?:然后|接着|再|并且|而且|还有|以及|和|跟|与|把|将|被|给|在|往|向|从|到|对|用|让|叫|去|帮我|请|麻烦|"
    r"打开|点击|点|搜索|输入|选择|切换到|那个|这个|就是|因为|所以|如果|但是|不过|比如|的|第|嗯|呃|额)[，、,\s]*$")


def unfinished(text):
    t = text.strip()
    return bool(t) and (t[-1] in "，、," or bool(_UNFINISHED.search(t.rstrip("。.？?！!"))))


def pick(live, refined):
    """复核结果通常更准；但大模型偶尔会漏句或编造，和实时结果差太多时不采信。"""
    a, b = (re.sub(r"[^0-9A-Za-z一-鿿]", "", t) for t in (live, refined))
    return refined if b and 0.6 <= len(b) / max(1, len(a)) <= 1.7 else live


class Job:
    def __init__(self, audio):
        self.audio, self.text, self.done = audio, "", threading.Event()


class Refiner:
    """后台用 FunASR-Nano-LLM（带热词）把整句重认一遍。只处理最新一份。"""

    def __init__(self, root, model_dir, words, threads):
        self.args = root, model_dir, words, threads
        self.cv, self.job, self.rec = threading.Condition(), None, None
        threading.Thread(target=self._loop, daemon=True).start()

    def __call__(self, audio):
        if self.rec is None or audio.size > SR * 12:    # 还没加载好 / 太长来不及复核
            return None
        with self.cv:
            if self.job is not None:
                self.job.done.set()
            self.job = Job(audio)
            self.cv.notify()
            return self.job

    def _loop(self):
        try:
            root, model_dir, words, threads = self.args
            sys.path.insert(0, str(Path(root) / "daemon"))
            import asr
            rec = asr.Recognizer(model_dir, num_threads=threads, hotwords=words)
            rec.transcribe(np.zeros(SR, dtype=np.float32))
            self.rec = rec
        except Exception:
            return
        while True:
            with self.cv:
                while self.job is None:
                    self.cv.wait()
                job, self.job = self.job, None
            try:
                job.text = self.rec.transcribe(job.audio)[0].strip()
            except Exception:
                pass
            job.done.set()


class Segmenter:
    """音频块 → 事件。vad(block)->bool；new_stream()/feed(stream, x)/text(stream) 由识别器提供。"""

    def __init__(self, vad, asr, emit, fix=lambda t: t, silence_ms=450, max_ms=30000, refine=None):
        self.vad, self.asr, self.emit, self.fix, self.refine = vad, asr, emit, fix, refine
        self.silence_ms, self.max_ms = float(silence_ms), float(max_ms)
        self.pre = deque(maxlen=int(PRE_ROLL_MS / 1000 * SR / BLOCK))
        self.stream = None
        self.reset()

    def reset(self):
        self.pre.clear()
        self.stream = None
        self.audio = []
        self.shown = ""
        self.sil = self.total = 0.0
        self.flushed = False
        self.job, self.asked = None, False

    def _read(self):
        return self.fix(self.asr.text(self.stream).strip())

    def push(self, x):
        ms = x.size * 1000.0 / SR
        speech = self.vad(x)
        if self.stream is None:
            self.pre.append(x)
            if not speech:
                return
            self.stream = self.asr.new_stream()
            x = np.concatenate(self.pre)
            self.pre.clear()
            self.emit("start", "")
        self.audio.append(x)
        self.total += ms
        if speech and self.flushed:
            self.flushed, self.job = False, None
            self.stream = self.asr.new_stream()
            x = np.concatenate(self.audio)
        if not self.flushed:
            self.asr.feed(self.stream, x)
        if speech:
            self.sil, self.asked = 0.0, False
        else:
            self.sil += ms
        if not self.flushed:
            if self.sil >= SETTLE_MS:
                self.asr.feed(self.stream, FLUSH)
                self.flushed = True
            text = self._read()
            if self.flushed or text != self.shown:
                self.shown = text
                self.emit("settled" if self.flushed else "partial", text)
        if self.sil >= REFINE_AT_MS and not self.asked and self.refine is not None:
            self.asked = True
            self.job = self.refine(np.concatenate(self.audio))
        limit = self.silence_ms * (2.4 if unfinished(self.shown) else 1.0)
        if self.job is not None and not self.job.done.is_set():
            limit += REFINE_WAIT_EN_MS if re.search("[A-Za-z]", self.shown) else REFINE_WAIT_MS             # 复核还没回来：稍等，期间接着说仍算同一句
        if (self.flushed and self.sil >= limit) or self.total >= self.max_ms:
            if not self.flushed:
                self.asr.feed(self.stream, FLUSH)
                self.shown = self._read()
            text = pick(self.shown, self.fix(self.job.text) if self.job is not None and self.job.done.is_set() else "")
            self.reset()
            self.emit("final", text)


class Asr:
    def __init__(self, model_dir, threads):
        import sherpa_onnx
        d = Path(model_dir)
        self.r = sherpa_onnx.OnlineRecognizer.from_transducer(
            encoder=str(d / "encoder.int8.onnx"), decoder=str(d / "decoder.onnx"),
            joiner=str(d / "joiner.int8.onnx"), tokens=str(d / "tokens.txt"), num_threads=threads)
        self.feed(self.r.create_stream(), np.zeros(SR, dtype=np.float32))      # 预热

    def new_stream(self):
        return self.r.create_stream()

    def feed(self, s, x):
        s.accept_waveform(SR, x)
        while self.r.is_ready(s):
            self.r.decode_stream(s)

    def text(self, s):
        return self.r.get_result(s)


def make_vad(path):
    import sherpa_onnx
    c = sherpa_onnx.VadModelConfig()
    c.silero_vad.model = str(path)
    c.silero_vad.threshold = 0.5
    c.silero_vad.min_speech_duration = 0.1
    c.silero_vad.min_silence_duration = 0.04
    c.silero_vad.max_speech_duration = 60
    c.silero_vad.window_size = BLOCK
    c.sample_rate = SR
    v = sherpa_onnx.VoiceActivityDetector(c, buffer_size_in_seconds=90)

    def speech(x):
        v.accept_waveform(x)
        while not v.empty():
            v.pop()
        return v.is_speech_detected()
    return speech


class Fixer:
    """沿用 cc-voice 的热词与纠错规则（只读），再加上本机应用名、屏幕上的按钮名。"""

    def __init__(self, root):
        self.f, self.base = None, []
        try:
            sys.path.insert(0, str(Path(root) / "daemon"))
            import textfix
            self.m = textfix
            self.f = textfix.TextFixer(Path(root) / "hotwords.txt", Path(root) / "rules.txt")
            self.f.rules = [(a, b, re.compile(p.pattern, re.I)) for a, b, p in self.f.rules]
            self.base = list(self.f.hot)
        except Exception:
            self.f = None

    def words(self, extra):
        if self.f is not None:
            have = {h.word for h in self.base}
            hot = [self.m._Hot(w) for w in dict.fromkeys(extra) if w not in have and self.m._UNIT.search(w)]
            self.f.hot = sorted(self.base + hot, key=lambda h: -len(h.units))

    def __call__(self, text):
        # 模型常把相邻汉字间留空格；英文之间的空格保留
        text = re.sub(r"(?<=[一-鿿，。？！、])\s+(?=[一-鿿，。？！、])", "", text)
        text = re.sub(r"(?<![A-Za-z])[A-Za-z](?: [A-Za-z])+(?![A-Za-z])", lambda m: m[0].replace(" ", ""), text)
        return self.f.apply(text) if self.f is not None and text else text


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--vad", required=True)
    ap.add_argument("--root", default="")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--silence-ms", type=float, default=450)
    ap.add_argument("--refine-dir", default="")
    ap.add_argument("--words", default="")
    a = ap.parse_args()

    def emit(kind, text=""):
        sys.stdout.write(json.dumps({"type": kind, "text": text}, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    t0 = time.time()
    try:
        fix = Fixer(a.root)
        words = [w for w in a.words.split(",") if w]
        fix.words(words)
        refine = Refiner(a.root, a.refine_dir, [h.word for h in fix.base] + words, a.threads) if a.refine_dir else None
        seg = Segmenter(make_vad(a.vad), Asr(a.model_dir, 2), emit, fix, a.silence_ms, refine=refine)
    except Exception as e:
        print(json.dumps({"type": "error", "msg": "load failed: %r" % (e,)}), flush=True)
        return 3
    print(json.dumps({"type": "ready", "kind": "x_asr", "load_s": round(time.time() - t0, 2)}), flush=True)
    rest = np.zeros(0, dtype=np.float32)
    for line in sys.stdin:
        try:
            m = json.loads(line)
            op = m.get("op")
            if op == "audio":
                x = np.frombuffer(base64.b64decode(m["pcm"]), dtype=np.int16).astype(np.float32) / 32768.0
                rest = np.concatenate([rest, x])
                while rest.size >= BLOCK:
                    seg.push(rest[:BLOCK])
                    rest = rest[BLOCK:]
            elif op == "reset":
                seg.reset()
                rest = rest[:0]
            elif op == "words":
                fix.words(words + (m.get("words") or []))
        except Exception as e:
            print(json.dumps({"type": "warn", "msg": repr(e)}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
