# -*- coding: utf-8 -*-
"""v0.13 UI 重设计测试：glassui 渲染原语 / ConversationView 对话流 / 设置窗与下拉。"""
import os
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

KEY = (1, 2, 3)


class TestGlassUI(unittest.TestCase):
    def test_wrap_cjk_and_long_word(self):
        import glassui as g
        lines = g.wrap_text("打开记事本输入 hello world 然后确认", 220, "ui", 18)
        self.assertGreaterEqual(len(lines), 2)
        for ln in lines:
            self.assertLessEqual(g.measure_text(ln, "ui", 18), 220 + 18)
        self.assertEqual(g.wrap_text("a\n\nb", 200, "ui", 16), ["a", "", "b"])
        # 超长单词逐字拆
        wl = g.wrap_text("x" * 60, 80, "ui", 18)
        self.assertGreater(len(wl), 1)
        self.assertEqual("".join(wl), "x" * 60)
        # 标点避头：行首不出现 ，
        lines2 = g.wrap_text("一二三四五六七八九十，十一", 130, "ui", 18)
        for ln in lines2[1:]:
            self.assertFalse(ln.startswith("，"))

    def test_fit_text_ellipsis(self):
        import glassui as g
        t = g.fit_text("这是一段很长很长的状态文字", 80, "ui", 18)
        self.assertTrue(t.endswith("…"))
        self.assertLessEqual(g.measure_text(t, "ui", 18), 80 + 20)
        self.assertEqual(g.fit_text("短", 200, "ui", 18), "短")

    def test_key_flatten_hard_edge(self):
        import glassui as g
        import numpy as np
        im = g.rounded_fill(60, 60, 14, "#FFFFFF")
        a = np.array(im)
        self.assertEqual(tuple(a[0, 0]), KEY)
        self.assertEqual(tuple(a[-1, -1]), KEY)
        self.assertEqual(tuple(a[30, 30]), (255, 255, 255))
        # 所有非键色像素必须仍是纯白（无抗锯齿混入键色的暗边）
        key = (a[..., 0] == KEY[0]) & (a[..., 1] == KEY[1]) & (a[..., 2] == KEY[2])
        self.assertTrue(bool((a[~key] == 255).all()))

    def test_capsule_states(self):
        import glassui as g
        pal = g.get_palette("light")
        n = g.capsule_image(240, 54, 27, pal, "normal")
        f = g.capsule_image(240, 54, 27, pal, "focus")
        l = g.capsule_image(240, 54, 27, pal, "listening", pulse=0.5)
        self.assertEqual(tuple(n.getpixel((0, 0))), KEY)
        self.assertEqual(n.size, (240, 54))
        self.assertNotEqual(n.tobytes(), f.tobytes())
        self.assertNotEqual(n.tobytes(), l.tobytes())
        d = g.capsule_image(240, 54, 27, g.get_palette("dark"), "normal")
        self.assertNotEqual(n.tobytes(), d.tobytes())

    def test_switch_and_pill_and_field(self):
        import glassui as g
        pal = g.get_palette("light")
        off = g.switch_image(60, 32, pal, False, 0.0, bg="#FFFFFF")
        on = g.switch_image(60, 32, pal, True, 1.0, bg="#FFFFFF")
        mid = g.switch_image(60, 32, pal, True, 0.5, bg="#FFFFFF")
        self.assertNotEqual(off.tobytes(), on.tobytes())
        self.assertNotEqual(mid.tobytes(), on.tobytes())
        btn = g.pill_button_image(100, 34, pal, style="accent", bg="#FFFFFF")
        self.assertEqual(btn.size, (100, 34))
        fld = g.field_image(160, 32, 8, pal, focus=True, bg="#FFFFFF")
        self.assertEqual(fld.size, (160, 32))

    def test_palettes_differ(self):
        import glassui as g
        self.assertEqual(g.get_palette("light")["panel"], "#FFFFFF")
        self.assertNotEqual(g.get_palette("dark")["panel"], "#FFFFFF")
        self.assertEqual(g.get_palette("unknown-x"), g.get_palette("light"))


class TestConversationView(unittest.TestCase):
    def _view(self, theme="light", H=300):
        import glassui as g
        from conv_view import ConversationView
        return ConversationView(g.get_palette(theme), 1.75, 700, H)

    def test_activity_grouping_and_results(self):
        v = self._view()
        v.append("cmd", "click 1,2")
        v.append("ok", "clicked")
        v.append("cmd", "type hi")
        v.append("err", "failed")
        self.assertEqual(len(v.blocks), 1)
        b = v.blocks[0]
        self.assertEqual(b["type"], "activity")
        self.assertEqual(len(b["items"]), 2)
        self.assertEqual(b["items"][0]["res"], ("ok", "clicked"))
        self.assertEqual(b["items"][1]["res"], ("err", "failed"))
        # 无 cmd 的 err 单独成 err notice
        v.append("err", "崩溃: boom")
        self.assertEqual(v.blocks[-1]["type"], "notice")
        self.assertEqual(v.blocks[-1]["kind"], "err")

    def test_model_prose_filter_and_final(self):
        v = self._view()
        # 纯命令回复不应生成 AI 气泡
        self.assertIsNone(v.append("model", "click 10,10\ndone 好了"))
        self.assertEqual(len(v.blocks), 0)
        b = v.append("model", "好的，我来操作。\nclick 10,10\ntext abc")
        self.assertIsNotNone(b)
        self.assertEqual(b["type"], "ai")
        self.assertEqual(b["kind"], "model")
        self.assertEqual(b["text"], "好的，我来操作。")
        f = v.append("final", "已完成。")
        self.assertEqual(f["kind"], "final")
        e = v.append("sys", "结束 · 3 步")
        self.assertEqual(e["type"], "end")
        n = v.append("sys", "已加载技能: 记事本")
        self.assertEqual(n["type"], "notice")
        u = v.append("usage", "[m] in=1 out=2")
        self.assertEqual(u["type"], "usage")

    def test_layout_scroll_and_follow(self):
        v = self._view(H=200)
        for i in range(8):
            v.append("user", "第 %d 条消息，内容较长用于撑开滚动高度 %s" % (i, "x" * 20))
        lay = v.layout()
        self.assertEqual(len(lay), 8)
        self.assertGreater(v.max_scroll, 0)
        self.assertGreaterEqual(v.scroll_target, 0)
        v.scroll_by(-120)
        self.assertFalse(v.auto_follow)
        t1 = v.scroll_target
        v.scroll_by(5)
        self.assertLess(v.scroll_target, t1 + 6)
        v.scroll_to_bottom()
        self.assertTrue(v.auto_follow)
        self.assertEqual(v.scroll_target, v.max_scroll)
        # step 推进滚动逼近目标
        now = time.time()
        for _ in range(40):
            v.step(now, 0.016)
        self.assertAlmostEqual(v.scroll, v.max_scroll, delta=1.0)
        self.assertIsNotNone(v.thumb())

    def test_anim_state(self):
        v = self._view()
        b = v.append("user", "hi")
        now = time.time()
        off, a, anim = v.anim_state(b, now + 0.01)
        self.assertTrue(anim)
        self.assertLess(a, 1.0)
        off2, a2, anim2 = v.anim_state(b, now + 2.0)
        self.assertFalse(anim2)
        self.assertEqual(a2, 1.0)
        self.assertEqual(off2, 0.0)

    def test_empty_hero_chips(self):
        v = self._view()
        img, rects = v.render_empty()
        self.assertEqual(img.size, (700, 300))
        self.assertEqual(len(rects), 3)
        x0, y0, x1, y1, t = rects[1]
        self.assertEqual(v.chip_at((x0 + x1) // 2, (y0 + y1) // 2), t)
        self.assertIsNone(v.chip_at(-5, -5))
        # 有内容后不再空
        v.append("user", "hi")
        self.assertTrue(v.blocks)

    def test_block_image_flatten_and_dark(self):
        v = self._view("dark")
        v.append("final", "暗色主题回答测试")
        im = v.block_image(v.blocks[0], 1.0)
        self.assertEqual(im.mode, "RGB")
        self.assertEqual(im.size[0], 700)
        self.assertGreater(im.size[1], 10)


class TestSettingsSchema(unittest.TestCase):
    def test_schema_keys_exist_in_config_defaults(self):
        import config as cfgmod
        import settings_ui
        tabs = settings_ui.build_tabs()
        self.assertGreaterEqual(len(tabs), 6)
        ctrl = ("select", "text", "number", "toggle")
        seen = set()
        for tab in tabs:
            for row in tab["rows"]:
                self.assertNotIn(row["key"], seen)
                seen.add(row["key"])
                if row["type"] in ctrl:
                    self.assertIn(row["key"], cfgmod.DEFAULTS, row["key"])
                    if row["type"] == "select":
                        self.assertTrue(row.get("options"), row["key"])
                        for lab, val in row["options"]:
                            if row["key"] == "theme":
                                self.assertIn(val, ("light", "dark"))
                            if row["key"] in ("thinking", "asr_engine", "ccvoice_language", "ccvoice_model"):
                                self.assertIsInstance(val, str)
                elif row["type"] == "info":
                    pass
                else:
                    self.fail("unknown row type: %s" % row["type"])


class TestSettingsWindow(unittest.TestCase):
    def test_open_tabs_toggle_dropdown_save(self):
        import config as cfgmod
        import settings_ui
        import ui
        orig_load = cfgmod.load_config

        def fake_load(path=None):
            cfg = dict(orig_load() if path is None else orig_load(path))
            cfg["tray_icon"] = False
            cfg["voice_loop"] = False
            return cfg

        cfgmod.load_config = fake_load
        try:
            app = ui.App()
        finally:
            cfgmod.load_config = orig_load
        root = app.root
        try:
            root.update()
            win = app._open_settings()
            self.assertIsInstance(win, settings_ui.SettingsWindow)
            self.assertIs(app._settings_win, win)
            for i in range(len(win.tabs)):
                win._show_tab(i)
                root.update()
                self.assertEqual(win.tab_idx, i)
            win._show_tab(1)
            root.update()
            self.assertIn("max_steps", win._entries)
            # 选择项直接改值 + 刷新
            rec = win._selects["thinking"]
            win.vals["thinking"] = "auto"
            rec["refresh"]()
            root.update()
            # 回到「通用」页做开关动画
            win._show_tab(0)
            root.update()
            rec2 = win._toggles["reduce_motion"]
            before = bool(win.vals["reduce_motion"])
            win._toggle_anim(rec2)
            for _ in range(10):
                root.update()
                time.sleep(0.02)
            self.assertEqual(win.vals["reduce_motion"], (not before))
            # 下拉打开 + 点击第二行选中
            picked = {}
            dd = settings_ui.GlassDropdown(app, win.win, 80, 80, 280,
                                           [("甲", "A"), ("乙", "B")], "A",
                                           lambda v: picked.__setitem__("v", v))
            app._open_dropdown = dd
            root.update()

            class Ev:
                y = dd.pad + dd.row_h + 4
            dd._on_click(Ev())
            self.assertEqual(picked.get("v"), "B")
            self.assertTrue(dd.closed)
            self.assertIsNone(app._open_dropdown)
            # 保存（拦截落盘）
            with mock.patch.object(cfgmod, "save_config") as msave:
                win._save()
            msave.assert_called_once()
            self.assertTrue(win._closed)
            self.assertIsNone(app._settings_win)
            self.assertEqual(app.cfg["thinking"], "auto")
            self.assertEqual(app.cfg["reduce_motion"], (not before))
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


class TestSubmitPipeline(unittest.TestCase):
    def test_submit_fake_agent_updates_conversation(self):
        import config as cfgmod
        import ui
        orig_load = cfgmod.load_config

        def fake_load(path=None):
            cfg = dict(orig_load() if path is None else orig_load(path))
            cfg["tray_icon"] = False
            cfg["voice_loop"] = False
            cfg["save_sessions"] = False
            cfg["realtime_observe"] = True
            return cfg

        class FakeRun:
            def __init__(self, cfg, log, status, overlay_show, stop_event, confirm_cb=None, viewport_cb=None):
                self.log = log
                self.status = status
                self.stop = stop_event

            def run(self, instruction):
                self.log("sys", "已加载技能: 记事本")
                self.status("实时流 #1 · 请求 DeepSeek…")
                self.log("cmd", "click 10,10")
                self.log("ok", "clicked")
                self.log("usage", "[m] in=1 out=2")
                self.log("model", "好的\nclick 10,10")
                self.log("cmd", "text hi")
                self.log("ok", "typed 2 chars")
                return {"ok": True, "final_text": "任务完成。", "steps": 2}

        cfgmod.load_config = fake_load
        orig_runner = ui.RealtimeRun
        ui.RealtimeRun = FakeRun
        try:
            app = ui.App()
        finally:
            cfgmod.load_config = orig_load
        root = app.root
        try:
            root.update()
            app._show_composer(focus=False)
            root.update()
            app._submit_text("打开记事本")
            t0 = time.time()
            while time.time() - t0 < 3.0:
                root.update()
                time.sleep(0.02)
                if app.worker is not None and not app.worker.is_alive() and not app._working:
                    break
            for _ in range(8):
                root.update()
                time.sleep(0.02)
            types = [b["type"] for b in app._view.blocks]
            kinds = [b.get("kind") for b in app._view.blocks]
            self.assertIn("user", types)
            self.assertIn("activity", types)
            self.assertIn("final", kinds)
            self.assertIn("end", types)
            self.assertFalse(app._working)
            self.assertTrue(app._expanded)
            self.assertEqual(app._entry_text().strip(), "")
        finally:
            ui.RealtimeRun = orig_runner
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
