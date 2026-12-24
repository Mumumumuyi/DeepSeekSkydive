# -*- coding: utf-8 -*-
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from capture import ScreenCapture, list_monitors  # noqa: E402


class TestCapture(unittest.TestCase):
    def test_list_monitors(self):
        mons = list_monitors()
        self.assertGreaterEqual(len(mons), 1)
        for m in mons:
            for k in ("index", "left", "top", "width", "height", "name", "is_primary"):
                self.assertIn(k, m)
            self.assertGreater(m["width"], 0)
            self.assertGreater(m["height"], 0)
        self.assertEqual(mons[0]["index"], 1)

    def test_grab_primary_has_origin_and_scaling(self):
        cap = ScreenCapture(1)
        try:
            shot = cap.grab(640, 60)
        finally:
            cap.close()
        self.assertGreater(shot.picture_w, 0)
        self.assertGreater(shot.jpeg_bytes, 0)
        self.assertTrue(shot.data)
        self.assertEqual(shot.desktop_rect(),
                         (shot.origin_x, shot.origin_y, shot.screen_w, shot.screen_h))
        x, y = shot.to_desktop(0, 0)
        self.assertEqual((x, y), (float(shot.origin_x), float(shot.origin_y)))

    def test_invalid_monitor_falls_back_to_primary(self):
        cap = ScreenCapture(99)
        try:
            shot = cap.grab(320, 50)
        finally:
            cap.close()
        self.assertGreater(shot.screen_w, 0)

    def test_monitor_zero_virtual_desktop(self):
        cap = ScreenCapture(0)
        try:
            shot = cap.grab(320, 50)
        finally:
            cap.close()
        self.assertGreater(shot.screen_w, 0)
        self.assertGreater(shot.screen_h, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
