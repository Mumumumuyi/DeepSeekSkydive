# -*- coding: utf-8 -*-
"""DeepSeek Messages 客户端（Anthropic /v1/messages 兼容）：

- 连接复用（requests.Session，keep-alive）
- 429/5xx/网络重试（指数退避 + Retry-After，上限 30s）
- SSE 流式（stream=True）：文字 delta 增量回调，边收边用；不支持流式的端点自动回退普通 JSON
- thinking 开关：默认 {"type": "disabled"}（实测 deepseek-v4.1-flash 关思考 1.2s vs 开思考 3-6s）

默认直连 DeepSeek 官方 https://api.deepseek.com/anthropic（模型 deepseek-flash）。官方不可用
（网络、余额、限流）且配置了 fallback_base_url 时，自动改走备用线路。
api_key 写成 "env:变量名" 时从环境变量读取，密钥不落盘。
"""
import json
import os
import queue
import socket
import threading
import time

import requests

RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}
MAX_BACKOFF_S = 30.0


class LLMError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def resolve_key(value):
    value = str(value or "")
    return os.environ.get(value[4:], "") if value.startswith("env:") else value


_clients = {}
_clients_lock = threading.Lock()


def shared_client(cfg):
    """按配置取共用客户端：跨任务复用同一条 HTTPS 连接，省掉每次约 0.6 秒的 TLS 握手。"""
    common = (cfg.get("request_timeout", 180), cfg.get("max_tokens", 2048))
    thinking = cfg.get("thinking", "disabled")
    key = resolve_key(cfg.get("api_key"))
    ident = (cfg["base_url"], key, cfg["model"], cfg.get("fallback_base_url"), cfg.get("fallback_model"),
             thinking, cfg.get("max_retries", 2)) + common
    with _clients_lock:
        c = _clients.get(ident)
        if c is None:
            backup = None
            if cfg.get("fallback_base_url") and cfg["fallback_base_url"] != cfg["base_url"]:
                backup = LLMClient(cfg["fallback_base_url"], resolve_key(cfg.get("fallback_api_key")),
                                   cfg.get("fallback_model") or cfg["model"], *common,
                                   cfg.get("max_retries", 2), cfg.get("retry_backoff_s", 1.5), thinking=thinking)
            if backup is not None and not key:
                c = backup                      # 没配官方密钥：直接用备用线路
            else:
                # 有备用线路时主线路只快速重试一次，不让用户干等退避
                c = LLMClient(cfg["base_url"], key, cfg["model"], *common,
                              1 if backup else cfg.get("max_retries", 2),
                              0.2 if backup else cfg.get("retry_backoff_s", 1.5), thinking=thinking)
                c.fallback = backup
            _clients.clear()
            _clients[ident] = c
        return c


class LLMClient:
    fallback = None         # 备用 LLMClient
    on_fallback = None      # on_fallback(原因) 切到备用线路时回调

    def __init__(self, base_url, api_key, model, timeout=180, max_tokens=2048,
                 max_retries=2, retry_backoff_s=1.5, sleep=time.sleep,
                 thinking="disabled", session=None):
        self.base_url = (base_url or "").strip()
        self.api_key = api_key or ""
        self.model = model
        self.timeout = int(timeout or 180)
        self.max_tokens = int(max_tokens or 2048)
        self.max_retries = max(0, int(max_retries if max_retries is not None else 2))
        self.retry_backoff_s = max(0.0, float(retry_backoff_s if retry_backoff_s is not None else 1.5))
        self._sleep = sleep
        self.thinking = str(thinking or "").strip().lower()
        self.session = session if session is not None else requests.Session()

    def _messages_url(self):
        u = self.base_url.rstrip("/")
        if u.endswith("/v1/messages"):
            return u
        if u.endswith("/v1"):
            return u + "/messages"
        return u + "/v1/messages"

    def _backoff(self, attempt, resp):
        """第 attempt 次失败后的等待秒数（优先 Retry-After，其次指数退避）。"""
        if resp is not None:
            ra = resp.headers.get("Retry-After") if getattr(resp, "headers", None) is not None else None
            if ra:
                try:
                    return max(0.0, min(MAX_BACKOFF_S, float(ra)))
                except Exception:
                    pass
        return min(MAX_BACKOFF_S, self.retry_backoff_s * (2 ** (attempt - 1)))

    def _headers(self):
        headers = {
            "content-type": "application/json",
            "anthropic-version": "2023-06-01",
        }
        if self.api_key:
            headers["x-api-key"] = self.api_key
            headers["authorization"] = "Bearer " + self.api_key
        return headers

    def _body(self, system, messages, max_tokens=None, stream=False):
        body = {
            "model": self.model,
            "max_tokens": int(max_tokens or self.max_tokens),
            "messages": messages,
        }
        if system:
            body["system"] = system
        if stream:
            body["stream"] = True
        if self.thinking == "disabled":
            body["thinking"] = {"type": "disabled"}
        return body

    def _post(self, body, stream=False):
        """发请求；主线路彻底失败时改走备用线路（400/404/413 这类请求本身的错误除外）。"""
        try:
            return self._post_primary(body, stream)
        except LLMError as e:
            if self.fallback is None or e.status in (400, 404, 413, 422):
                raise
            if self.on_fallback is not None:
                self.on_fallback(str(e)[:120])
            return self.fallback._post(dict(body, model=self.fallback.model), stream)

    def prewarm(self):
        """提前建好到服务端的 HTTPS 连接并留在连接池里（打开输入框 / 开始说话时在后台调用）。"""
        try:
            self.session.get(self.base_url, timeout=4).close()
            return True
        except requests.RequestException:
            return False

    def _post_primary(self, body, stream=False):
        """POST 到 /v1/messages，带 429/5xx/网络重试（仅在建流之前；流中断不重放）。"""
        url = self._messages_url()
        headers = self._headers()
        attempt = 0
        while True:
            attempt += 1
            try:
                r = self.session.post(url, headers=headers, json=body, timeout=self.timeout, stream=stream)
            except requests.RequestException as e:
                if attempt <= self.max_retries:
                    self._sleep(self._backoff(attempt, None))
                    continue
                raise LLMError("网络错误: %s" % e)
            if r.status_code == 200:
                return r
            try:
                text = r.text[:800]
            except Exception:
                text = ""
            err = LLMError("HTTP %s: %s" % (r.status_code, text), status=r.status_code)
            if attempt <= self.max_retries and r.status_code in RETRYABLE_STATUS:
                self._sleep(self._backoff(attempt, r))
                continue
            raise err

    def warm(self):
        """预热到 base_url 的 TCP 连接（减少首请求建连抖动）；失败不抛，返回 bool。"""
        try:
            from urllib.parse import urlsplit
            u = urlsplit(self.base_url)
            host = u.hostname
            port = u.port or (443 if u.scheme == "https" else 80)
            if not host:
                return False
            s = socket.create_connection((host, port), timeout=1.0)
            s.close()
            return True
        except Exception:
            return False

    def stream_hedged(self, system, messages, on_text=None, stop_check=None, hedge_after=1.2):
        """同 stream_complete，但首字超过 hedge_after 秒没来就补发一份相同请求，用先出字的那份。
        只在服务端偶发排队时才多花一份额度。请求在后台线程里跑，所以等首字期间急停也能立刻返回。"""
        q, t0 = queue.Queue(), time.perf_counter()
        drop = [threading.Event(), threading.Event()]

        def work(i):
            try:
                data = self.stream_complete(system, messages, on_text=lambda d: q.put((i, "text", d)),
                                            stop_check=drop[i].is_set)
                q.put((i, "end", data))
            except Exception as e:
                q.put((i, "error", e))

        def launch(i):
            threading.Thread(target=work, args=(i,), name="LLM-%d" % i, daemon=True).start()

        launch(0)
        started, failed, winner, first, parts = 1, 0, None, None, []
        while True:
            if stop_check is not None and stop_check():
                for d in drop:
                    d.set()
                ms = (time.perf_counter() - t0) * 1000.0
                return {"content": [{"type": "text", "text": "".join(parts)}] if parts else [], "usage": {},
                        "_ttft_ms": first or ms, "_elapsed_ms": ms, "_aborted": True}
            if winner is None and started == 1 and time.perf_counter() - t0 > hedge_after:
                started = 2
                launch(1)
            try:
                i, kind, val = q.get(timeout=0.03)
            except queue.Empty:
                continue
            if kind == "error":
                failed += 1
                if winner == i or failed >= started:
                    raise val
                continue
            if winner is None:
                winner, first = i, (time.perf_counter() - t0) * 1000.0
                drop[1 - i].set()
            if i != winner:
                continue
            if kind == "text":
                parts.append(val)
                if on_text is not None:
                    on_text(val)
                continue
            val["_ttft_ms"], val["_elapsed_ms"] = first, (time.perf_counter() - t0) * 1000.0
            val["_hedged"] = started == 2
            return val

    # ------------------------------------------------------------ non-stream
    def complete(self, system, messages, max_tokens=None):
        r = self._post(self._body(system, messages, max_tokens, stream=False), stream=False)
        try:
            data = r.json()
        except Exception:
            raise LLMError("响应不是 JSON: %s" % r.text[:400])
        if isinstance(data, dict) and data.get("type") == "error":
            raise LLMError("API error: %s" % str(data)[:600])
        return data

    # ---------------------------------------------------------------- stream
    def stream_complete(self, system, messages, on_text=None, stop_check=None, max_tokens=None):
        """流式调用：文字 delta 通过 on_text(delta) 增量回调。

        返回与 complete() 同形的 data（content/usage），并附：
          _ttft_ms 首个文字 delta 耗时（毫秒）、_elapsed_ms 总耗时、_aborted 是否被 stop_check 中止。
        端点若返回非 SSE（不支持流式），自动按普通 JSON 解析（结果等价，on_text 一次性回调全文）。
        """
        t0 = time.perf_counter()
        r = self._post(self._body(system, messages, max_tokens, stream=True), stream=True)
        ct = (getattr(r, "headers", None) or {}).get("content-type", "") if getattr(r, "headers", None) is not None else ""
        ct = str(ct).lower()
        if "text/event-stream" not in ct:
            # 回退：非 SSE 响应（普通 JSON）
            try:
                data = r.json()
            except Exception:
                raise LLMError("响应不是 JSON: %s" % getattr(r, "text", "")[:400])
            finally:
                try:
                    r.close()
                except Exception:
                    pass
            if isinstance(data, dict) and data.get("type") == "error":
                raise LLMError("API error: %s" % str(data)[:600])
            text = self.text_of(data)
            if text and on_text is not None:
                on_text(text)
            elapsed = (time.perf_counter() - t0) * 1000.0
            if isinstance(data, dict):
                data["_ttft_ms"] = elapsed
                data["_elapsed_ms"] = elapsed
                data["_aborted"] = False
            return data

        text_parts = []
        usage = {}
        ttft = None
        aborted = False
        try:
            # 注意：不要用 iter_lines(decode_unicode=True) —— 响应头无 charset 时 requests 会按
            # ISO-8859-1 解码，中文 delta 会变成 "ç¨æ·" 乱码；SSE 规定 UTF-8，这里按字节收行自解码。
            for raw in r.iter_lines(decode_unicode=False):
                if stop_check is not None and stop_check():
                    aborted = True
                    break
                if not raw:
                    continue
                if isinstance(raw, bytes):
                    line = raw.decode("utf-8", errors="replace").strip()
                else:
                    line = raw.strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    obj = json.loads(payload)
                except Exception:
                    continue
                typ = obj.get("type")
                if typ == "message_start":
                    usage.update((obj.get("message") or {}).get("usage") or {})
                elif typ == "content_block_start":
                    blk = obj.get("content_block") or {}
                    if blk.get("type") == "text":
                        t = blk.get("text") or ""
                        if t:
                            text_parts.append(t)
                            if on_text is not None:
                                on_text(t)
                elif typ == "content_block_delta":
                    d = obj.get("delta") or {}
                    if d.get("type") == "text_delta":
                        t = d.get("text") or ""
                        if t:
                            if ttft is None:
                                ttft = (time.perf_counter() - t0) * 1000.0
                            text_parts.append(t)
                            if on_text is not None:
                                on_text(t)
                elif typ == "message_delta":
                    u = obj.get("usage") or {}
                    for k, v in u.items():
                        if v is not None or k not in usage:
                            usage[k] = v
                elif typ == "error":
                    err = obj.get("error") or {}
                    raise LLMError("stream error: %s" % (err.get("message") or str(obj))[:500])
                elif typ == "message_stop":
                    break
        except LLMError:
            raise
        except requests.RequestException as e:
            raise LLMError("流式网络错误: %s" % e)
        finally:
            try:
                r.close()
            except Exception:
                pass

        text = "".join(text_parts)
        elapsed = (time.perf_counter() - t0) * 1000.0
        data = {
            "content": [{"type": "text", "text": text}] if text else [],
            "usage": usage,
            "_ttft_ms": ttft if ttft is not None else elapsed,
            "_elapsed_ms": elapsed,
            "_aborted": aborted,
        }
        return data

    @staticmethod
    def text_of(data):
        parts = []
        for b in data.get("content", []) or []:
            if isinstance(b, dict) and b.get("type") == "text":
                t = b.get("text") or ""
                if t.strip():
                    parts.append(t)
        return "\n".join(parts).strip()

    @staticmethod
    def usage_of(data):
        u = data.get("usage") or {}
        try:
            return "in=%s out=%s" % (u.get("input_tokens", "?"), u.get("output_tokens", "?"))
        except Exception:
            return ""
