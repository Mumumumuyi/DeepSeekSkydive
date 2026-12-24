# -*- coding: utf-8 -*-
"""液态玻璃 HUD：渲染（离线）+ 窗口状态机 + App 接线。"""
import os
import sys
import threading
import time
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import glass_hud as H  # noqa: E402


def comp(**k):
    d = dict(x=30.0, y=30.0, w=344.0, h=54.0, alpha=1.0, ring=0.0, stop=0.0, mic_hover=0.0, stop_hover=0.0,
             text="", placeholder="Skydive", cursor=0, sel=None, caret=0.0)
    d.update(k)
    return d


class TestRenderer(unittest.TestCase):
    def frame(self, back=0.2, tone=0.0, **st):
        body = np.full((160, 420, 3), back, np.float32)
        return H.HudRenderer(1.0).render(dict(st, tone=tone, t=0.0, back_key=1), body)

    def test_glass_is_inside_shape_only(self):
        f = self.frame(comp=comp())
        self.assertGreater(f[57, 200, 3], 0.99)
        self.assertEqual(f[2, 2, 3], 0.0)            # 圆角外完全透明，桌面可点
        self.assertEqual(f.dtype, np.float32)

    def test_text_color_follows_backdrop(self):
        dark = self.frame(back=0.2, tone=0.0, comp=comp(text="IIII", cursor=4))[45:70, 50:75, :3]
        light = self.frame(back=0.9, tone=1.0, comp=comp(text="IIII", cursor=4))[45:70, 50:75, :3]
        self.assertGreater(dark.max(), 0.8)
        self.assertLess(light.min(), 0.35)

    def test_focus_ring_outside_body(self):
        off, on = self.frame(comp=comp()), self.frame(comp=comp(ring=1.0))
        self.assertGreater(on[28, 200, 3], off[28, 200, 3] + 0.4)
        self.assertGreater(on[28, 200, 2], on[28, 200, 0] + 0.3)

    def test_long_text_scrolls_to_caret(self):
        c = comp(text="长文本" * 30, cursor=90)
        self.frame(comp=c)
        self.assertGreater(c["_scroll"], 500)
        c = comp(text="长文本" * 30, cursor=0)
        self.frame(comp=c)
        self.assertEqual(c["_scroll"], 0)

    def test_tint_lifts_dark_and_keeps_light_bright(self):
        dark = H.tint(np.zeros((4, 4, 3), np.float32), 16, 16, 0.0)
        light = H.tint(np.ones((4, 4, 3), np.float32), 16, 16, 1.0)
        self.assertGreater(dark.min(), 0.1)
        self.assertGreater(light.min(), 0.9)


class TestSpring(unittest.TestCase):
    def test_converges_and_overshoots(self):
        s = H.Spring(0, .34, .6)
        s.target = 1.0
        xs = [s.step(0.016) for _ in range(120)]
        self.assertGreater(max(xs), 1.01)
        self.assertFalse(s.moving)
        self.assertEqual(s.x, 1.0)


class TestApp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import config as cfgmod
        orig = cfgmod.load_config
        cfgmod.load_config = lambda *a, **k: dict(orig(*a, **k), tray_icon=False, voice_loop=False, auto_orb=False)
        try:
            import ui
            cls.app = ui.App()
        finally:
            cfgmod.load_config = orig

    @classmethod
    def tearDownClass(cls):
        cls.app._on_close()

    def pump(self, sec):
        t0 = time.time()
        while time.time() - t0 < sec:
            self.app.root.update()
            time.sleep(0.004)

    def center(self, name):
        x, y, w, h = self.app.hud._rects[name]
        return x + w / 2, y + h / 2

    def test_confirm_buttons(self):
        app = self.app
        for name, want in (("allow", True), ("deny", False)):
            app._show_composer(focus=False)
            box, ev = {}, threading.Event()
            app.q.put(("confirm", "发送邮件？", box, ev))
            self.pump(0.7)
            app.hud._clicked(*self.center(name), 0)
            self.pump(0.15)
            self.assertTrue(ev.is_set())
            self.assertEqual(box["result"], want)
            self.assertIsNone(app.hud.reply)

    def test_stop_event_denies_confirm(self):
        app = self.app
        box, ev = {}, threading.Event()
        app._show_confirm("删除？", box, ev)
        app.stop_event.set()
        self.pump(0.2)
        app.stop_event = threading.Event()
        self.assertTrue(ev.is_set())
        self.assertFalse(box["result"])

    def test_done_answer_is_shown(self):
        """`done 答案` 只存在于命令行里，必须由气泡显示出来。"""
        app = self.app
        app._show_composer(focus=False)
        app._append("model", "click 5,5\ndone 已打开记事本")
        app._on_done({"final_text": "已打开记事本", "steps": 1})
        self.assertEqual(app.hud.reply, "已打开记事本")
        self.assertTrue(app._expanded)
        self.assertEqual([b.get("kind") for b in app._view.blocks if b["type"] == "ai"][-1], "final")
        app._clear_reply()

    def test_working_shows_status_pill_and_stop(self):
        app = self.app
        app._show_composer(focus=False)
        app._set_working(True)
        app.status_var.set("点击")
        self.pump(0.8)
        self.assertIn("stop", app.hud._rects)
        self.assertGreater(app.hud.s["pill_a"].x, 0.9)
        self.assertGreater(app.hud.s["morph"].x, 0.9)
        app._set_working(False)
        app.status_var.set("")
        self.pump(0.8)
        self.assertNotIn("stop", app.hud._rects)
        self.assertLess(app.hud.s["pill_a"].x, 0.05)


if __name__ == "__main__":
    unittest.main(verbosity=2)
