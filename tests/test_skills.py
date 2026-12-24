# -*- coding: utf-8 -*-
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import skills  # noqa: E402


class TestSkills(unittest.TestCase):
    def test_parse_with_match_and_title(self):
        s = skills.parse_skill_text("notepad", "match: 记事本, notepad\n# 标题\n- 要点A\n- 要点B\n")
        self.assertEqual(s["name"], "notepad")
        self.assertEqual(s["keys"], ["记事本", "notepad"])
        self.assertEqual(s["body"], "- 要点A\n- 要点B")

    def test_parse_without_match_uses_name(self):
        s = skills.parse_skill_text("mytool", "# 标题\n说明文字\n")
        self.assertEqual(s["keys"], ["mytool"])
        self.assertEqual(s["body"], "说明文字")

    def test_load_and_match_rank(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "notepad.md"), "w", encoding="utf-8") as f:
                f.write("match: 记事本, notepad\n- NP\n")
            with open(os.path.join(d, "edge.md"), "w", encoding="utf-8") as f:
                f.write("match: Edge, 浏览器\n- EDGE\n")
            sk = skills.load_skills(d)
            self.assertEqual([s["name"] for s in sk], ["edge", "notepad"])
            m = skills.match_skills(sk, "请用 Notepad 打开文件")
            self.assertEqual([s["name"] for s in m], ["notepad"])
            self.assertEqual(skills.match_skills(sk, "什么也不匹配"), [])
            self.assertEqual(skills.match_skills(sk, ""), [])

    def test_build_system_prompt(self):
        base = "BASE PROMPT"
        self.assertEqual(skills.build_system_prompt(base, []), base)
        sk = [{"name": "x", "keys": ["x"], "body": "- tip"}]
        out = skills.build_system_prompt(base, sk)
        self.assertIn("BASE PROMPT", out)
        self.assertIn("APP SKILLS", out)
        self.assertIn("[x]", out)
        self.assertIn("- tip", out)

    def test_resolve_skills_dir(self):
        with tempfile.TemporaryDirectory() as d:
            app = os.path.join(d, "app")
            os.makedirs(os.path.join(app, "skills"))
            self.assertEqual(skills.resolve_skills_dir({"skills_dir": "skills"}, app_dir=app, resource_dir=app),
                             os.path.join(app, "skills"))
            absdir = os.path.join(d, "abs")
            self.assertEqual(skills.resolve_skills_dir({"skills_dir": absdir}, app_dir=app, resource_dir=app), absdir)
            app2 = os.path.join(d, "app2")
            os.makedirs(app2)
            res = os.path.join(d, "res")
            os.makedirs(os.path.join(res, "skills"))
            self.assertEqual(skills.resolve_skills_dir({"skills_dir": "skills"}, app_dir=app2, resource_dir=res),
                             os.path.join(res, "skills"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
