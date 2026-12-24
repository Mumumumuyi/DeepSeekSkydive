# -*- coding: utf-8 -*-
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import config as cfgmod  # noqa: E402


class TestConfig(unittest.TestCase):
    def test_missing_creates_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "config.json")
            cfg = cfgmod.load_config(p)
            self.assertTrue(os.path.exists(p))
            self.assertEqual(cfg["base_url"], "https://api.deepseek.com/anthropic")
            self.assertEqual(cfg["model"], "deepseek-flash")
            self.assertEqual(cfg["monitor"], 1)
            self.assertEqual(cfg["max_retries"], 2)
            self.assertTrue(cfg["save_sessions"])
            with open(p, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(set(saved.keys()), set(cfgmod.DEFAULTS.keys()))

    def test_partial_file_fills_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "config.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"max_steps": 5, "monitor": 2}, f)
            cfg = cfgmod.load_config(p)
            self.assertEqual(cfg["max_steps"], 5)
            self.assertEqual(cfg["monitor"], 2)
            self.assertEqual(cfg["model"], "deepseek-flash")

    def test_env_override(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "config.json")
            with mock.patch.dict(os.environ, {"DS_SKYDIVE_MODEL": "m-env", "DS_SKYDIVE_API_KEY": "k-env"}):
                cfg = cfgmod.load_config(p)
            self.assertEqual(cfg["model"], "m-env")
            self.assertEqual(cfg["api_key"], "k-env")

    def test_save_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "config.json")
            cfg = cfgmod.load_config(p)
            cfg["picture_width"] = 1600
            cfgmod.save_config(cfg, p)
            again = cfgmod.load_config(p)
            self.assertEqual(again["picture_width"], 1600)


if __name__ == "__main__":
    unittest.main(verbosity=2)
