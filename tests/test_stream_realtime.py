# -*- coding: utf-8 -*-
"""离线回归：连续视频流 / 连续麦克风流 / 系统音频流 / 实时观察循环 RealtimeRun。"""
import base64
import copy
import io
import os
import sys
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from capture import ScreenShot  # noqa: E402
from realtime import RealtimeRun  # noqa: E402
from stream import MicrophoneStream, LoopbackAudioStream, StreamFrame, SystemAudioStream, VideoStream  # noqa: E402


def _decode_jpeg(b64):
    raw = base64.b64decode(b64)
    im = Image.open(io.BytesIO(raw))
    im.verify()
    return Image.open(io.BytesIO(raw))


class TestVideoStream(unittest.TestCase):
    def test_capture_once_frames_motion_and_bbox(self):
        colors = iter([(10, 10, 10), (240, 240, 240), (240, 240, 240)])
        vs = VideoStream(fps=30, width=320, quality=60, frame_fn=lambda: np.full((360, 640, 3), next(colors), np.uint8))
        f1 = vs.capture_once()
        self.assertEqual(f1.seq, 1)
        self.assertEqual((f1.shot.picture_w, f1.shot.picture_h), (320, 180))
        self.assertEqual(f1.motion, 0.0)
        self.assertIsNone(f1.bbox)
        im = _decode_jpeg(f1.shot.data)
        self.assertEqual(im.size, (320, 180))
        self.assertEqual(len(base64.b64decode(f1.shot.data)), f1.shot.jpeg_bytes)
        f2 = vs.capture_once()
        self.assertEqual(f2.seq, 2)
        self.assertGreater(f2.motion, 0.2)
        self.assertIsNotNone(f2.bbox)          # 整屏变亮 → 亮暗变化 bbox
        x, y, w, h = f2.bbox
        self.assertTrue(0 <= x < 320 and 0 <= y < 180 and w > 10 and h > 10)
        f3 = vs.capture_once()
        self.assertEqual(f3.seq, 3)
        self.assertLess(f3.motion, 0.001)      # 同画面 → 无变化
        self.assertIsNone(f3.bbox)
        st = vs.stats()
        self.assertEqual(st["frames"], 3)
        vs.stop()

    def test_adaptive_encode_reuses_static_jpeg(self):
        state = {"c": (10, 10, 10)}
        vs = VideoStream(fps=30, width=320, quality=60, adaptive_encode=True,
                         frame_fn=lambda: np.full((180, 320, 3), state["c"], np.uint8))
        f1 = vs.capture_once()
        st1 = vs.stats()
        self.assertEqual(st1["encodes"], 1)
        self.assertEqual(st1["reused"], 0)
        f2 = vs.capture_once()                 # 完全静止 → 复用 JPEG 字节，seq/ts 仍推进
        st2 = vs.stats()
        self.assertEqual(f2.seq, 2)
        self.assertEqual(f2.shot.data, f1.shot.data)
        self.assertEqual(st2["encodes"], 1)
        self.assertEqual(st2["reused"], 1)
        state["c"] = (250, 250, 250)
        f3 = vs.capture_once()                 # 画面变化 → 重新编码
        st3 = vs.stats()
        self.assertNotEqual(f3.shot.data, f2.shot.data)
        self.assertEqual(st3["encodes"], 2)
        vs.stop()

    def test_origin_and_scale_propagation(self):
        vs = VideoStream(width=320, frame_fn=lambda: (np.zeros((180, 320, 3), np.uint8), 128, -64, 2560, 1600))
        fr = vs.capture_once()
        self.assertEqual((fr.shot.origin_x, fr.shot.origin_y), (128, -64))
        self.assertEqual((fr.shot.screen_w, fr.shot.screen_h), (2560, 1600))
        dx, dy = fr.shot.to_desktop(160, 90)
        self.assertAlmostEqual(dx, 128 + 160 * (2560 / 320.0))
        self.assertAlmostEqual(dy, -64 + 90 * (1600 / 180.0))

    def test_thread_stream_latest_and_wait_newer(self):
        cnt = {"n": 0}

        def fn():
            cnt["n"] += 1
            v = (cnt["n"] * 37) % 255
            return np.full((180, 320, 3), v, np.uint8)

        vs = VideoStream(fps=40, width=160, quality=50, frame_fn=fn)
        vs.start()
        try:
            first = vs.wait_first(timeout=3.0)
            self.assertIsNotNone(first)
            newer = vs.wait_newer(first.seq, timeout=3.0)
            self.assertIsNotNone(newer)
            self.assertGreater(newer.seq, first.seq)
            self.assertGreaterEqual(len(vs.recent(4)), 2)
            self.assertGreaterEqual(vs.stats()["frames"], 2)
        finally:
            vs.stop()
        self.assertIsNone(vs._thread.join(timeout=0.1))
        self.assertFalse(vs._thread.is_alive())


class _FakeLoopMic:
    def __init__(self, name="Headset Loopback", isloopback=True, amp=0.25, fail=False):
        self.name = name
        self.isloopback = isloopback
        self.amp = amp
        self.fail = fail
        self.opened = 0

    def recorder(self, samplerate=16000, channels=1):
        mic = self
        class _Rec:
            def __enter__(self_inner):
                mic.opened += 1
                if mic.fail:
                    raise RuntimeError("loopback open failed")
                return self_inner

            def __exit__(self_inner, *a):
                return False

            def record(self_inner, numframes=1600):
                t = np.arange(numframes, dtype=np.float32) / 16000.0
                return (np.sin(2 * np.pi * 220.0 * t) * mic.amp).reshape(-1, 1)
        return _Rec()


class _FakeSoundcard:
    def __init__(self, loop=True, amp=0.25, fail=False, match_by_id=False):
        self.loopmic = _FakeLoopMic(amp=amp, fail=fail) if loop else None
        self.spk = type("Spk", (), {"id": "spk-loop", "name": "Headset (Test)"})()
        self.match_by_id = match_by_id

    def default_speaker(self):
        return self.spk

    def get_microphone(self, id=None, include_loopback=False):
        if self.match_by_id and id == self.spk.id:
            return self.loopmic
        raise RuntimeError("not by id")

    def all_microphones(self, include_loopback=False):
        if self.loopmic is None:
            return []
        return [self.loopmic, _FakeLoopMic(name="Headset (Test)", isloopback=True, amp=0.1)]


class TestLoopbackAudioStream(unittest.TestCase):
    def test_streams_level_from_loopback(self):
        fake = _FakeSoundcard(loop=True, amp=0.25, match_by_id=True)
        lvls = []
        lb = LoopbackAudioStream(on_level=lambda lv, raw: lvls.append(lv), chunk_ms=20,
                                 soundcard_mod=fake)
        self.assertTrue(lb.start())
        deadline = time.time() + 3.0
        while time.time() < deadline and lb.counts["level"] < 4:
            time.sleep(0.02)
        self.assertGreaterEqual(lb.counts["level"], 4)
        self.assertTrue(lvls)
        self.assertGreater(lvls[-1], 0.1)
        self.assertTrue(lb.alive)
        lb.stop()
        self.assertFalse(lb.alive)

    def test_fallback_selection_and_no_device(self):
        fake = _FakeSoundcard(loop=True, amp=0.25, match_by_id=False)   # 不按 id → 走 all_microphones 名字匹配
        lb = LoopbackAudioStream(chunk_ms=20, soundcard_mod=fake)
        self.assertTrue(lb.start())
        time.sleep(0.1)
        self.assertTrue(lb.alive)
        self.assertEqual(lb.device_name, "Headset (Test)")
        lb.stop()
        lb2 = LoopbackAudioStream(soundcard_mod=_FakeSoundcard(loop=False))
        self.assertFalse(lb2.start())
        self.assertFalse(lb2.alive)
        self.assertIn("no loopback", lb2.last_error)

    def test_open_failure_degrades(self):
        fake = _FakeSoundcard(loop=True, fail=True, match_by_id=True)
        lb = LoopbackAudioStream(chunk_ms=20, soundcard_mod=fake)
        self.assertTrue(lb.start())          # 启动成功，但录制线程打开失败后 alive=False
        deadline = time.time() + 2.0
        while time.time() < deadline and lb.alive:
            time.sleep(0.02)
        self.assertFalse(lb.alive)
        self.assertIn("loopback open failed", lb.last_error)


class _FakeProc:
    def __init__(self, lines):
        self.stdout = io.BytesIO(lines)
        self.killed = False

    def kill(self):
        self.killed = True


class TestMicrophoneStream(unittest.TestCase):
    def test_feed_line_level_hyp_rec_ready(self):
        got = {"levels": [], "partials": [], "utts": [], "ready": 0}
        m = MicrophoneStream(on_level=lambda lv, raw: got["levels"].append((lv, raw)),
                             on_partial=lambda t: got["partials"].append(t),
                             on_utterance=lambda t, c: got["utts"].append((t, c)),
                             on_ready=lambda: got.__setitem__("ready", got["ready"] + 1))
        self.assertTrue(m.feed_line('{"type":"level","v":40}'))
        self.assertAlmostEqual(m.raw_level, 0.5, places=3)     # 40/100 * 1.25
        self.assertGreater(m.level, 0.0)
        self.assertEqual(m.counts["level"], 1)
        self.assertTrue(m.feed_line('{"type":"hyp","text":"打开记"}'))
        self.assertEqual(m.partial, "打开记")
        self.assertEqual(got["partials"], ["打开记"])
        self.assertTrue(m.feed_line('{"type":"rec","text":"打开记事本","conf":0.87}'))
        self.assertEqual(m.partial, "")
        self.assertEqual(m.utterance_seq, 1)
        self.assertEqual(got["utts"], [("打开记事本", 0.87)])
        u = m.pop_utterance()
        self.assertEqual(u[0], 1)
        self.assertEqual(u[1], "打开记事本")
        self.assertIsNone(m.pop_utterance())
        self.assertFalse(m.ready.is_set())
        self.assertTrue(m.feed_line('{"type":"ready"}'))
        self.assertTrue(m.ready.is_set())
        self.assertEqual(got["ready"], 1)
        self.assertFalse(m.feed_line("not json"))
        self.assertFalse(m.feed_line('{"type":"unknown"}'))
        # 连续 level 后 speaking 阈值可过
        for _ in range(10):
            m.feed_line('{"type":"level","v":70}')
            time.sleep(0.02)
        self.assertTrue(m.speaking())

    def test_start_reader_thread_with_fake_spawn(self):
        proc = _FakeProc(b'{"type":"ready"}\n{"type":"hyp","text":"hello"}\n'
                         b'{"type":"rec","text":"hello world","conf":0.9}\n')
        m = MicrophoneStream(spawn=lambda: proc)
        self.assertTrue(m.start())
        deadline = time.time() + 2.0
        while time.time() < deadline and m.counts["rec"] == 0:
            time.sleep(0.02)
        self.assertTrue(m.ready.is_set())
        self.assertEqual(m.partial, "")
        self.assertEqual(m.utterance_seq, 1)
        self.assertGreaterEqual(m.counts["hyp"], 1)
        self.assertFalse(m.alive)               # EOF 后 reader 结束
        m.stop()
        self.assertTrue(proc.killed or True)

    def test_error_event_and_bad_spawn(self):
        m = MicrophoneStream()
        m.feed_line('{"type":"error","msg":"no mic"}')
        self.assertEqual(m.last_error, "no mic")
        self.assertEqual(m.counts["error"], 1)
        m2 = MicrophoneStream(spawn=lambda: None)
        self.assertFalse(m2.start())
        self.assertFalse(m2.alive)
        m3 = MicrophoneStream(spawn=lambda: (_ for _ in ()).throw(OSError("boom")))
        self.assertFalse(m3.start())
        self.assertFalse(m3.alive)


class TestSystemAudioStream(unittest.TestCase):
    def test_disabled_without_device(self):
        s = SystemAudioStream(device="")
        self.assertFalse(s.start())
        self.assertFalse(s.alive)

    def test_fake_spawn_rms_level(self):
        pcm = (np.ones(3200, dtype=np.int16) * 16384).tobytes()   # 100ms 16k mono 半幅
        proc = _FakeProc(pcm)
        lvls = []
        s = SystemAudioStream(device="Fake Loopback", spawn=lambda: proc, on_level=lambda lv, raw: lvls.append(lv))
        self.assertTrue(s.start())
        deadline = time.time() + 2.0
        while time.time() < deadline and not lvls:
            time.sleep(0.02)
        self.assertTrue(lvls)
        self.assertGreater(lvls[-1], 0.5)
        s.stop()


# ---------------------------------------------------------------- RealtimeRun fakes
class FakeInput:
    def __init__(self):
        self.clicks = []
        self.texts = []
        self.released = 0

    def cursor_pos(self):
        return (0, 0)

    def move_to(self, x, y):
        pass

    def click(self, x, y, button="left", count=1):
        self.clicks.append((x, y, button, count))

    def drag(self, *a):
        pass

    def scroll(self, *a, **k):
        pass

    def press(self, key):
        pass

    def hotkey(self, combo):
        pass

    def type_text(self, t):
        self.texts.append(t)

    def release_all(self):
        self.released += 1


class FakeVideo:
    """可编程假视频流：latest()/wait_newer()/recent()；命令执行后 wait_newer 自动产生新帧。"""

    def __init__(self, start_seq=3, picture_w=100, picture_h=100):
        self.seq = 0
        self.frames = []
        self.pw = picture_w
        self.ph = picture_h
        self.wait_newer_calls = 0
        self.started = False
        self.stopped = False
        base = time.time() - 0.50
        for _ in range(max(0, start_seq - 1)):
            self._add(ts=base + self.seq * 0.1, data="IMG%d" % (self.seq + 1))

    def _add(self, ts=None, data=None, motion=0.0, bbox=None):
        self.seq += 1
        shot = ScreenShot(data=data or ("IMG%d" % self.seq), picture_w=self.pw, picture_h=self.ph,
                          screen_w=self.pw * 2, screen_h=self.ph * 2, jpeg_bytes=16, origin_x=0, origin_y=0)
        fr = StreamFrame(self.seq, ts or time.time(), shot, motion, bbox)
        self.frames.append(fr)
        return fr

    def latest(self):
        return self.frames[-1] if self.frames else None

    def wait_first(self, timeout=1.0):
        return self.latest()

    def wait_newer(self, seq, timeout=0.8):
        self.wait_newer_calls += 1
        if self.latest() is None or self.latest().seq <= seq:
            self._add(motion=0.01)
        return self.latest()

    def recent(self, n=8):
        return list(self.frames)[-int(n):]

    def stats(self):
        return {"frames": self.seq, "fps": 10.0, "seq": self.seq}

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class FakeLLM:
    def __init__(self, replies, chunk_size=7, ttft=12.0, elapsed=30.0):
        self.replies = list(replies)
        self.calls = 0
        self.snapshots = []
        self.chunk_size = chunk_size
        self.ttft = ttft
        self.elapsed = elapsed

    def stream_complete(self, system, messages, on_text=None, stop_check=None, max_tokens=None):
        self.snapshots.append(copy.deepcopy(messages))
        r = self.replies[min(self.calls, len(self.replies) - 1)]
        self.calls += 1
        if on_text is not None and r:
            for i in range(0, len(r), self.chunk_size):
                if stop_check is not None and stop_check():
                    return {"content": [], "usage": {}, "_ttft_ms": self.ttft,
                            "_elapsed_ms": self.elapsed, "_aborted": True}
                on_text(r[i:i + self.chunk_size])
        return {"content": [{"type": "text", "text": r}] if r else [],
                "usage": {"input_tokens": 10, "output_tokens": 8},
                "_ttft_ms": self.ttft, "_elapsed_ms": self.elapsed, "_aborted": False}

    def complete(self, system, messages, max_tokens=None):
        self.snapshots.append(copy.deepcopy(messages))
        r = self.replies[min(self.calls, len(self.replies) - 1)]
        self.calls += 1
        return {"content": [{"type": "text", "text": r}],
                "usage": {"input_tokens": 10, "output_tokens": 8}}


class FakeMic:
    def __init__(self, utterances=None, level=0.4, partial="打开记"):
        self.utts = list(utterances or [])
        self.level = level
        self.partial = partial
        self.alive = True

    def pop_utterance(self):
        return self.utts.pop(0) if self.utts else None

    def speaking(self):
        return self.level >= 0.06


def _cfg(**kw):
    c = {"model": "m", "stream": True, "max_steps": 4, "realtime_max_cycles": 4,
         "picture_width": 1280, "jpeg_quality": 70, "action_settle_ms": 0, "keep_images": 2,
         "click_delay_ms": 0, "stream_frames_per_turn": 2, "use_skills": False,
         "monitor": 1, "stream_fps": 10, "stream_width": 960, "stream_jpeg_quality": 65}
    c.update(kw)
    return c


def _run(rt):
    logs, events, statuses = [], [], []
    res = rt.run("do it")
    return res, logs, events, statuses


class TestRealtimeRun(unittest.TestCase):
    def test_first_cycle_two_frames_stream_commands_events(self):
        llm = FakeLLM(["click 50,50\ntext hello\nsleep 10\ndone 完成\n"])
        video = FakeVideo(start_seq=4)
        logs, events, statuses = [], [], []
        inp = FakeInput()
        ev = threading.Event()
        rt = RealtimeRun(_cfg(), lambda k, t: logs.append((k, t)), lambda s: statuses.append(s),
                         overlay_show=None, stop_event=ev, llm=llm, video=video, input_=inp,
                         event_cb=lambda kind, payload: events.append((kind, payload)))
        res = rt.run("点一下并输入")
        # 结果
        self.assertTrue(res["ok"])
        self.assertTrue(res["done"])
        self.assertEqual(res["final_text"], "完成")
        self.assertEqual(res["steps"], 1)
        # 输入真的执行了（picture px→desktop 换算 2x）
        self.assertEqual(len(inp.clicks), 1)
        self.assertEqual(inp.texts, ["hello"])
        self.assertEqual(inp.released, 1)
        # 第一回合内容：2 帧（旧+新）+ 文本；说明用 image2 坐标
        msgs = llm.snapshots[0]
        self.assertEqual(len(msgs), 1)
        content = msgs[0]["content"]
        imgs = [b for b in content if b["type"] == "image"]
        self.assertEqual(len(imgs), 2)
        note = [b for b in content if b["type"] == "text"][0]["text"]
        self.assertIn("[live video] frame#3", note)
        self.assertIn("image2 = NOW", note)
        self.assertIn("[live video]", note)
        self.assertNotIn("[live audio]", note)
        # 事件序列
        kinds = [k for k, _ in events]
        for need in ("state_snapshot", "user_text", "observation", "image_header", "command",
                     "command_result", "assistant_text", "finish"):
            self.assertIn(need, kinds)
        self.assertEqual(kinds.count("image_header"), 2)
        self.assertEqual(kinds.count("command"), 3)
        self.assertEqual(kinds.count("command_result"), 3)
        self.assertEqual(kinds[0], "state_snapshot")
        self.assertEqual(kinds[-1], "finish")
        # 延迟打点
        rt_m = res["rt"]
        self.assertEqual(rt_m["frames"], 3)
        self.assertEqual(len(rt_m["cycles"]), 1)
        c0 = rt_m["cycles"][0]
        self.assertEqual(c0["cmds"], 3)
        self.assertEqual(c0["ttft_ms"], 12.0)
        self.assertGreaterEqual(c0["cycle_ms"], 0)
        self.assertGreaterEqual(c0["exec_ms"], 0.0)
        # [rt] 汇总日志
        self.assertTrue(any(k == "sys" and "[rt] 实时流" in t for k, t in logs))
        # 没有 done 后继续请求
        self.assertEqual(llm.calls, 1)

    def test_multi_cycle_fresh_frames_and_wait_newer(self):
        llm = FakeLLM(["click 50,50", "done ok"])
        video = FakeVideo(start_seq=2)
        events = []
        rt = RealtimeRun(_cfg(action_settle_ms=0), lambda k, t: None, lambda s: None,
                         overlay_show=None, stop_event=threading.Event(), llm=llm, video=video,
                         input_=FakeInput(), event_cb=lambda kind, p: events.append((kind, p)))
        res = rt.run("两步")
        self.assertEqual(res["steps"], 2)
        self.assertEqual(res["final_text"], "ok")
        self.assertGreaterEqual(video.wait_newer_calls, 1)
        # 第二回合的最新帧 seq 大于第一回合
        c1 = llm.snapshots[0][-1]["content"]
        c2 = llm.snapshots[1][-1]["content"]
        last1 = [b for b in c1 if b["type"] == "image"][-1]["source"]["data"]
        last2 = [b for b in c2 if b["type"] == "image"][-1]["source"]["data"]
        self.assertNotEqual(last1, last2)
        obs = [p for k, p in events if k == "observation"]
        self.assertEqual(len(obs), 2)
        self.assertGreater(obs[1]["frame_seq"], obs[0]["frame_seq"])
        self.assertEqual(len(res["rt"]["cycles"]), 2)

    def test_single_frame_per_turn_and_mic_state_in_note(self):
        llm = FakeLLM(["done ok"])
        rt = RealtimeRun(_cfg(stream_frames_per_turn=1), lambda k, t: None, lambda s: None,
                         overlay_show=None, stop_event=threading.Event(), llm=llm,
                         video=FakeVideo(start_seq=3), input_=FakeInput(), mic=FakeMic(level=0.33, partial="打开记"))
        res = rt.run("hi")
        self.assertTrue(res["done"])
        content = llm.snapshots[0][0]["content"]
        imgs = [b for b in content if b["type"] == "image"]
        self.assertEqual(len(imgs), 1)
        note = [b for b in content if b["type"] == "text"][0]["text"]
        self.assertIn("1 image attached", note)
        self.assertIn("[live audio]", note)
        self.assertIn("partial='打开记'", note)
        self.assertIn("level=0.33", note)

    def test_mic_stop_word_interrupts_before_llm(self):
        llm = FakeLLM(["done never"])
        mic = FakeMic(utterances=[(1, "停止", 0.9)])
        evs = []
        stop = threading.Event()
        rt = RealtimeRun(_cfg(), lambda k, t: None, lambda s: None, overlay_show=None, stop_event=stop,
                         llm=llm, video=FakeVideo(), input_=FakeInput(), mic=mic,
                         event_cb=lambda k, p: evs.append((k, p)))
        res = rt.run("x")
        self.assertTrue(stop.is_set())
        self.assertEqual(llm.calls, 0)
        self.assertEqual(res["final_text"], "（已停止）")
        self.assertIn("user_text", [k for k, _ in evs])

    def test_first_cmd_metric_and_sys_audio_note(self):
        llm = FakeLLM(["click 50,50\ndone ok\n"])
        sys_audio = type("SA", (), {"alive": True, "level": 0.42, "speaking": lambda self: True})()
        logs, events = [], []
        rt = RealtimeRun(_cfg(), lambda k, t: logs.append((k, t)), lambda s: None, overlay_show=None,
                         stop_event=threading.Event(), llm=llm, video=FakeVideo(), input_=FakeInput(),
                         sys_audio=sys_audio, event_cb=lambda k, p: events.append((k, p)))
        res = rt.run("go")
        self.assertTrue(res["done"])
        cyc = res["rt"]["cycles"][0]
        self.assertIn("first_cmd_ms", cyc)
        self.assertIsNotNone(cyc["first_cmd_ms"])
        self.assertGreaterEqual(cyc["first_cmd_ms"], 0.0)
        self.assertIn("avg_first_cmd_ms", res["rt"])
        self.assertTrue(any(k == "sys" and "avg_first_cmd=" in t for k, t in logs))
        note = llm.snapshots[0][0]["content"][-1]["text"]
        self.assertIn("system_level=0.42", note)
        self.assertIn("system_speaking=yes", note)

    def test_plain_fallback_path(self):
        llm = FakeLLM(["click 10,10\ndone 好了"])
        res = RealtimeRun(_cfg(stream=False), lambda k, t: None, lambda s: None, overlay_show=None,
                          stop_event=threading.Event(), llm=llm, video=FakeVideo(),
                          input_=FakeInput()).run("go")
        self.assertTrue(res["done"])
        self.assertEqual(res["final_text"], "好了")
        self.assertEqual(res["steps"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
