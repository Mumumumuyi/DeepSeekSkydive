# -*- coding: utf-8 -*-
"""离线回归：流式断句、提前打开、插话暂停、控件编号、风险确认。"""
import json
import os
import sys
import threading
import time
import unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "src"), os.path.join(ROOT, "assets"), os.path.join(ROOT, "tests")]
import asr  # noqa: E402
import controls  # noqa: E402
import quick  # noqa: E402
import voice_runner as vr  # noqa: E402
from capture import ScreenShot  # noqa: E402
from dsl import Executor  # noqa: E402
from realtime import Prefetch, RealtimeRun, same_words  # noqa: E402

SHOT = ScreenShot(data="", picture_w=1600, picture_h=900, screen_w=2000, screen_h=1000, coord_space=1000)


class FakeAsr:
    """把每块里的数值当成「字」；静音块不出字。"""

    def new_stream(self):
        return []

    def feed(self, s, x):
        s.extend(int(round(v * 10)) for v in x[::vr.BLOCK] if v)

    def text(self, s):
        return "".join("零一二三四五六七八九"[v] for v in s)


def run_seg(script, **kw):
    ev = []
    seg = vr.Segmenter(lambda x: bool(x[0]), FakeAsr(), lambda k, t: ev.append((k, t)), silence_ms=450, **kw)
    for v, n in script:
        for _ in range(n):
            seg.push(np.full(vr.BLOCK, v / 10.0, dtype=np.float32))
    return ev


class TestSegmenter(unittest.TestCase):
    def test_pause_then_continue_is_one_sentence_without_duplicates(self):
        ev = run_seg([(0, 10), (1, 1), (0, 6), (2, 1), (0, 20)])
        self.assertEqual([t for k, t in ev if k == "final"], ["一二"])
        self.assertIn(("settled", "一"), ev)

    def test_silence_only_emits_nothing(self):
        self.assertEqual(run_seg([(0, 60)]), [])

    def test_unfinished_sentence_waits_longer(self):
        self.assertTrue(vr.unfinished("打开微信，然后"))
        self.assertTrue(vr.unfinished("帮我把"))
        self.assertFalse(vr.unfinished("打开微信"))
        self.assertFalse(vr.unfinished("向下滚动。"))

    def test_refined_text_wins_unless_it_is_nonsense(self):
        self.assertEqual(vr.pick("打开 tot code", "打开Claude Code"), "打开Claude Code")
        self.assertEqual(vr.pick("打开微信发消息", ""), "打开微信发消息")
        self.assertEqual(vr.pick("打开微信", "谢谢观看请订阅我的频道点赞转发"), "打开微信")

    def test_refine_result_is_used_for_final(self):
        class J:
            text, done = "二二", threading.Event()
        J.done.set()
        ev = run_seg([(1, 2), (0, 20)], refine=lambda a: J)
        self.assertEqual(ev[-1], ("final", "二二"))


class TestLiveStream(unittest.TestCase):
    def _stream(self, lines, **kw):
        class P:
            stdin = type("I", (), {"write": lambda s, t: sent.append(json.loads(t)), "flush": lambda s: None})()
            stdout = iter(json.dumps(x) + "\n" for x in lines)
            kill = staticmethod(lambda: None)
        sent = []
        st = asr.LiveVoiceStream(spawn=lambda: P, stream_factory=lambda cb: type(
            "S", (), {"start": lambda s: None, "stop": lambda s: None, "close": lambda s: None})(), **kw)
        st.start()
        time.sleep(0.25)
        st.stop()
        return sent

    def test_quick_command_ends_early_and_only_once(self):
        got = []
        sent = self._stream([{"type": "ready"}, {"type": "start"}, {"type": "settled", "text": "向下滚动"},
                             {"type": "final", "text": "向下滚动"}, {"type": "start"}, {"type": "final", "text": "停"}],
                            on_utterance=lambda t, c: got.append(t), is_complete=lambda t: t == "向下滚动")
        self.assertEqual(got, ["向下滚动", "停"])
        self.assertIn({"op": "reset"}, sent)

    def test_partial_and_start_callbacks(self):
        log = []
        self._stream([{"type": "ready"}, {"type": "start"}, {"type": "partial", "text": "打开"},
                      {"type": "settled", "text": "打开那个"}], on_start=lambda: log.append("start"),
                     on_partial=log.append, on_settled=lambda t: log.append("S:" + t))
        self.assertEqual(log, ["start", "打开", "打开那个", "S:打开那个"])


class TestEarlyAndFiller(unittest.TestCase):
    q = quick.QuickActions({"微信": "wx", "微信读书": "wxr"})

    def test_opens_only_after_the_name_is_complete(self):
        self.assertIsNone(self.q.early("打开微信"))             # 可能是「微信读书」
        self.assertEqual(self.q.early("打开微信，然后")[2], "wx")
        self.assertEqual(self.q.early("帮我打开微信读书然后翻页")[2], "wxr")
        self.assertIsNone(self.q.early("不要打开微信，然后"))
        self.assertIsNone(self.q.early("打开不存在的东西，然后"))

    def test_settled_waits_when_the_app_name_may_go_on(self):
        self.assertIsNone(self.q.settled("打开微信"))
        self.assertEqual(self.q.settled("打开微信读书")[2], "wxr")
        self.assertEqual(self.q.settled("向下滚动")[1], "wheel")

    def test_filler(self):
        for s in ("嗯", "嗯嗯。", "好的", "对", "OK", ""):
            self.assertTrue(quick.is_filler(s), s)
        for s in ("不对", "停", "点左边那个", "好了停下", "取消"):
            self.assertFalse(quick.is_filler(s), s)


class TestControls(unittest.TestCase):
    T = controls.pick([("button", "保存", (900, 480, 1100, 520)), ("button", "发送", (0, 0, 100, 50)),
                       ("button", "画面外", (5000, 0, 5100, 50)), ("button", "", (10, 10, 50, 50))], (0, 0, 2000, 1000))

    def test_numbers_become_exact_coordinates(self):
        self.assertEqual([i.name for i in self.T.items], ["保存", "发送"])
        self.assertEqual(self.T.resolve("click #1", SHOT), "click 500,500")
        self.assertIsNone(self.T.resolve("click #77", SHOT))
        self.assertEqual(self.T.resolve("text 工单 #1", SHOT), "text 工单 #1")

    def test_too_many_keeps_what_the_user_mentioned(self):
        raw = [("item", "第%d项" % i, (0, i, 50, i + 9)) for i in range(300)] + [("button", "导出报表", (0, 400, 50, 420))]
        t = controls.pick(raw, (0, 0, 2000, 1000), "帮我导出报表")
        self.assertEqual(len(t.items), controls.MAX_ITEMS)
        self.assertIn("导出报表", [i.name for i in t.items])

    def test_risk(self):
        it = lambda n, r="button": controls.Item(1, r, n, (0, 0, 9, 9))
        self.assertEqual(controls.risk_of(it("发送"), "帮我写封邮件"), "send")
        self.assertIsNone(controls.risk_of(it("发送"), "写好就发送"))
        self.assertEqual(controls.risk_of(it("发送"), "写好，但不要发送"), "send")
        self.assertEqual(controls.risk_of(it("立即付款"), "帮我付款"), "pay")
        self.assertIsNone(controls.risk_of(it("保存"), ""))
        self.assertIsNone(controls.risk_of(it("关于删除旧文件的会议纪要请大家查收一下", "item"), ""))


class Inp:
    def __init__(self):
        self.clicks = []

    def click(self, x, y, b="left", count=1):
        self.clicks.append((round(x), round(y)))


class Llm:
    def __init__(self, reply, gate=None):
        self.reply, self.gate = reply, gate

    def stream_complete(self, system, messages, on_text=None, stop_check=None, max_tokens=None):
        for part in self.reply:
            if stop_check():
                return {"usage": {}, "_aborted": True}
            on_text(part)
        return {"usage": {}}


def cycle(reply, said="", confirm=None, prepare=None):
    inp = Inp()
    rt = RealtimeRun({}, lambda *a: None, lambda *a: None, None, threading.Event(), confirm_cb=confirm, input_=inp)
    rt._system_prompt, rt._said, rt._table = "", said, TestControls.T
    if prepare:
        prepare(rt)
    out = rt._cycle(Llm(reply), Executor(inp, click_delay_ms=0, confirm_cb=confirm), [], SHOT, 1, True)
    return inp.clicks, out


class TestLoop(unittest.TestCase):
    def test_click_by_number(self):
        self.assertEqual(cycle(["click #1\n"])[0], [(1000, 500)])

    def test_unknown_number_does_nothing(self):
        clicks, out = cycle(["click #9\nclick #1\n"])
        self.assertEqual(clicks, [])
        self.assertIn("no such control", out["results"][0])

    def test_risky_button_needs_user(self):
        asked = []
        self.assertEqual(cycle(["click #2\n"], "看看", lambda t: asked.append(t) or False)[0], [])
        self.assertEqual(asked, ["点击「发送」"])
        self.assertEqual(cycle(["click 25,25\n"], "看看", None)[0], [])        # 用坐标点也一样；没有界面按拒绝
        self.assertEqual(len(cycle(["click #2\n"], "看看", lambda t: True)[0]), 1)
        self.assertEqual(len(cycle(["click #2\n"], "发送出去", None)[0]), 1)

    def test_hold_pauses_then_continues_on_filler(self):
        def prep(rt):
            rt.hold(True)
            threading.Timer(0.3, rt.hold, (False,)).start()
        t0 = time.time()
        clicks, _ = cycle(["click #1\n"], prepare=prep)
        self.assertEqual(len(clicks), 1)
        self.assertGreaterEqual(time.time() - t0, 0.28)

    def test_hold_then_real_correction_drops_the_action(self):
        def prep(rt):
            rt.hold(True)
            threading.Timer(0.2, rt.steer, ("点左边那个",)).start()
        clicks, out = cycle(["click #1\n"], prepare=prep)
        self.assertEqual((clicks, out["interrupt"]), ([], "steer"))

    def test_same_words_ignores_punctuation(self):
        self.assertTrue(same_words("打开 GitHub 看看", "打开GitHub，看看。"))
        self.assertFalse(same_words("点左边", "点右边"))

    def test_prefetch_builds_messages_in_background(self):
        seen = []

        class L:
            def stream_complete(self, system, messages, on_text=None, stop_check=None):
                seen.append(messages)
                return {"usage": {}}
        p = Prefetch(L(), "", lambda: (["m"], TestControls.T), "x", None)
        time.sleep(0.1)
        self.assertEqual((seen, p.table), ([["m"]], TestControls.T))


if __name__ == "__main__":
    unittest.main(verbosity=1)
