# -*- coding: utf-8 -*-
"""提速相关：本地秒执行 / 官方线路与备用 / 提前问 / 边说边识别。"""
import os
import sys
import threading
import time
import unittest
from unittest import mock

import numpy as np
import requests

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import asr  # noqa: E402
import llm  # noqa: E402
import quick  # noqa: E402
from realtime import RealtimeRun  # noqa: E402
from test_llm import FakeSSE, SSE_LINES  # noqa: E402
from test_stream_realtime import FakeInput, FakeLLM, FakeVideo, _cfg  # noqa: E402


class TestQuick(unittest.TestCase):
    q = quick.QuickActions({"记事本": "NP", "微信": "WX", "Google Chrome": "CH", "计算器": "CALC"})

    def test_simple_phrases(self):
        for text, label in (("向下滚动", "向下滚动"), ("请帮我往下滑一点。", "向下滚动"), ("复制一下", "已复制"),
                            ("声音大一点", "音量已调大"), ("返回桌面", "已显示桌面"), ("刷新", "已刷新"),
                            ("打开微信", "正在打开 微信"), ("帮我打开记事本吧", "正在打开 记事本"),
                            ("打开谷歌浏览器", "正在打开 谷歌浏览器")):
            hit = self.q.match(text)
            self.assertIsNotNone(hit, text)
            self.assertEqual(hit[0], label)

    def test_anything_more_goes_to_model(self):
        for text in ("打开记事本写一句你好", "复制第三段", "保存到桌面", "删除", "关闭窗口", "发送", "付款", "提交",
                     "向下滚动到评论区然后点赞", "打开不存在的软件", "刷新率是多少", "", "这个按钮是干嘛的"):
            self.assertIsNone(self.q.match(text), text)

    def test_copy_does_not_use_ctrl_c(self):
        self.assertEqual(self.q.match("复制")[2], "ctrl+insert")


class TestRoute(unittest.TestCase):
    def setUp(self):
        llm._clients.clear()
        self.cfg = {"base_url": "https://main", "api_key": "env:SKYDIVE_TEST_KEY", "model": "m1",
                    "fallback_base_url": "http://backup", "fallback_api_key": "p", "fallback_model": "m2"}

    def test_key_from_env_and_connection_reused(self):
        with mock.patch.dict(os.environ, {"SKYDIVE_TEST_KEY": "abc"}):
            c = llm.shared_client(self.cfg)
            self.assertEqual((c.api_key, c.base_url), ("abc", "https://main"))
            self.assertIs(llm.shared_client(dict(self.cfg)), c)

    def test_missing_key_uses_backup(self):
        os.environ.pop("SKYDIVE_TEST_KEY", None)
        self.assertEqual(llm.shared_client(self.cfg).base_url, "http://backup")

    def test_falls_back_on_outage_not_on_bad_request(self):
        with mock.patch.dict(os.environ, {"SKYDIVE_TEST_KEY": "abc"}):
            c = llm.shared_client(self.cfg)
        why = []
        c.on_fallback = why.append
        c._sleep = lambda s: None
        with mock.patch.object(c.session, "post", side_effect=requests.ConnectionError("down")), \
                mock.patch.object(c.fallback.session, "post", return_value=FakeSSE(SSE_LINES)) as b:
            data = c.stream_complete("s", [])
        self.assertIn("done", llm.LLMClient.text_of(data))
        self.assertEqual(b.call_args.kwargs["json"]["model"], "m2")
        self.assertEqual(len(why), 1)
        bad = mock.Mock(status_code=400, text="bad", headers={})
        with mock.patch.object(c.session, "post", return_value=bad), \
                mock.patch.object(c.fallback.session, "post") as b:
            with self.assertRaises(llm.LLMError):
                c.stream_complete("s", [])
            b.assert_not_called()


class TestHedge(unittest.TestCase):
    def client(self, delays):
        c = llm.LLMClient("http://x", "k", "m")
        calls = []

        def stream(system, messages, on_text=None, stop_check=None, max_tokens=None):
            n = len(calls)
            calls.append(n)
            time.sleep(delays[n])
            if stop_check():
                return {"usage": {}, "_aborted": True}
            on_text("from %d\n" % n)
            return {"usage": {}, "_aborted": False}
        c.stream_complete = stream
        return c, calls

    def test_fast_reply_sends_only_one(self):
        c, calls = self.client([0.05])
        got = []
        c.stream_hedged("", [], got.append, hedge_after=0.3)
        self.assertEqual((got, calls), (["from 0\n"], [0]))

    def test_slow_reply_is_overtaken_without_mixing(self):
        c, calls = self.client([0.9, 0.05])
        got, t0 = [], time.time()
        d = c.stream_hedged("", [], got.append, hedge_after=0.2)
        self.assertLess(time.time() - t0, 0.6)
        time.sleep(0.9)
        self.assertEqual((got, d["_hedged"]), (["from 1\n"], True))

    def test_stop_returns_at_once_while_waiting(self):
        c, _ = self.client([2.0, 2.0])
        t0 = time.time()
        d = c.stream_hedged("", [], None, stop_check=lambda: time.time() - t0 > 0.1)
        self.assertTrue(d["_aborted"])
        self.assertLess(time.time() - t0, 0.4)


class SlowLLM(FakeLLM):
    def stream_complete(self, *a, **k):
        time.sleep(0.4)
        return super().stream_complete(*a, **k)


class TestPrefetch(unittest.TestCase):
    def go(self, text, change=False):
        thumb = np.zeros((90, 160), np.int16)
        video = FakeVideo()
        for f in video.frames:
            f.thumb = thumb
        model = SlowLLM(["click 5,5\ndone ok"])
        inp = FakeInput()
        mk = lambda: RealtimeRun(_cfg(), lambda *a: None, lambda s: None, None, threading.Event(),
                                 llm=model, video=video, input_=inp)
        pre = mk().speculate("点一下按钮")
        time.sleep(0.6)
        self.assertEqual(inp.clicks, [])                # 提交之前绝不执行
        if change:
            video._add().thumb = thumb + 50
        rt = mk()
        rt.prefetch = pre
        t0 = time.time()
        res = rt.run(text)
        return res, model.calls, inp.clicks, time.time() - t0

    def test_hit_is_instant(self):
        res, calls, clicks, dt = self.go("点一下按钮")
        self.assertEqual((calls, len(clicks), res["final_text"]), (1, 1, "ok"))
        self.assertLess(dt, 0.2)

    def test_change_elsewhere_keeps_result_but_near_target_does_not(self):
        import stream
        a = np.zeros((90, 160), np.int16)
        far, near = a.copy(), a.copy()
        far[70:80, 100:150] = 90
        near[8:12, 14:18] = 90
        v = FakeVideo()
        fr = [v._add() for _ in range(3)]
        for f, t in zip(fr, (a, far, near)):
            f.thumb = t
        self.assertTrue(stream.same_around(fr[0], fr[1], 100, 110))
        self.assertFalse(stream.same_around(fr[0], fr[2], 100, 110))
        self.assertLess(stream.changed_fraction(fr[0], fr[1]), 0.25)

    def test_changed_text_or_screen_asks_again(self):
        self.assertEqual(self.go("点另一个按钮")[1], 2)
        res, calls, clicks, _ = self.go("点一下按钮", change=True)
        self.assertEqual((calls, len(clicks)), (2, 1))


class TestLiveAsr(unittest.TestCase):
    def run_stream(self, texts, complete=None, silence=900):
        """按真实节奏喂 0.8 秒人声 + 静音；返回 (成句, 出句时距离说完多久, 识别次数)。"""
        got, calls, settled = [], [], []
        t_end = [0.0]
        feed = {}

        class Dev:
            def __init__(self, cb):
                feed["cb"] = cb

            def start(self):
                pass

            stop = close = start

        def rec(audio, sr):
            calls.append(len(audio))
            return texts
        s = asr.CcVoiceStream(transcribe_fn=rec, stream_factory=Dev, silence_ms=silence, on_settled=settled.append,
                              on_utterance=lambda t, c: got.append((t, time.time() - t_end[0])), is_complete=complete)
        s.start()
        s.ready.wait(2)
        rng = np.random.default_rng(0)
        for i in range(75):
            loud = 12 <= i < 37
            feed["cb"]((rng.normal(0, 0.12 if loud else 0.0005, 512)).astype(np.float32))
            if i == 37:
                t_end[0] = time.time()
            time.sleep(0.032)
        time.sleep(0.1)
        s.stop()
        return got, len(calls), settled

    def test_quick_command_ends_early(self):
        got, _, _ = self.run_stream("向下滚动", complete=lambda t: True)
        self.assertEqual([g[0] for g in got], ["向下滚动"])
        self.assertLess(got[0][1], 0.55)                # 不等满 900ms 静音

    def test_normal_sentence_waits_and_reuses_result(self):
        got, _, settled = self.run_stream("帮我写封邮件", complete=lambda t: False)
        self.assertEqual([g[0] for g in got], ["帮我写封邮件"])
        self.assertGreater(got[0][1], 0.75)
        self.assertIn("帮我写封邮件", settled)             # 静音判定前就拿到整句，可提前问模型


if __name__ == "__main__":
    unittest.main(verbosity=2)
