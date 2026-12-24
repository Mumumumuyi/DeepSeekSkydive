# -*- coding: utf-8 -*-
"""UI 契约测试：实例化真实 App，核对与后端/托盘/语音/agent 的接口都在。

UI 重设计（ui.py / overlay.py 换实现）后必须仍能通过本测试，保证接线没被改断。
用法：python -B -X utf8 -m unittest tests.test_ui_contract （或随 discover 一起跑）
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


class TestUiContract(unittest.TestCase):
    def test_app_contract(self):
        import config as cfgmod
        orig_load = cfgmod.load_config

        def fake_load(path=None):
            cfg = dict(orig_load() if path is None else orig_load(path))
            cfg["tray_icon"] = False     # 测试期间不放托盘图标
            cfg["voice_loop"] = False
            return cfg

        cfgmod.load_config = fake_load
        try:
            import ui
            app = ui.App()
        finally:
            cfgmod.load_config = orig_load

        root = app.root
        try:
            # ---- 属性契约 ----
            for attr in ("root", "cfg", "q", "worker", "stop_event", "overlay", "tray",
                         "entry", "status_var", "canvas"):
                self.assertTrue(hasattr(app, attr), "missing App attr: %s" % attr)
            # overlay 方法
            ov = app.overlay
            if ov is not None:
                for m in ("show", "clear", "set_rect"):
                    self.assertTrue(callable(getattr(ov, m, None)), "missing overlay method: %s" % m)
            # ---- 方法契约 ----
            for m in ("_on_submit", "_on_stop", "_on_voice_click", "_handle_voice_text",
                      "_show_confirm", "_open_settings", "_drain", "_tick", "_on_close",
                      "run", "_worker"):
                self.assertTrue(callable(getattr(app, m, None)), "missing App method: %s" % m)
            # ---- 模块级契约 ----
            self.assertTrue(callable(getattr(ui, "HotkeyThread", None)), "missing ui.HotkeyThread")
            self.assertTrue(callable(getattr(ui, "parse_hotkey", None)), "missing ui.parse_hotkey")
            mods, vk = ui.parse_hotkey("ctrl+alt+v")
            self.assertTrue(mods & 0x0002 and mods & 0x0001 and vk, "parse_hotkey('ctrl+alt+v') broken")
            # ---- 事件队列可写可读 ----
            app.q.put(("status", "contract-ping"))
            self.assertIsInstance(app.q.get_nowait(), tuple)
        finally:
            closed = {"ok": False}

            def _close():
                try:
                    app._on_close()
                    closed["ok"] = True
                except Exception:
                    pass

            try:
                root.after(200, _close)
                root.mainloop()
            except Exception:
                pass
        self.assertTrue(closed["ok"], "App._on_close did not complete")


if __name__ == "__main__":
    unittest.main(verbosity=2)
