# -*- coding: utf-8 -*-
"""onedir 启动器布局测试：paths 映射 + launcher.cs/build_exe.cmd 存在且含关键约定。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import paths  # noqa: E402


class TestLauncherLayout(unittest.TestCase):
    def test_frozen_app_dir_maps_onedir_to_parent(self):
        p = os.path.join(r"C:\Users\X\dist", "DeepSeekSkydive-app", "DeepSeekSkydive-app.exe")
        self.assertEqual(paths._frozen_app_dir(p), r"C:\Users\X\dist")
        # 旧 onefile 布局：exe 所在目录
        q = os.path.join(r"C:\Users\X\dist", "DeepSeekSkydive.exe")
        self.assertEqual(paths._frozen_app_dir(q), r"C:\Users\X\dist")

    def test_launcher_and_build_script_exist(self):
        cs = os.path.join(ROOT, "tools", "launcher.cs")
        self.assertTrue(os.path.isfile(cs))
        src = open(cs, encoding="utf-8").read()
        self.assertIn("DeepSeekSkydive-app", src)
        self.assertIn("Process.Start", src)
        cmd = open(os.path.join(ROOT, "build_exe.cmd"), encoding="utf-8").read()
        self.assertIn("--onedir", cmd)
        self.assertIn("launcher.cs", cmd)
        self.assertIn("DeepSeekSkydive-app", cmd)


if __name__ == "__main__":
    unittest.main(verbosity=2)
