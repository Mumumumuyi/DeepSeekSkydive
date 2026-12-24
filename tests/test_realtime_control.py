# -*- coding: utf-8 -*-
"""v0.14 行为回归：坐标系 / 打断 / 追加指令 / 真人接管 / 确认门 / 画面稳定 / 放大 / 停滞保护。"""
import os
import sys
import threading
import time
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from capture import ScreenShot  # noqa: E402
from dsl import Executor, describe, parse_command  # noqa: E402
from input_win import WindowsInput, InputInterrupted, move_duration  # noqa: E402
from realtime import RealtimeRun  # noqa: E402
from stream import VideoStream, change_between  # noqa: E402
from user_guard import PhysicalInputMonitor  # noqa: E402
from test_stream_realtime import FakeInput, FakeLLM, FakeVideo, _cfg  # noqa: E402


class Mon:
    last_move = 0.0
    last_action = 0.0

    def last_any(self):
        return max(self.last_move, self.last_action)


def make(llm, inp=None, stop=None, **kw):
    logs = []
    rt = RealtimeRun(_cfg(**kw.pop("cfg", {})), lambda k, t: logs.append((k, t)), lambda s: None,
                     overlay_show=None, stop_event=stop or threading.Event(), llm=llm,
                     video=kw.pop("video", None) or FakeVideo(), input_=inp or FakeInput(), **kw)
    return rt, logs


def note_of(llm, i):
    return llm.snapshots[i][-1]["content"][-1]["text"]


class TestCoordSpace(unittest.TestCase):
    shot = ScreenShot(data="", picture_w=1600, picture_h=1000, screen_w=2560, screen_h=1600,
                      origin_x=-2560, coord_space=1000)

    def test_normalized_mapping(self):
        self.assertEqual(self.shot.to_desktop(500, 500), (-1280.0, 800.0))

    def test_out_of_range_is_rejected_not_clamped(self):
        inp = FakeInput()
        out = Executor(inp, click_delay_ms=0).execute(parse_command("click 1177,693"), self.shot)
        self.assertFalse(out.ok)
        self.assertTrue(out.halt)
        self.assertEqual(inp.clicks, [])

    def test_prose_starting_with_click_is_not_a_click(self):
        self.assertIsNone(parse_command("Click the Save button to continue."))
        self.assertEqual(parse_command("click right 5,6").params["button"], "right")
        self.assertIsNotNone(parse_command("click"))


class TestReplyGating(unittest.TestCase):
    def test_denied_confirm_skips_rest_of_reply(self):
        inp = FakeInput()
        llm = FakeLLM(["confirm 删除文件\nclick 10,10\npress delete\ndone 已删除", "done 已取消"])
        rt, _ = make(llm, inp, confirm_cb=lambda t: False)
        res = rt.run("x")
        self.assertEqual(inp.clicks, [])
        self.assertEqual(llm.calls, 2)
        self.assertEqual(res["final_text"], "已取消")
        self.assertIn("拒绝", note_of(llm, 1))
        # 历史里不能出现没执行的命令
        self.assertNotIn("click 10,10", str(llm.snapshots[1][1]["content"]))

    def test_failed_command_skips_dependents(self):
        class Bad(FakeInput):
            def click(self, *a, **k):
                raise RuntimeError("boom")
        inp = Bad()
        llm = FakeLLM(["click 5,5\ntext secret\n", "done ok"])
        make(llm, inp)[0].run("x")
        self.assertEqual(inp.texts, [])
        self.assertIn("ERR", note_of(llm, 1))


class TestPrematureDone(unittest.TestCase):
    def test_multi_step_done_must_be_verified(self):
        inp = FakeInput()
        llm = FakeLLM(["click 1,1\ndone 全部完成", "click 2,2", "done 真的完成"])
        res = make(llm, inp)[0].run("先点 NEXT，然后点 FINISH")
        self.assertEqual((len(inp.clicks), res["final_text"]), (2, "真的完成"))
        self.assertIn("before seeing its result", note_of(llm, 1))

    def test_single_action_finishes_at_once(self):
        llm = FakeLLM(["click 1,1\ndone 好了"])
        self.assertEqual(make(llm)[0].run("点击保存按钮")["final_text"], "好了")
        self.assertEqual(llm.calls, 1)


class TestSteer(unittest.TestCase):
    def test_steer_interrupts_and_reaches_model(self):
        holder = {}

        class In(FakeInput):
            def click(self, *a, **k):
                super().click(*a, **k)
                holder["rt"].steer("改成点取消")
        inp = In()
        llm = FakeLLM(["click 1,1\ntext nope\ndone 好", "done 已改"])
        holder["rt"], _ = make(llm, inp)
        res = holder["rt"].run("点确定")
        self.assertEqual(inp.texts, [])
        self.assertEqual(res["final_text"], "已改")
        self.assertIn("[user update] 改成点取消", note_of(llm, 1))
        self.assertEqual(holder["rt"].pending_steer(), [])


class TestTakeover(unittest.TestCase):
    def test_user_input_pauses_then_resumes(self):
        mon = Mon()

        class In(FakeInput):
            def click(self, *a, **k):
                super().click(*a, **k)
                mon.last_action = time.time()
        inp = In()
        llm = FakeLLM(["click 1,1\ntext nope\n", "done ok"])
        rt, logs = make(llm, inp, monitor=mon)
        t0 = time.time()
        rt.run("x")
        self.assertGreaterEqual(time.time() - t0, 1.1)
        self.assertEqual(inp.texts, [])
        self.assertGreaterEqual(inp.released, 2)      # 接管时 + 收尾
        self.assertIn("[notice] the user just used", note_of(llm, 1))
        self.assertTrue(any("让出控制" in t for _, t in logs))

    def test_monitor_ignores_injected_and_jitter(self):
        inj = [100.0]
        m = PhysicalInputMonitor(lambda: inj[0])
        m.feed(True, 0, 500, 0, now=100.1)            # 自己刚注入的
        self.assertEqual(m.last_any(), 0.0)
        m.feed(True, 7, 3, 0, now=101.0)              # 桌面轻微震动
        self.assertEqual(m.last_any(), 0.0)
        m.feed(True, 7, 30, 0, now=101.1)
        self.assertEqual(m.last_move, 101.1)
        m.feed(False, 0, now=105.0)                   # 触控板/虚拟设备且不是我们注入的
        self.assertEqual(m.last_action, 105.0)


class TestInput(unittest.TestCase):
    def test_typing_can_be_aborted(self):
        sent = []
        inp = WindowsInput(abort_check=lambda: len(sent) >= 6)
        inp._send = sent.extend
        with self.assertRaises(InputInterrupted):
            inp.type_text("x" * 50)
        self.assertLessEqual(len(sent), 6)

    def test_drag_always_releases(self):
        sent = []
        inp = WindowsInput(abort_check=lambda: len(sent) > 5)
        inp._send = sent.extend
        inp.cursor_pos = lambda: (0, 0)
        with self.assertRaises(InputInterrupted):
            inp.drag(0, 0, 500, 500)
        self.assertEqual(sent[-1].u.mi.dwFlags, 0x0004)
        self.assertEqual(inp._held_buttons, set())

    def test_move_duration_log_scaled(self):
        self.assertAlmostEqual(move_duration(600, "balanced"), 0.14)
        self.assertGreater(move_duration(60) / 60, move_duration(600) / 600)
        self.assertEqual(move_duration(600, "fast"), 0.0)


class TestVideo(unittest.TestCase):
    def test_small_change_is_not_served_stale(self):
        """小输入框多几个字：均差低于旧阈值，但必须重新编码。"""
        img = np.full((900, 1600, 3), 255, np.uint8)
        vs = VideoStream(width=1600, frame_fn=lambda: img.copy())
        a = vs.capture_once()
        img[400:416, 600:640] = 160
        b = vs.capture_once()
        self.assertLess(b.motion, 0.0002)             # 旧实现会在这里复用旧图
        self.assertNotEqual(a.shot.data, b.shot.data)
        x1, y1, x2, y2 = change_between(a, b)
        self.assertTrue(x1 <= 375 <= 400 <= x2 and y1 <= 445 and y2 >= 462)
        self.assertEqual(change_between(b, vs.capture_once()), ())

    def test_wait_settled_waits_for_late_reaction(self):
        t0 = time.time()

        def fn():
            v = 0 if time.time() - t0 < 0.5 else 200  # 应用 0.5s 后才有反应
            return np.full((180, 320, 3), v, np.uint8)
        vs = VideoStream(fps=30, width=320, frame_fn=fn).start()
        try:
            base = vs.wait_first()
            fr = vs.wait_settled(time.time(), baseline=base)
            self.assertNotEqual(change_between(base, fr), ())
        finally:
            vs.stop()

    def test_crop_frame_maps_back_to_desktop(self):
        vs = VideoStream(width=1600, coord_space=1000,
                         frame_fn=lambda: np.zeros((1600, 2560, 3), np.uint8))
        vs.capture_once()
        fr = vs.crop_frame((1000, 600, 1640, 1000))
        self.assertEqual(fr.shot.desktop_rect(), (1000, 600, 640, 400))
        self.assertEqual(fr.shot.to_desktop(500, 500), (1320.0, 800.0))


class TestStallAndZoom(unittest.TestCase):
    def test_repeated_noop_stops(self):
        thumb = np.zeros((90, 160), np.int16)

        class V(FakeVideo):
            def _add(self, *a, **k):
                fr = super()._add(*a, **k)
                fr.thumb = thumb
                return fr
        llm = FakeLLM(["press f5"] * 10)
        rt, _ = make(llm, video=V(), cfg={"realtime_max_cycles": 10})
        res = rt.run("x")
        self.assertEqual(llm.calls, 3)
        self.assertFalse(res["done"])
        self.assertIn("没有让屏幕变化", res["final_text"])
        self.assertIn("previous picture] none", note_of(llm, 1))

    @staticmethod
    def _video(draw):
        """draw(thumb, n)：第 n 帧的画面。"""
        class V(FakeVideo):
            def _add(self, *a, **k):
                fr = super()._add(*a, **k)
                fr.thumb = np.zeros((90, 160), np.int16)
                draw(fr.thumb, self.seq)
                return fr
        return V()

    def test_no_second_submit_even_if_other_windows_move(self):
        import realtime

        def noisy(t, n):
            t[60:85, 100:150] = 30 * (n % 3)                    # 别的窗口一直在滚动
        for replies in (["click 5,5", "click 6,5", "done ok"], ["click 5,5", "zoom 1,1,40,40", "click 6,5", "done ok"]):
            inp = FakeInput()
            rt, _ = make(FakeLLM(replies), inp, video=self._video(noisy))
            rt._real_input = True                               # 被点的窗口 = 左上角一块
            corner = np.zeros((90, 160), bool)
            corner[:40, :60] = True
            with mock.patch.object(realtime.user_guard, "window_at", return_value=1), \
                    mock.patch.object(realtime.user_guard, "is_visible", return_value=True), \
                    mock.patch.object(realtime.user_guard, "visible_mask", return_value=corner):
                res = rt.run("提交")
            self.assertEqual((len(inp.clicks), res["final_text"]), (1, "ok"))

    def test_stubborn_model_is_ended(self):
        inp = FakeInput()
        res = make(FakeLLM(["click 5,5"] * 9), inp, video=self._video(lambda t, n: None),
                   cfg={"realtime_max_cycles": 9})[0].run("提交")
        self.assertEqual(len(inp.clicks), 1)
        self.assertIn("已经点过了", res["final_text"])

    def test_click_again_allowed_when_window_reacts(self):
        def paging(t, n):
            t[30:80, 20:140] = 20 * n                           # 点「下一页」后内容真的变了
        inp = FakeInput()
        make(FakeLLM(["click 5,5", "click 5,5", "done"]), inp, video=self._video(paging))[0].run("翻页")
        self.assertEqual(len(inp.clicks), 2)

    def test_zoom_next_turn_uses_crop(self):
        class V(FakeVideo):
            def crop_frame(self, rect):
                self.rect = rect
                fr = self._add()
                fr.shot.origin_x = 40
                return fr
        v = V()
        inp = FakeInput()
        llm = FakeLLM(["zoom 10,10,50,50", "click 10,10\n", "done ok"])
        make(llm, inp, video=v)[0].run("x")
        self.assertEqual(v.rect, (20.0, 20.0, 100.0, 100.0))
        self.assertIn("[zoomed view]", note_of(llm, 1))
        self.assertNotIn("[zoomed view]", note_of(llm, 2))
        self.assertEqual(inp.clicks[0][:2], (60.0, 20.0))


class TestDeepSeekQuirks(unittest.TestCase):
    def test_leaked_markup_is_never_typed(self):
        inp = FakeInput()
        make(FakeLLM(["text hello</｜DSML｜ parameter>\n</｜DSML｜invoke>\ndone 好</｜DSML｜ parameter>"]), inp)[0].run("x")
        self.assertEqual(inp.texts, ["hello"])
        self.assertEqual(parse_command("text a < b > c").params["text"], "a < b > c")

    def test_command_inside_tool_markup_is_rescued(self):
        inp = FakeInput()
        bad = ('<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name="click 46,50</｜｜DSML｜｜ parameter>\n'
               '</｜｜DSML｜｜ invoke>\n</｜｜DSML｜｜ calls>')
        res = make(FakeLLM([bad, "done ok"]), inp)[0].run("x")
        self.assertEqual((inp.clicks[0][:2], res["final_text"]), ((92.0, 100.0), "ok"))

    def test_unusable_markup_is_retried_never_shown(self):
        inp = FakeInput()
        bad = ('<｜DSML｜invoke name="click">\n<｜DSML｜parameter name="x">46</｜DSML｜parameter>\n</｜DSML｜invoke>')
        llm = FakeLLM([bad, "click 5,5\ndone 好了"])
        res = make(llm, inp)[0].run("点一下")
        self.assertEqual((len(inp.clicks), res["final_text"]), (1, "好了"))
        self.assertIn("tool-call markup", note_of(llm, 1))
        res = make(FakeLLM([bad] * 9), FakeInput(), cfg={"realtime_max_cycles": 9})[0].run("点一下")
        self.assertNotIn("DSML", res["final_text"])

    def test_chinese_command_words(self):
        p = parse_command
        self.assertEqual((p("点击 498,630").name, p("点击 498,630").params["x"]), ("click", 498))
        self.assertEqual(p("右键点击 (1，2)").params["button"], "right")
        self.assertEqual(p("双击：10,20").name, "doubleclick")
        self.assertEqual(p("拖拽 1,2 到 3,4").params["x2"], 3)
        self.assertEqual(p("滚动 -5").params["dy"], -5)
        for prose in ("点击保存按钮即可", "点击 3 次", "移动窗口", "滚动到底部", "双击图标 2 次"):
            self.assertIsNone(p(prose), prose)

    def test_trailing_sleep_becomes_settle_hint(self):
        class V(FakeVideo):
            def wait_settled(self, ts, baseline=None, timeout=0, nochange_timeout=0):
                self.args = (timeout, nochange_timeout)
                return self._add()
        v = V()
        t0 = time.time()
        make(FakeLLM(["click 1,1\nsleep 3000", "done ok"]), video=v)[0].run("x")
        self.assertLess(time.time() - t0, 1.5)
        self.assertEqual(v.args, (3.5, 3.0))


class TestDescribe(unittest.TestCase):
    def test_human_readable(self):
        d = lambda s: describe(parse_command(s))
        self.assertEqual(d("click 5,5"), "点击")
        self.assertEqual(d("text 你好"), "输入「你好」")
        self.assertEqual(d("hotkey ctrl+s"), "快捷键 Ctrl+S")
        self.assertEqual(d("scroll -3"), "向上滚动")


if __name__ == "__main__":
    unittest.main(verbosity=2)
