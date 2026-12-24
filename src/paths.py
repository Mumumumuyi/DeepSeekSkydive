# -*- coding: utf-8 -*-
"""路径解析：源码运行 vs PyInstaller 打包（frozen）两种模式。

- APP_DIR       可写目录：config.json / runs/ 放这里（frozen 时 = exe 所在目录）
- RESOURCE_DIR  只读资源：assets/（frozen 时 = sys._MEIPASS 解包目录）
"""
import os
import sys


def _is_frozen():
    return bool(getattr(sys, "frozen", False))


def _frozen_app_dir(exe_path=None):
    r"""frozen 模式可写目录：旧 onefile = exe 所在目录；
    新布局（onedir）把 exe 放在 <dist>/DeepSeekSkydive-app/DeepSeekSkydive-app.exe，
    config.json / runs / skills 仍留在上级 <dist>（用户入口 dist\DeepSeekSkydive.exe 同目录）。"""
    exe = os.path.abspath(exe_path or sys.executable)
    d = os.path.dirname(exe)
    if os.path.basename(d).lower() == "deepseekskydive-app":
        return os.path.dirname(d)
    return d


def _app_dir():
    if _is_frozen():
        return _frozen_app_dir()
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _resource_dir():
    if _is_frozen():
        return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


APP_DIR = _app_dir()
RESOURCE_DIR = _resource_dir()
CONFIG_PATH = os.path.join(APP_DIR, "config.json")


def asset_path(name):
    return os.path.join(RESOURCE_DIR, "assets", name)
