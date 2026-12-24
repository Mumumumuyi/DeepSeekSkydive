# -*- coding: utf-8 -*-
import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import requests  # noqa: E402

import llm  # noqa: E402
from llm import LLMClient, LLMError  # noqa: E402


class FakeResp:
    def __init__(self, status, data=None, headers=None):
        self.status_code = status
        self._data = data
        self.headers = headers or {"content-type": "application/json"}
        self.text = json.dumps(data) if data is not None else ("HTTP %s" % status)
        self.closed = False

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data

    def close(self):
        self.closed = True


class FakeSSE(FakeResp):
    def __init__(self, lines, status=200, headers=None):
        super().__init__(status, None, headers or {"content-type": "text/event-stream"})
        self._lines = lines

    def iter_lines(self, decode_unicode=True):
        for ln in self._lines:
            if isinstance(ln, bytes) and decode_unicode:
                # 模拟 requests 在无 charset 头时按 ISO-8859-1 解码（中文乱码现场）
                yield ln.decode("iso-8859-1")
            else:
                yield ln


def sse(obj):
    return "data: " + json.dumps(obj)


OK = {"content": [{"type": "text", "text": "click 100,200"}], "usage": {"input_tokens": 10, "output_tokens": 5}}
SSE_LINES = [
    "",
    sse({"type": "message_start", "message": {"usage": {"input_tokens": 120, "output_tokens": 1}}}),
    sse({"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}}),
    sse({"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "hmm"}}),
    sse({"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig"}}),
    sse({"type": "content_block_stop", "index": 0}),
    sse({"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}}),
    sse({"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "click 100,200\n"}}),
    sse({"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "done 好了"}}),
    sse({"type": "content_block_stop", "index": 1}),
    sse({"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 17}}),
    sse({"type": "message_stop"}),
]


def make_client(max_retries=2, backoff=1.5):
    sleeps = []
    c = LLMClient("http://127.0.0.1:47612", "proxy", "deepseek-v4.1-flash",
                  max_retries=max_retries, retry_backoff_s=backoff, sleep=sleeps.append)
    return c, sleeps


class TestLLMRetry(unittest.TestCase):
    def test_429_retry_after_then_ok(self):
        c, sleeps = make_client()
        seq = [FakeResp(429, headers={"Retry-After": "0.5"}), FakeResp(200, OK)]
        with mock.patch.object(c.session, "post", side_effect=seq) as m:
            data = c.complete("sys", [{"role": "user", "content": "hi"}])
        self.assertEqual(m.call_count, 2)
        self.assertEqual(sleeps, [0.5])
        self.assertEqual(LLMClient.text_of(data), "click 100,200")

    def test_500_backoff_twice_then_ok(self):
        c, sleeps = make_client()
        seq = [FakeResp(500), FakeResp(503), FakeResp(200, OK)]
        with mock.patch.object(c.session, "post", side_effect=seq) as m:
            data = c.complete("sys", [])
        self.assertEqual(m.call_count, 3)
        self.assertEqual(sleeps, [1.5, 3.0])
        self.assertIn("content", data)

    def test_400_not_retried(self):
        c, sleeps = make_client()
        with mock.patch.object(c.session, "post", return_value=FakeResp(400)) as m:
            with self.assertRaises(LLMError) as cm:
                c.complete("sys", [])
        self.assertEqual(m.call_count, 1)
        self.assertEqual(sleeps, [])
        self.assertEqual(cm.exception.status, 400)

    def test_network_error_retried(self):
        c, sleeps = make_client()
        seq = [requests.ConnectionError("boom"), FakeResp(200, OK)]
        with mock.patch.object(c.session, "post", side_effect=seq) as m:
            data = c.complete("sys", [])
        self.assertEqual(m.call_count, 2)
        self.assertEqual(len(sleeps), 1)
        self.assertIn("content", data)

    def test_retries_exhausted(self):
        c, sleeps = make_client(max_retries=2)
        with mock.patch.object(c.session, "post", return_value=FakeResp(502)) as m:
            with self.assertRaises(LLMError) as cm:
                c.complete("sys", [])
        self.assertEqual(m.call_count, 3)  # 1 次 + 2 次重试
        self.assertEqual(len(sleeps), 2)
        self.assertEqual(cm.exception.status, 502)

    def test_zero_retries(self):
        c, sleeps = make_client(max_retries=0)
        with mock.patch.object(c.session, "post", return_value=FakeResp(429)) as m:
            with self.assertRaises(LLMError):
                c.complete("sys", [])
        self.assertEqual(m.call_count, 1)
        self.assertEqual(sleeps, [])

    def test_backoff_capped(self):
        c, sleeps = make_client(max_retries=1, backoff=100)
        with mock.patch.object(c.session, "post", return_value=FakeResp(500)):
            with self.assertRaises(LLMError):
                c.complete("sys", [])
        self.assertEqual(sleeps, [llm.MAX_BACKOFF_S])


class TestRequestBody(unittest.TestCase):
    def _capture_body(self, thinking):
        c = LLMClient("http://127.0.0.1:47612", "proxy", "m", thinking=thinking)
        with mock.patch.object(c.session, "post", return_value=FakeResp(200, OK)) as m:
            c.complete("sys", [])
        return m.call_args.kwargs["json"]

    def test_thinking_disabled_sent(self):
        body = self._capture_body("disabled")
        self.assertEqual(body.get("thinking"), {"type": "disabled"})

    def test_thinking_auto_omits_field(self):
        body = self._capture_body("auto")
        self.assertNotIn("thinking", body)

    def test_stream_flag_sent(self):
        c = LLMClient("http://127.0.0.1:47612", "proxy", "m")
        with mock.patch.object(c.session, "post", return_value=FakeSSE(SSE_LINES)) as m:
            c.stream_complete("sys", [], on_text=None)
        body = m.call_args.kwargs["json"]
        self.assertTrue(body.get("stream"))
        self.assertTrue(m.call_args.kwargs.get("stream"))


class TestWarmPreconnect(unittest.TestCase):
    def test_warm_calls_socket_and_swallows_errors(self):
        c = LLMClient("http://127.0.0.1:47612", "proxy", "m")
        fake = mock.MagicMock()
        with mock.patch.object(llm.socket, "create_connection", return_value=fake) as m:
            self.assertTrue(c.warm())
        m.assert_called_once_with(("127.0.0.1", 47612), timeout=1.0)
        fake.close.assert_called_once()
        with mock.patch.object(llm.socket, "create_connection", side_effect=OSError("down")):
            self.assertFalse(c.warm())


class TestStream(unittest.TestCase):
    def test_sse_deltas_and_usage(self):
        c, _ = make_client()
        deltas = []
        with mock.patch.object(c.session, "post", return_value=FakeSSE(SSE_LINES)):
            data = c.stream_complete("sys", [], on_text=deltas.append)
        self.assertEqual(deltas, ["click 100,200\n", "done 好了"])
        self.assertEqual(LLMClient.text_of(data), "click 100,200\ndone 好了")
        self.assertEqual(data["usage"]["input_tokens"], 120)
        self.assertEqual(data["usage"]["output_tokens"], 17)
        self.assertFalse(data["_aborted"])
        self.assertIn("_elapsed_ms", data)
        self.assertEqual(data["_ttft_ms"], data["_ttft_ms"])  # not None
        self.assertIsNotNone(data["_ttft_ms"])

    def test_sse_utf8_bytes_no_mojibake(self):
        # 回归：响应头无 charset 时必须按 UTF-8 字节解 SSE 行，中文 delta 不能变乱码
        want = "done 已点击 NEXT 和 FINISH，窗口显示 ALL DONE，任务完成。"
        lines = [
            sse({"type": "content_block_start", "index": 0,
                 "content_block": {"type": "text", "text": ""}}).encode("utf-8"),
            sse({"type": "content_block_delta", "index": 0,
                 "delta": {"type": "text_delta", "text": want}}).encode("utf-8"),
            sse({"type": "message_stop"}).encode("utf-8"),
        ]
        c, _ = make_client()
        deltas = []
        fake = FakeSSE(lines)
        with mock.patch.object(c.session, "post", return_value=fake):
            data = c.stream_complete("sys", [], on_text=deltas.append)
        self.assertEqual("".join(deltas), want)
        self.assertEqual(LLMClient.text_of(data), want)
        self.assertNotIn("å", "".join(deltas))

    def test_non_sse_fallback(self):
        c, _ = make_client()
        deltas = []
        resp = FakeResp(200, OK, {"content-type": "application/json"})
        with mock.patch.object(c.session, "post", return_value=resp):
            data = c.stream_complete("sys", [], on_text=deltas.append)
        self.assertEqual(LLMClient.text_of(data), "click 100,200")
        self.assertEqual(deltas, ["click 100,200"])
        self.assertFalse(data["_aborted"])
        self.assertTrue(resp.closed)

    def test_stream_retry_before_start(self):
        c, sleeps = make_client()
        seq = [FakeResp(503), FakeSSE(SSE_LINES)]
        with mock.patch.object(c.session, "post", side_effect=seq) as m:
            data = c.stream_complete("sys", [])
        self.assertEqual(m.call_count, 2)
        self.assertEqual(len(sleeps), 1)
        self.assertEqual(LLMClient.text_of(data), "click 100,200\ndone 好了")

    def test_stop_check_aborts(self):
        c, _ = make_client()
        state = {"n": 0}

        def stop():
            state["n"] += 1
            return state["n"] > 8  # 读到若干行后叫停

        deltas = []
        with mock.patch.object(c.session, "post", return_value=FakeSSE(SSE_LINES)):
            data = c.stream_complete("sys", [], on_text=deltas.append, stop_check=stop)
        self.assertTrue(data["_aborted"])
        self.assertEqual(LLMClient.text_of(data), "click 100,200")

    def test_stream_error_event(self):
        c, _ = make_client()
        lines = [sse({"type": "message_start", "message": {"usage": {"input_tokens": 1}}}),
                 sse({"type": "error", "error": {"type": "overloaded_error", "message": "busy"}})]
        with mock.patch.object(c.session, "post", return_value=FakeSSE(lines)):
            with self.assertRaises(LLMError) as cm:
                c.stream_complete("sys", [])
        self.assertIn("busy", str(cm.exception))

    def test_network_error_retry_then_stream(self):
        c, sleeps = make_client()
        seq = [requests.ConnectionError("x"), FakeSSE(SSE_LINES)]
        with mock.patch.object(c.session, "post", side_effect=seq):
            data = c.stream_complete("sys", [])
        self.assertEqual(len(sleeps), 1)
        self.assertIn("click", LLMClient.text_of(data))


class TestHelpers(unittest.TestCase):
    def test_usage_of(self):
        self.assertEqual(LLMClient.usage_of(OK), "in=10 out=5")

    def test_text_of_skips_empty(self):
        data = {"content": [{"type": "text", "text": "  "}, {"type": "text", "text": "abc"}]}
        self.assertEqual(LLMClient.text_of(data), "abc")


if __name__ == "__main__":
    unittest.main(verbosity=2)
