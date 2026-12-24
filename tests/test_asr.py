# -*- coding: utf-8 -*-
"""离线回归：cc-voice ASR 复用（resolver / runner 协议 / VAD / CcVoiceStream / 工厂）。"""
import io
import os
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import numpy as np  # noqa: E402

import asr  # noqa: E402


def _tone(amp, n=512):
    t = np.arange(n, dtype=np.float32) / 16000.0
    return (np.sin(2 * np.pi * 200.0 * t) * amp).astype(np.float32)


def _make_fake_ccvoice(base, models=("funasr-nano-llm",)):
    os.makedirs(os.path.join(base, ".venv", "Scripts"), exist_ok=True)
    with open(os.path.join(base, ".venv", "Scripts", "python.exe"), "wb") as f:
        f.write(b"\x00")
    os.makedirs(os.path.join(base, "daemon"), exist_ok=True)
    with open(os.path.join(base, "daemon", "asr.py"), "w", encoding="utf-8") as f:
        f.write("# fake\n")
    for m in models:
        d = os.path.join(base, "models", m)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "model.int8.onnx"), "wb") as f:
            f.write(b"\x00")
    return base


class TestResolveCcvoice(unittest.TestCase):
    def test_available_and_model_pick(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = _make_fake_ccvoice(td, models=("funasr-nano-llm", "sense-voice"))
            info = asr.resolve_ccvoice(root)
            self.assertTrue(info["available"], info)
            self.assertEqual(info["model"], "funasr-nano-llm")
            self.assertTrue(info["model_dir"].endswith("funasr-nano-llm"))
            self.assertTrue(info["daemon_dir"].endswith("daemon"))
            # 指定不存在的模型 → 自动回退到可用的
            info2 = asr.resolve_ccvoice(root, model="nope-model")
            self.assertTrue(info2["available"])
            self.assertIn(info2["model"], ("funasr-nano-llm", "sense-voice"))

    def test_fallback_model_and_missing(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = _make_fake_ccvoice(td, models=("sense-voice",))
            info = asr.resolve_ccvoice(root, model="funasr-nano-llm")
            self.assertTrue(info["available"])
            self.assertEqual(info["model"], "sense-voice")
        with tempfile.TemporaryDirectory() as td:
            info = asr.resolve_ccvoice(td)
            self.assertFalse(info["available"])
            self.assertTrue(info["error"])

    def test_runner_source_compiles_and_path(self):
        import compileall  # noqa: F401
        compile(asr._RUNNER_SOURCE, "ccvoice_runner.py", "exec")
        p = asr.runner_script_path()
        self.assertTrue(os.path.isfile(p))
        self.assertTrue(p.endswith("ccvoice_runner.py"))


class TestVadSegmenter(unittest.TestCase):
    def test_detects_speech_with_preroll_and_silence_end(self):
        seg = asr.VadSegmenter(base_threshold=0.012, silence_ms=800, min_speech_ms=250)
        noise = _tone(0.008)
        speech = _tone(0.08)
        out = []
        for _ in range(10):
            r = seg.push(noise)
            self.assertIsNone(r)
        for _ in range(40):                 # 40 * 32ms = 1280ms 说话
            r = seg.push(speech)
            if r is not None:
                out.append(r)
        for _ in range(40):                 # 之后安静 → 断句
            r = seg.push(noise)
            if r is not None:
                out.append(r)
        self.assertEqual(len(out), 1)
        audio, sr = out[0]
        self.assertEqual(sr, 16000)
        self.assertGreater(audio.size, int(1.0 * 16000))
        self.assertLess(audio.size, int(4.0 * 16000))
        self.assertGreater(float(np.abs(audio).max()), 0.05)
        # 断句后再来噪声不再触发
        for _ in range(20):
            self.assertIsNone(seg.push(noise))

    def test_short_blip_ignored(self):
        seg = asr.VadSegmenter(base_threshold=0.012, silence_ms=400, min_speech_ms=250)
        noise = _tone(0.008)
        for _ in range(10):
            seg.push(noise)
        for _ in range(3):                  # ~96ms 短促声
            self.assertIsNone(seg.push(_tone(0.08)))
        emitted = []
        for _ in range(40):
            r = seg.push(noise)
            if r is not None:
                emitted.append(r)
        self.assertEqual(emitted, [])

    def test_adaptive_noise_floor_blocks_moderate_noise(self):
        seg = asr.VadSegmenter(base_threshold=0.012, silence_ms=400, min_speech_ms=200)
        loud_noise = _tone(0.030)           # rms≈0.021 → 底噪学习后阈值≈0.060
        for _ in range(20):
            self.assertIsNone(seg.push(loud_noise))
        self.assertFalse(seg.recording)
        moderate = _tone(0.045)             # rms≈0.032 < 0.021*2.8 → 不应触发
        for _ in range(10):
            self.assertIsNone(seg.push(moderate))
        self.assertFalse(seg.recording)
        strong = _tone(0.14)                # rms≈0.099 > 阈值 → 触发
        seg.push(strong)
        seg.push(strong)
        self.assertTrue(seg.recording)

    def test_max_length_forced_cut(self):
        seg = asr.VadSegmenter(base_threshold=0.012, silence_ms=2000, min_speech_ms=100,
                               max_ms=600, pre_roll_ms=100)
        seg.push(_tone(0.08))
        seg.push(_tone(0.08))
        out = []
        for _ in range(40):
            r = seg.push(_tone(0.08))
            if r is not None:
                out.append(r)
        self.assertGreaterEqual(len(out), 1)


class _FakeStdin:
    def __init__(self, proc):
        self.proc = proc

    def write(self, s):
        self.proc._on_line(s)
        return len(s)

    def flush(self):
        pass


class _FakeStdout:
    def __init__(self):
        self.q = []
        self.ev = threading.Event()
        self.closed = False

    def push(self, line):
        self.q.append(line)
        self.ev.set()

    def close(self):
        self.closed = True
        self.ev.set()

    def __iter__(self):
        while True:
            while not self.q and not self.closed:
                self.ev.wait(0.05)
                self.ev.clear()
            if self.q:
                yield self.q.pop(0)
                continue
            if self.closed:
                return


class _FakeProc:
    def __init__(self, respond=True):
        self.stdout = _FakeStdout()
        self.stdin = _FakeStdin(self)
        self.killed = False
        self.respond = respond

    def _on_line(self, s):
        if not self.respond:
            return
        import json
        try:
            req = json.loads(s)
        except Exception:
            return
        exists = os.path.exists(req.get("wav", ""))
        text = "你好世界" if exists else ""
        self.stdout.push(json.dumps({"id": req.get("id"), "ok": True, "text": text}))
        self.stdout.push("")


class TestRunnerClient(unittest.TestCase):
    def test_ready_transcribe_and_error(self):
        proc = _FakeProc()
        proc.stdout.push('{"type":"ready","load_s":4.2,"kind":"funasr_nano"}')
        cli = asr.CcVoiceRunnerClient("py", "dd", "md", spawn=lambda: proc)
        self.assertTrue(cli.start())
        self.assertTrue(cli.wait_ready(timeout=3.0))
        self.assertEqual(cli.load_s, 4.2)
        self.assertEqual(cli.kind, "funasr_nano")
        self.assertTrue(cli.alive)
        txt = cli.transcribe(np.zeros(1600, dtype=np.float32), 16000)
        self.assertEqual(txt, "你好世界")      # fake 确认了 wav 文件存在（写完/读完/删除）
        cli.stop()
        self.assertFalse(cli.alive)

    def test_ready_error_sets_failed(self):
        proc = _FakeProc(respond=False)
        proc.stdout.push('{"type":"error","msg":"load failed"}')
        cli = asr.CcVoiceRunnerClient("py", "dd", "md", spawn=lambda: proc)
        cli.start()
        self.assertFalse(cli.wait_ready(timeout=2.0))
        self.assertIn("load failed", cli.last_error)

    def test_spawn_failure(self):
        cli = asr.CcVoiceRunnerClient("py", "dd", "md",
                                      spawn=lambda: (_ for _ in ()).throw(OSError("boom")))
        self.assertFalse(cli.start())
        self.assertFalse(cli.alive)
        self.assertIn("boom", cli.last_error)


class _FakeInputStream:
    def __init__(self, cb):
        self.cb = cb
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class TestCcVoiceStream(unittest.TestCase):
    def test_emit_audio_utterance(self):
        got = []
        st = asr.CcVoiceStream(on_utterance=lambda t, c: got.append((t, c)),
                               transcribe_fn=lambda a, sr: "打开记事本")
        self.assertEqual(st._emit_audio(np.zeros(160, np.float32)), "打开记事本")
        self.assertEqual(got, [("打开记事本", 0.0)])
        self.assertEqual(st.utterance_seq, 1)
        self.assertEqual(st.pop_utterance()[1], "打开记事本")
        self.assertIsNone(st.pop_utterance())
        # 空文本 / 跳过标记不产出
        st_blank = asr.CcVoiceStream(transcribe_fn=lambda a, sr: "。")
        self.assertEqual(st_blank._emit_audio(np.zeros(10, np.float32)), "")
        self.assertEqual(st_blank.utterance_seq, 0)
        # transcribe 异常 → 记录错误不产出
        def boom(a, sr):
            raise asr.AsrError("dead")
        st_err = asr.CcVoiceStream(transcribe_fn=boom)
        self.assertEqual(st_err._emit_audio(np.zeros(10, np.float32)), "")
        self.assertEqual(st_err.counts["error"], 1)
        self.assertIn("dead", st_err.last_error)

    def test_start_validation_without_deps(self):
        st = asr.CcVoiceStream()          # 无 transcribe_fn、无路径
        self.assertFalse(st.start())
        self.assertFalse(st.alive)

    def test_full_stream_vad_to_utterance(self):
        fake_in = {}
        def stream_factory(cb):
            fs = _FakeInputStream(cb)
            fake_in["s"] = fs
            return fs
        got = []
        levels = []
        calls = []
        def tr(audio, sr):
            calls.append((audio.shape, sr))
            return "打开记事本"
        st = asr.CcVoiceStream(on_utterance=lambda t, c: got.append(t),
                               on_level=lambda lv, raw: levels.append(lv),
                               transcribe_fn=tr, stream_factory=stream_factory,
                               vad_threshold=0.012, silence_ms=400, min_speech_ms=200)
        self.assertTrue(st.start())
        deadline = time.time() + 3.0
        while time.time() < deadline and not st.ready.is_set():
            time.sleep(0.02)
        self.assertTrue(st.ready.is_set())
        self.assertTrue(st.alive)
        cb = fake_in["s"].cb
        for _ in range(6):
            cb(_tone(0.008).reshape(-1, 1))
        speech = _tone(0.08).reshape(-1, 1)
        for _ in range(30):
            cb(speech)
        noise = _tone(0.008).reshape(-1, 1)
        for _ in range(30):
            cb(noise)
        deadline = time.time() + 4.0
        while time.time() < deadline and not got:
            time.sleep(0.03)
        self.assertEqual(got, ["打开记事本"])
        self.assertTrue(levels)
        self.assertTrue(calls and calls[0][1] == 16000)
        self.assertEqual(st.counts["rec"], 1)
        st.stop()
        self.assertFalse(st.alive)
        self.assertTrue(fake_in["s"].stopped and fake_in["s"].closed)


class TestFactory(unittest.TestCase):
    def test_sapi_engine_returns_microphone_stream(self):
        from stream import MicrophoneStream
        st = asr.create_voice_stream({"asr_engine": "sapi"})
        self.assertIsInstance(st, MicrophoneStream)

    def test_auto_prefers_ccvoice_when_available(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = _make_fake_ccvoice(td, models=("funasr-nano-llm",))
            cfg = {"asr_engine": "auto", "ccvoice_root": root, "voice_listen_seconds": 8}
            st = asr.create_voice_stream(cfg)
            try:
                self.assertIsInstance(st, asr.CcVoiceStream)
                self.assertTrue(st.python.endswith("python.exe"))
                self.assertTrue(st.model_dir.endswith("funasr-nano-llm"))
                self.assertEqual(st.max_seconds, 12.0)
            finally:
                st.stop()

    def test_auto_falls_back_to_sapi_when_missing(self):
        from stream import MicrophoneStream
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            st = asr.create_voice_stream({"asr_engine": "auto", "ccvoice_root": td})
            self.assertIsInstance(st, MicrophoneStream)


if __name__ == "__main__":
    unittest.main(verbosity=2)
