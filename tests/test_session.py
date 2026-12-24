# -*- coding: utf-8 -*-
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import paths  # noqa: E402
from session import (SessionRecorder, format_record, list_sessions, load_session,  # noqa: E402
                     new_session_path, resolve_runs_dir)


class TestSession(unittest.TestCase):
    def test_record_and_load(self):
        with tempfile.TemporaryDirectory() as d:
            rec = SessionRecorder(d, "点击按钮", {"model": "deepseek-v4.1-flash"})
            self.assertTrue(rec.path.endswith(".jsonl"))
            self.assertTrue(os.path.exists(rec.path))
            rec.write("user", "点击按钮")
            rec.log("ok", "click left 10,20")
            rec.finish({"ok": True, "steps": 1})
            rec.close()
            rows = load_session(rec.path)
            self.assertEqual([r["kind"] for r in rows], ["meta", "user", "ok", "finish"])
            self.assertEqual(rows[0]["instruction"], "点击按钮")
            self.assertEqual(rows[0]["model"], "deepseek-v4.1-flash")
            self.assertEqual(rows[2]["text"], "click left 10,20")
            self.assertEqual(rows[3]["result"]["steps"], 1)
            self.assertTrue(all("t" in r for r in rows))
            self.assertEqual(list_sessions(d), [rec.path])
            self.assertIn("YOU", format_record(rows[1]))
            self.assertIn("DONE", format_record(rows[3]))

    def test_unique_paths_and_order(self):
        with tempfile.TemporaryDirectory() as d:
            p1 = new_session_path(d)
            open(p1, "w").close()
            p2 = new_session_path(d)
            self.assertNotEqual(p1, p2)
            time.sleep(0.05)
            self.assertEqual(list_sessions(d)[0], p1)  # 新的在前：p1 后来写，mtime 更新

    def test_load_skips_bad_lines(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.jsonl")
            with open(p, "w", encoding="utf-8") as f:
                f.write('{"kind": "user", "text": "hi"}\n')
                f.write("not json\n")
                f.write('{"kind": "ok", "text": "done"}\n')
            rows = load_session(p)
            self.assertEqual([r["kind"] for r in rows], ["user", "ok"])

    def test_resolve_runs_dir(self):
        self.assertEqual(resolve_runs_dir({"runs_dir": "C:\\absolute\\runs"}), "C:\\absolute\\runs")
        rel = resolve_runs_dir({})
        self.assertTrue(os.path.isabs(rel))
        self.assertEqual(rel, os.path.join(paths.APP_DIR, "runs"))

    def test_recorder_tolerates_bad_dir(self):
        # 不可写路径：不崩溃，path 为 None
        rec = SessionRecorder("Z:\\no\\such\\drive\\runs", "x", {})
        self.assertIsNone(rec.path)
        rec.write("ok", "x")
        rec.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
