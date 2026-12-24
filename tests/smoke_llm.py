# -*- coding: utf-8 -*-
"""冒烟：截一张主屏 → 发给 DeepSeek（deepseek-v4.1-flash）→ 打印文本。

用法：python tests/smoke_llm.py ["instruction"]
不执行任何鼠标键盘动作（纯问答）。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import ctypes  # noqa: E402

try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

from capture import ScreenCapture  # noqa: E402
from llm import LLMClient, resolve_key  # noqa: E402
from prompts import SYSTEM_PROMPT, build_turn_text  # noqa: E402
import config as cfgmod  # noqa: E402


def main():
    cfg = cfgmod.load_config()
    instruction = sys.argv[1] if len(sys.argv) > 1 else "请一句话描述当前屏幕最前面的窗口/主要内容。不要执行任何操作。"
    cap = ScreenCapture()
    shot = cap.grab(cfg["picture_width"], cfg["jpeg_quality"])
    print("shot: picture %dx%d, screen %dx%d, jpeg %d bytes"
          % (shot.picture_w, shot.picture_h, shot.screen_w, shot.screen_h, shot.jpeg_bytes))
    llm = LLMClient(cfg["base_url"], resolve_key(cfg["api_key"]), cfg["model"],
                    cfg.get("request_timeout", 180), cfg.get("max_tokens", 2048))
    note = build_turn_text(1, cfg.get("max_steps", 12), shot, instruction, None, True)
    messages = [{
        "role": "user",
        "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": shot.data}},
            {"type": "text", "text": note},
        ],
    }]
    data = llm.complete(SYSTEM_PROMPT, messages)
    print("usage:", LLMClient.usage_of(data))
    print("---- model text ----")
    print(LLMClient.text_of(data))
    cap.close()


if __name__ == "__main__":
    main()
