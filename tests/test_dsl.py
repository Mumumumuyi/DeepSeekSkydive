# -*- coding: utf-8 -*-
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from capture import ScreenShot  # noqa: E402
from dsl import Executor, parse_command, parse_response  # noqa: E402


class TestParser(unittest.TestCase):
    def test_move_absolute(self):
        c = parse_command("move 640,360")
        self.assertEqual(c.name, "move")
        self.assertEqual(c.params["x"], 640)
        self.assertEqual(c.params["y"], 360)
        self.assertFalse(c.params["relative"])

    def test_move_compact_and_relative(self):
        c = parse_command("moveX,Y".replace("X", "100").replace("Y", "200"))
        self.assertEqual((c.params["x"], c.params["y"]), (100, 200))
        self.assertFalse(c.params["relative"])
        c2 = parse_command("move+10,-5")
        self.assertTrue(c2.params["relative"])
        self.assertEqual((c2.params["x"], c2.params["y"]), (10, -5))

    def test_click_variants(self):
        c = parse_command("click 100,200")
        self.assertEqual((c.params["button"], c.params["x"], c.params["y"]), ("left", 100, 200))
        c = parse_command("click right 100,200")
        self.assertEqual(c.params["button"], "right")
        c = parse_command("click middle 300, 400")
        self.assertEqual(c.params["button"], "middle")
        self.assertEqual((c.params["x"], c.params["y"]), (300, 400))

    def test_doubleclick_and_drag(self):
        c = parse_command("doubleclick 10,20")
        self.assertEqual(c.name, "doubleclick")
        d = parse_command("drag 10,20 300,400")
        self.assertEqual(d.name, "drag")
        self.assertEqual((d.params["x1"], d.params["y1"], d.params["x2"], d.params["y2"]), (10, 20, 300, 400))

    def test_scroll(self):
        s = parse_command("scroll 3")
        self.assertEqual(s.params["dy"], 3)
        s2 = parse_command("scroll -2")
        self.assertEqual(s2.params["dy"], -2)

    def test_keys_text_hotkey(self):
        self.assertEqual(parse_command("press enter").params["key"], "enter")
        self.assertEqual(parse_command("hotkey ctrl+shift+t").params["combo"], "ctrl+shift+t")
        t = parse_command("text 你好, DeepSeek: 100% ok!")
        self.assertEqual(t.params["text"], "你好, DeepSeek: 100% ok!")

    def test_sleep_release_done(self):
        self.assertEqual(parse_command("sleep 500").params["ms"], 500)
        self.assertEqual(parse_command("release").name, "release")
        self.assertEqual(parse_command("done").name, "done")

    def test_done_with_answer_text(self):
        c = parse_command("done 已点击 CLICK ME 按钮一次。")
        self.assertEqual(c.name, "done")
        self.assertEqual(c.params["text"], "已点击 CLICK ME 按钮一次。")
        self.assertEqual(parse_command("done").params["text"], "")

    def test_annotations(self):
        l = parse_command("label 100,200 : 这是按钮")
        self.assertEqual(l.name, "label")
        self.assertEqual(l.params["text"], "这是按钮")
        self.assertEqual((l.params["x"], l.params["y"]), (100, 200))
        b = parse_command("box 1,2 30,40")
        self.assertEqual(b.name, "box")
        c = parse_command("circle 100,100,50")
        self.assertEqual(c.params["r"], 50)
        ln = parse_command("line 0,0 50,50")
        self.assertEqual(ln.name, "line")

    def test_non_command_lines(self):
        self.assertIsNone(parse_command("好的，我现在点击那个按钮。"))
        self.assertIsNone(parse_command("```"))
        self.assertIsNone(parse_command("The window is open now."))

    def test_parse_response_mix(self):
        text = "I will click the button.\nclick 500,400\n```\nsleep 300\n```\ndone"
        cmds, texts = parse_response(text)
        self.assertEqual([c.name for c in cmds], ["click", "sleep", "done"])
        self.assertEqual(len(texts), 1)

    def test_fenced_command(self):
        c = parse_command("`click 12,34`")
        self.assertEqual(c.name, "click")

    def test_bullet_command(self):
        c = parse_command("- move 5,6")
        self.assertEqual(c.name, "move")

    def test_confirm(self):
        c = parse_command("confirm 将删除 3 个文件，确定吗？")
        self.assertEqual(c.name, "confirm")
        self.assertEqual(c.params["text"], "将删除 3 个文件，确定吗？")
        c2 = parse_command("confirm")
        self.assertEqual(c2.name, "confirm")
        self.assertTrue(c2.params["text"])
        c3 = parse_command("confirm: 发送这封邮件")
        self.assertEqual(c3.params["text"], "发送这封邮件")


class TestScreenShotMapping(unittest.TestCase):
    def test_to_desktop(self):
        shot = ScreenShot(data="", picture_w=1280, picture_h=800, screen_w=2560, screen_h=1600)
        self.assertEqual(shot.to_desktop(640, 400), (1280.0, 800.0))
        self.assertEqual(shot.scale_x, 2.0)

    def test_to_desktop_with_origin(self):
        shot = ScreenShot(data="", picture_w=640, picture_h=400, screen_w=1280, screen_h=800,
                          origin_x=2560, origin_y=-200)
        self.assertEqual(shot.to_desktop(100, 50), (2760.0, -100.0))
        self.assertEqual(shot.desktop_rect(), (2560, -200, 1280, 800))


class TestConfirmExecution(unittest.TestCase):
    def _cmd(self):
        return parse_command("confirm 删除文件")

    def test_allow(self):
        ex = Executor(None, confirm_cb=lambda t: True)
        out = ex.execute(self._cmd(), None)
        self.assertTrue(out.ok)
        self.assertIn("允许", out.message)

    def test_deny(self):
        ex = Executor(None, confirm_cb=lambda t: False)
        out = ex.execute(self._cmd(), None)
        self.assertFalse(out.ok)
        self.assertIn("拒绝", out.message)

    def test_no_ui_is_denied(self):
        ex = Executor(None, confirm_cb=None)
        out = ex.execute(self._cmd(), None)
        self.assertFalse(out.ok)

    def test_callback_receives_text(self):
        seen = []
        ex = Executor(None, confirm_cb=lambda t: (seen.append(t) or True))
        ex.execute(self._cmd(), None)
        self.assertEqual(seen, ["删除文件"])


class TestExecutorErrors(unittest.TestCase):
    def test_input_exception_becomes_error_outcome(self):
        class BadInput:
            def press(self, key):
                raise RuntimeError("unknown key: foo")

        ex = Executor(BadInput())
        out = ex.execute(parse_command("press foo"), None)
        self.assertFalse(out.ok)
        self.assertIn("执行异常", out.message)
        self.assertIn("unknown key", out.message)


if __name__ == "__main__":
    unittest.main(verbosity=2)
