# -*- coding: utf-8 -*-
"""网络层故障注入：超时、流中断、坏 JSON、502 重试、非 SSE 垃圾。"""
import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import requests  # noqa: E402

from llm import LLMClient, LLMError  # noqa: E402


def sse(obj):
    return "data: " + json.dumps(obj)


OK_LINES = [
    sse({"type": "message_start", "message": {"usage": {"input_tokens": 12, "output_tokens": 0}}}),
    sse({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
    sse({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "done 好"}}),
    sse({"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 3}}),
    sse({"type": "message_stop"}),
]


class Resp:
    def __init__(self, status=200, data=None, headers=None, text=""):
        self.status_code = status
        self._data = data
        self.headers = headers or {"content-type": "application/json"}
        self.text = text or (json.dumps(data) if data is not None else "err")
        self.closed = False

    def json(self):
        if self._data is None:
            raise ValueError("not json")
        return self._data

    def close(self):
        self.closed = True


class SSEResp(Resp):
    def __init__(self, lines, break_after=None):
        super().__init__(200, None, {"content-type": "text/event-stream"})
        self._lines = lines
        self._break_after = break_after

    def iter_lines(self, decode_unicode=True):
        for i, ln in enumerate(self._lines):
            if self._break_after is not None and i >= self._break_after:
                raise requests.exceptions.ChunkedEncodingError("connection cut")
            yield ln


def client(max_retries=2):
    sleeps = []
    c = LLMClient("http://127.0.0.1:47612", "proxy", "deepseek-v4.1-flash",
                  max_retries=max_retries, retry_backoff_s=1.0, sleep=sleeps.append)
    return c, sleeps


class TestFaultInjection(unittest.TestCase):
    def test_timeout_then_success(self):
        c, sleeps = client()
        seq = [requests.Timeout("read timed out"), SSEResp(OK_LINES)]
        with mock.patch.object(c.session, "post", side_effect=seq) as m:
            data = c.stream_complete("sys", [])
        self.assertEqual(m.call_count, 2)
        self.assertEqual(len(sleeps), 1)
        self.assertEqual(LLMClient.text_of(data), "done 好")

    def test_stream_cut_midway_raises(self):
        c, _ = client()
        resp = SSEResp(OK_LINES, break_after=2)
        with mock.patch.object(c.session, "post", return_value=resp):
            with self.assertRaises(LLMError) as cm:
                c.stream_complete("sys", [])
        self.assertIn("流式网络错误", str(cm.exception))
        self.assertTrue(resp.closed)

    def test_bad_sse_lines_ignored(self):
        c, _ = client()
        lines = ["data: not-json-at-all", "data: {\"type\":\"mystery\"}", ": comment",
                 sse({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ok"}}),
                 sse({"type": "message_stop"})]
        with mock.patch.object(c.session, "post", return_value=SSEResp(lines)):
            data = c.stream_complete("sys", [])
        self.assertEqual(LLMClient.text_of(data), "ok")

    def test_non_sse_but_invalid_json(self):
        c, _ = client()
        resp = Resp(200, None, {"content-type": "application/json"}, text="<html>bad gateway</html>")
        with mock.patch.object(c.session, "post", return_value=resp):
            with self.assertRaises(LLMError):
                c.stream_complete("sys", [])

    def test_502_twice_then_ok(self):
        c, sleeps = client(max_retries=2)
        seq = [Resp(502), Resp(500), SSEResp(OK_LINES)]
        with mock.patch.object(c.session, "post", side_effect=seq) as m:
            data = c.stream_complete("sys", [])
        self.assertEqual(m.call_count, 3)
        self.assertEqual(sleeps, [1.0, 2.0])
        self.assertEqual(LLMClient.text_of(data), "done 好")

    def test_complete_invalid_json(self):
        c, _ = client()
        resp = Resp(200, None, {"content-type": "application/json"}, text="garbage")
        with mock.patch.object(c.session, "post", return_value=resp):
            with self.assertRaises(LLMError):
                c.complete("sys", [])

    def test_stream_cut_loses_partial_text_as_error(self):
        # 流在收到部分文本后被切断：必须抛错（不能把半截命令当成完整回复执行）
        c, _ = client()
        lines = [sse({"type": "content_block_delta", "index": 0,
                      "delta": {"type": "text_delta", "text": "click 100,"}}),
                 sse({"type": "message_stop"})]
        with mock.patch.object(c.session, "post", return_value=SSEResp(lines, break_after=1)):
            with self.assertRaises(LLMError):
                c.stream_complete("sys", [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
