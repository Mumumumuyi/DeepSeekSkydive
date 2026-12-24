# -*- coding: utf-8 -*-
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import voice  # noqa: E402


class TestVoiceLogic(unittest.TestCase):
    def test_has_cjk(self):
        self.assertTrue(voice.has_cjk("打开记事本"))
        self.assertTrue(voice.has_cjk("mix 中文"))
        self.assertFalse(voice.has_cjk("open notepad"))
        self.assertFalse(voice.has_cjk(""))

    def test_pick_voice(self):
        self.assertEqual(voice.pick_voice("帮我打开记事本"), "Microsoft Huihui Desktop")
        self.assertEqual(voice.pick_voice("hello world"), "")
        self.assertEqual(voice.pick_voice("你好", preferred="Custom Voice"), "Custom Voice")

    def test_speak_empty_is_noop(self):
        self.assertFalse(voice.speak(""))
        self.assertFalse(voice.speak("   "))


if __name__ == "__main__":
    unittest.main(verbosity=2)
