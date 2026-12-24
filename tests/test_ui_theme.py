# -*- coding: utf-8 -*-
"""v0.12 UI 打磨测试：深/浅主题切换、_flatten 动态底色、placeholder 聚焦保留 + 按键清空。"""
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


class TestTheme(unittest.TestCase):
    def tearDown(self):
        import ui
        ui._apply_theme("light")

    def test_dark_theme_overrides_and_restore(self):
        import ui
        keys = ("COL_BG", "COL_CARD", "COL_TEXT", "COL_LINE", "COL_ACCENT", "COL_FINAL_BG", "COL_SEL_BG")
        orig = {k: getattr(ui, k) for k in keys}
        self.assertTrue(ui._apply_theme("dark"))
        self.assertNotEqual(ui.COL_BG, orig["COL_BG"])
        self.assertNotEqual(ui.COL_TEXT, orig["COL_TEXT"])
        self.assertEqual(ui.COL_BLUE, ui.COL_ACCENT)
        self.assertFalse(ui._apply_theme("unknown-theme"))
        # unknown-theme 会回到 light
        ui._apply_theme("light")
        for k, v in orig.items():
            self.assertEqual(getattr(ui, k), v, k)

    def test_flatten_uses_current_col_bg(self):
        import ui
        from PIL import Image
        im = Image.new("RGBA", (4, 4), (255, 0, 0, 0))
        ui._apply_theme("dark")
        out = ui._flatten(im)
        self.assertEqual(out.mode, "RGB")
        self.assertEqual(out.getpixel((0, 0)), ui._hex(ui.COL_BG))
        ui._apply_theme("light")
        out2 = ui._flatten(im)
        self.assertEqual(out2.getpixel((0, 0)), ui._hex(ui.COL_BG))
        self.assertNotEqual(out.getpixel((0, 0)), out2.getpixel((0, 0)))


class TestPlaceholder(unittest.TestCase):
    def test_placeholder_never_enters_entry(self):
        import config as cfgmod
        orig_load = cfgmod.load_config

        def fake_load(path=None):
            cfg = dict(orig_load() if path is None else orig_load(path))
            cfg["tray_icon"] = False
            cfg["voice_loop"] = False
            cfg["realtime_observe"] = False
            return cfg

        cfgmod.load_config = fake_load
        try:
            import ui
            app = ui.App()
        finally:
            cfgmod.load_config = orig_load
        root = app.root
        try:
            root.update()
            # 占位文字由 HUD 画，输入框本身永远是真实内容（输入法 / 选区 / 复制都不会碰到占位字）
            self.assertEqual(app.entry.get(), "")
            self.assertEqual(app._entry_text(), "")
            self.assertTrue(app.hud.placeholder)
            app._show_composer(focus=False)
            root.update()
            app.entry.insert(0, "a")
            for _ in range(10):
                root.update()
                time.sleep(0.02)
            self.assertEqual(app.hud.text, "a")
            self.assertEqual(app._entry_text(), "a")
        finally:
            closed = {"ok": False}

            def _close():
                try:
                    app._on_close()
                    closed["ok"] = True
                except Exception:
                    pass

            try:
                root.after(150, _close)
                root.mainloop()
            except Exception:
                pass
        self.assertTrue(closed["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
