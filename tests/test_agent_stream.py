# -*- coding: utf-8 -*-
"""离线回归：用 fake LLM / fake 截图 / fake 输入 跑 AgentRun（不需要网络，不动鼠标）。"""
import os
import sys
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from agent import AgentRun  # noqa: E402
from capture import ScreenShot  # noqa: E402
from llm import LLMError  # noqa: E402


class FakeCapture:
    def __init__(self):
        self.closed = False

    def grab(self, picture_width=1280, jpeg_quality=70):
        return ScreenShot(data="BASE64", picture_w=1280, picture_h=800, screen_w=2560, screen_h=1600)

    def close(self):
        self.closed = True


class FakeInput:
    def __init__(self):
        self.moves = []
        self.clicks = []
        self.texts = []
        self.drags = []
        self.scrolls = []
        self.presses = []
        self.hotkeys = []
        self.released = 0

    def cursor_pos(self):
        return (0, 0)

    def move_to(self, x, y):
        self.moves.append((x, y))

    def click(self, x, y, button="left", count=1):
        self.clicks.append((x, y, button, count))

    def drag(self, x1, y1, x2, y2):
        self.drags.append((x1, y1, x2, y2))

    def scroll(self, dy, dx=0):
        self.scrolls.append((dy, dx))

    def press(self, key):
        self.presses.append(key)

    def hotkey(self, combo):
        self.hotkeys.append(combo)

    def type_text(self, t):
        self.texts.append(t)

    def release_all(self):
        self.released += 1


class SeqLLM:
    """按顺序返回预设的流式回复。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def stream_complete(self, system, messages, on_text=None, stop_check=None, max_tokens=None):
        r = self.replies[min(self.calls, len(self.replies) - 1)]
        self.calls += 1
        if on_text is not None and r:
            on_text(r)
        return {"content": [{"type": "text", "text": r}] if r else [],
                "usage": {"input_tokens": 5, "output_tokens": 7},
                "_ttft_ms": 1.0, "_elapsed_ms": 2.0, "_aborted": False}

    def complete(self, system, messages, max_tokens=None):
        r = self.replies[min(self.calls, len(self.replies) - 1)]
        self.calls += 1
        return {"content": [{"type": "text", "text": r}], "usage": {"input_tokens": 5, "output_tokens": 7}}


def make_cfg(**kw):
    cfg = {"model": "m", "stream": True, "max_steps": 5, "picture_width": 1280, "jpeg_quality": 70,
           "action_settle_ms": 0, "keep_images": 2, "click_delay_ms": 0}
    cfg.update(kw)
    return cfg


class TestAgentStream(unittest.TestCase):
    def _run(self, cfg, llm, inp=None, instruction="do it"):
        logs, statuses = [], []
        inp = inp or FakeInput()
        cap = FakeCapture()
        ag = AgentRun(cfg, lambda k, t: logs.append((k, t)), lambda s: statuses.append(s),
                      lambda items: None, threading.Event(), llm=llm, capture=cap, input_=inp)
        res = ag.run(instruction)
        return res, logs, statuses, inp, cap

    def test_incremental_execution_during_stream(self):
        inp = FakeInput()
        seen = {}

        class LLM:
            def stream_complete(self, system, messages, on_text=None, stop_check=None, max_tokens=None):
                on_text("move 640,400\n")
                seen["moves_after_first_line"] = list(inp.moves)   # 命令应在流还没结束时就执行
                on_text("done 已移动")
                return {"content": [{"type": "text", "text": "move 640,400\ndone 已移动"}],
                        "usage": {"input_tokens": 5, "output_tokens": 3},
                        "_ttft_ms": 1.0, "_elapsed_ms": 3.0, "_aborted": False}

        res, logs, _statuses, inp, cap = self._run(make_cfg(), LLM(), inp)
        self.assertEqual(seen["moves_after_first_line"], [(1280.0, 800.0)])
        self.assertTrue(res["done"])
        self.assertEqual(res["final_text"], "已移动")
        self.assertEqual(res["steps"], 1)
        self.assertIn(("cmd", "move 640,400"), logs)
        self.assertTrue(cap.closed)
        self.assertGreaterEqual(inp.released, 1)

    def test_chunks_split_across_lines(self):
        class ChunkLLM:
            def stream_complete(self, system, messages, on_text=None, stop_check=None, max_tokens=None):
                for chunk in ("click 100,2", "00\ndone\n全部", "完成"):
                    if on_text:
                        on_text(chunk)
                return {"content": [{"type": "text", "text": "click 100,200\ndone\n全部完成"}],
                        "usage": {"input_tokens": 5, "output_tokens": 7},
                        "_ttft_ms": 1.0, "_elapsed_ms": 2.0, "_aborted": False}

        res, logs, _s, inp, _c = self._run(make_cfg(), ChunkLLM())
        self.assertEqual(res["final_text"], "全部完成")
        self.assertEqual(len(inp.clicks), 1)
        self.assertEqual(inp.clicks[0][:2], (200.0, 400.0))

    def test_multi_step(self):
        llm = SeqLLM(["click 100,200\n", "type 不需要\n".replace("type", "text"), "done 好啦"])
        res, logs, _s, inp, _c = self._run(make_cfg(), llm)
        self.assertEqual(llm.calls, 3)
        self.assertEqual(res["steps"], 3)
        self.assertTrue(res["done"])
        self.assertEqual(res["final_text"], "好啦")
        self.assertEqual(len(inp.clicks), 1)
        self.assertEqual(inp.texts, ["不需要"])

    def test_plain_text_reply_ends(self):
        llm = SeqLLM(["屏幕上有一个记事本窗口。"])
        res, logs, _s, inp, _c = self._run(make_cfg(), llm)
        self.assertEqual(res["final_text"], "屏幕上有一个记事本窗口。")
        self.assertFalse(res["done"])
        self.assertEqual(llm.calls, 1)

    def test_nonstream_path(self):
        llm = SeqLLM(["click 640,400\ndone ok"])
        res, logs, _s, inp, _c = self._run(make_cfg(stream=False), llm)
        self.assertEqual(len(inp.clicks), 1)
        self.assertTrue(res["done"])
        self.assertEqual(res["final_text"], "ok")

    def test_llm_error_reported(self):
        class ErrLLM:
            def stream_complete(self, *a, **k):
                raise LLMError("HTTP 500: boom")

        res, logs, _s, _inp, _c = self._run(make_cfg(), ErrLLM())
        self.assertEqual(res["final_text"], "LLM 调用失败")
        self.assertTrue(any(k == "err" and "LLM 调用失败" in t for k, t in logs))

    def test_aborted_stream(self):
        class AbortLLM:
            def stream_complete(self, system, messages, on_text=None, stop_check=None, max_tokens=None):
                if on_text:
                    on_text("move 10,10\n")
                return {"content": [{"type": "text", "text": "move 10,10\n"}],
                        "usage": {}, "_ttft_ms": 1.0, "_elapsed_ms": 2.0, "_aborted": True}

        res, logs, _s, _inp, _c = self._run(make_cfg(), AbortLLM())
        self.assertTrue(any("已停止" in t for k, t in logs if k == "sys"))
        self.assertFalse(res["done"])

    def test_max_steps_cap(self):
        llm = SeqLLM(["move 1,1\n"])
        res, logs, _s, inp, _c = self._run(make_cfg(max_steps=2), llm)
        self.assertEqual(res["steps"], 2)
        self.assertEqual(len(inp.moves), 2)
        self.assertTrue(any("最大步数" in t for k, t in logs if k == "sys"))

    def test_usage_logged_with_time(self):
        llm = SeqLLM(["done 好"])
        _res, logs, _s, _inp, _c = self._run(make_cfg(), llm)
        usage_lines = [t for k, t in logs if k == "usage"]
        self.assertTrue(usage_lines)
        self.assertIn("in=5 out=7", usage_lines[0])
        self.assertIn("first", usage_lines[0])

    def test_drag_scroll_keys_offline(self):
        llm = SeqLLM(["drag 100,100 500,300\nscroll 3\npress f5\nhotkey ctrl+s\ntext hi\n", "done 完成了"])
        res, logs, _s, inp, _c = self._run(make_cfg(), llm)
        self.assertEqual(inp.drags, [(200.0, 200.0, 1000.0, 600.0)])
        self.assertEqual(inp.scrolls, [(3, 0)])
        self.assertEqual(inp.presses, ["f5"])
        self.assertEqual(inp.hotkeys, ["ctrl+s"])
        self.assertEqual(inp.texts, ["hi"])
        self.assertTrue(res["done"])
        self.assertEqual(res["steps"], 2)

    def test_skills_injected_into_system_prompt(self):
        import tempfile
        from unittest import mock
        seen = {}

        class SkillLLM:
            def stream_complete(self, system, messages, on_text=None, stop_check=None, max_tokens=None):
                seen["system"] = system
                if on_text:
                    on_text("done 好")
                return {"content": [{"type": "text", "text": "done 好"}],
                        "usage": {"input_tokens": 5, "output_tokens": 7},
                        "_ttft_ms": 1.0, "_elapsed_ms": 2.0, "_aborted": False}

        with tempfile.TemporaryDirectory() as d, mock.patch("prompts._focused_window_title", return_value=""):
            with open(os.path.join(d, "notepad.md"), "w", encoding="utf-8") as f:
                f.write("match: 记事本\n- 用 win+r 打开记事本\n")
            # 命中：指令含“记事本”
            _res, logs, _s, _inp, _c = self._run(make_cfg(use_skills=True, skills_dir=d), SkillLLM(),
                                                   instruction="打开记事本写你好")
            self.assertIn("APP SKILLS", seen["system"])
            self.assertIn("win+r 打开记事本", seen["system"])
            self.assertTrue(any(k == "sys" and "已加载技能" in t for k, t in logs))
            # 未命中：指令不相关
            self._run(make_cfg(use_skills=True, skills_dir=d), SkillLLM(), instruction="move mouse")
            self.assertNotIn("APP SKILLS", seen["system"])
            # 关闭技能：即使指令命中也不注入
            self._run(make_cfg(use_skills=False, skills_dir=d), SkillLLM(), instruction="打开记事本写你好")
            self.assertNotIn("APP SKILLS", seen["system"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
