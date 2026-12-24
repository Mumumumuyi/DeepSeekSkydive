# -*- coding: utf-8 -*-
"""DeepSeek Skydive 的 agent 循环：截图 → DeepSeek（流式）→ 边收边执行命令 → 新截图。

速度设计：
- 流式：模型吐出一个完整命令行就立刻执行（不等整段回复生成完）
- thinking 关闭（config "thinking": "disabled"）→ 实测单步 1.2s vs 3-6s
- 工具函数可注入（llm / capture / input_）→ 离线 fake-LLM 回归测试
"""
import time

from capture import ScreenCapture
from dsl import Executor, parse_command, parse_response
from input_win import WindowsInput
from llm import LLMClient, LLMError, shared_client
from prompts import SYSTEM_PROMPT, build_turn_text

_FENCE_LINES = ("```", "```text", "```bash")


def prune_images(messages, keep=2):
    """只保留最近 keep 张截图，老图换成文字占位（省 token）。"""
    count = 0
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if m.get("role") != "user" or not isinstance(m.get("content"), list):
            continue
        for j in range(len(m["content"]) - 1, -1, -1):
            b = m["content"][j]
            if isinstance(b, dict) and b.get("type") == "image":
                count += 1
                if count > keep:
                    m["content"][j] = {"type": "text", "text": "[earlier screenshot omitted]"}


class AgentRun:
    """一次用户指令的完整执行。log(kind, text) / status(text) 是回调（可能来自工作线程）。

    confirm_cb(text) -> bool：DSL `confirm` 命令用；None 表示没有确认 UI（按拒绝处理）。
    viewport_cb((left, top, w, h))：告诉 UI 当前截图区域（多显示器时把 overlay 摆过去）。
    llm / capture / input_：可注入假对象做离线测试（默认真实实现）。
    """

    def __init__(self, cfg, log, status, overlay_show, stop_event, confirm_cb=None, viewport_cb=None,
                 llm=None, capture=None, input_=None):
        self.cfg = cfg
        self.log = log
        self.status = status
        self.overlay_show = overlay_show
        self.stop_event = stop_event
        self.confirm_cb = confirm_cb
        self.viewport_cb = viewport_cb
        self._llm = llm
        self._capture = capture
        self._input = input_
        self._system_prompt = SYSTEM_PROMPT

    def _resolve_system_prompt(self, instruction):
        """按前台窗口标题 + 用户指令匹配 skills/*.md，命中则拼进 system prompt（few-shot 技能）。"""
        cfg = self.cfg
        if not cfg.get("use_skills", True):
            return SYSTEM_PROMPT
        try:
            import skills as skillsmod
            from prompts import _focused_window_title
            sdir = skillsmod.resolve_skills_dir(cfg)
            ctx = (instruction or "") + " " + (_focused_window_title() or "")
            matched = skillsmod.match_skills(skillsmod.load_skills(sdir), ctx)
            if matched:
                self.log("sys", "已加载技能: %s" % ", ".join(s["name"] for s in matched))
                return skillsmod.build_system_prompt(SYSTEM_PROMPT, matched)
        except Exception:
            pass
        return SYSTEM_PROMPT

    def _sleep(self, seconds):
        """可被急停打断的睡眠。"""
        t0 = time.time()
        while time.time() - t0 < seconds:
            if self.stop_event.is_set():
                return
            time.sleep(min(0.05, max(0.0, seconds - (time.time() - t0))))

    def _log_usage(self, data, elapsed_ms):
        u = data.get("usage") or {}
        if data.get("_aborted") and not u.get("input_tokens") and not u.get("output_tokens"):
            usage = "in=n/a out=n/a"
        else:
            usage = LLMClient.usage_of(data)
        if data.get("_ttft_ms") is not None:
            extra = " %.1fs (first %.1fs)" % (elapsed_ms / 1000.0, float(data.get("_ttft_ms") or 0) / 1000.0)
        else:
            extra = " %.1fs" % (elapsed_ms / 1000.0,)
        self.log("usage", "[%s] %s%s" % (self.cfg.get("model", ""), usage, extra))

    # ------------------------------------------------------------ 流式一步
    def _step_stream(self, llm, ex, messages, shot, step, max_steps):
        """流式：文字 delta 累积成行，完整命令行立刻执行；返回 outcome dict。"""
        buf = ""
        text_parts = []
        results = []
        text_lines = []
        state = {"done": False, "done_text": "", "has_cmd": False, "aborted": False,
                 "halted": False}
        last_status_n = [0]

        def handle_line(raw_line):
            line = raw_line.rstrip("\r")
            s = line.strip()
            if not s or s in _FENCE_LINES or state["halted"]:
                return
            cmd = parse_command(line)
            if cmd is None:
                text_lines.append(s)
                return
            if cmd.name == "done":
                state["done"] = True
                dt = (cmd.params.get("text") or "").strip()
                if dt:
                    state["done_text"] = dt
                return
            if self.stop_event.is_set():
                state["aborted"] = True
                return
            out = ex.execute(cmd, shot)
            self.log("cmd", cmd.raw)
            self.log("ok" if out.ok else "err", out.message)
            results.append(("OK " if out.ok else "ERR ") + out.message)
            state["has_cmd"] = True
            state["halted"] = out.halt

        def on_text(delta):
            nonlocal buf
            text_parts.append(delta)
            buf += delta
            while "\n" in buf:
                ln, buf = buf.split("\n", 1)
                handle_line(ln)
            n = sum(len(p) for p in text_parts)
            if n - last_status_n[0] >= 40:
                last_status_n[0] = n
                self.status("第 %d/%d 步 · 生成中… %d 字" % (step, max_steps, n))

        try:
            data = llm.stream_complete(self._system_prompt, messages, on_text=on_text,
                                       stop_check=self.stop_event.is_set)
        except LLMError as e:
            return {"error": "LLM 调用失败: %s" % e}
        except Exception as e:  # 防御：别让 UI 线程炸
            return {"error": "LLM 调用失败: %r" % (e,)}

        if buf.strip():
            handle_line(buf)
        text = "".join(text_parts).strip()
        self._log_usage(data, float(data.get("_elapsed_ms") or 0))
        if not text:
            return {"error": "模型返回空文本"}
        self.log("model", text)
        aborted = bool(data.get("_aborted")) or state["aborted"]
        return {
            "text": text,
            "results": results,
            "has_cmd": state["has_cmd"] or state["done"],
            "done": state["done"],
            "done_text": state["done_text"],
            "text_lines": text_lines,
            "aborted": aborted,
        }

    # ------------------------------------------------------------ 非流式一步
    def _step_plain(self, llm, ex, messages, shot, step, max_steps):
        t0 = time.perf_counter()
        try:
            data = llm.complete(self._system_prompt, messages)
        except LLMError as e:
            return {"error": "LLM 调用失败: %s" % e}
        except Exception as e:
            return {"error": "LLM 调用失败: %r" % (e,)}
        elapsed = (time.perf_counter() - t0) * 1000.0
        self._log_usage(data, elapsed)
        text = LLMClient.text_of(data)
        if not text:
            return {"error": "模型返回空文本"}
        self.log("model", text)
        cmds, texts = parse_response(text)
        results = []
        done = False
        done_text = ""
        aborted = False
        has_cmd = False
        for cmd in cmds:
            if self.stop_event.is_set():
                aborted = True
                break
            if cmd.name == "done":
                done = True
                t = (cmd.params.get("text") or "").strip()
                if t:
                    done_text = t
                continue
            out = ex.execute(cmd, shot)
            self.log("cmd", cmd.raw)
            self.log("ok" if out.ok else "err", out.message)
            results.append(("OK " if out.ok else "ERR ") + out.message)
            has_cmd = True
            if out.halt:
                break
        return {
            "text": text,
            "results": results,
            "has_cmd": has_cmd or done,
            "done": done,
            "done_text": done_text,
            "text_lines": texts,
            "aborted": aborted,
        }

    # ------------------------------------------------------------------ run
    def run(self, instruction):
        cfg = self.cfg
        cap = self._capture or ScreenCapture(cfg.get("monitor", 1), coord_space=1000)
        llm = self._llm or shared_client(cfg)
        inp = self._input or WindowsInput()
        ex = Executor(inp, draw_cb=self.overlay_show, stop_check=self.stop_event.is_set,
                      click_delay_ms=cfg.get("click_delay_ms", 60), confirm_cb=self.confirm_cb)
        self._system_prompt = self._resolve_system_prompt(instruction)
        messages = []
        last_results = None
        final_text = ""
        steps_done = 0
        is_done = False
        viewport_sent = None
        use_stream = bool(cfg.get("stream", True))
        settle = max(0.0, float(cfg.get("action_settle_ms", 200)) / 1000.0)
        keep_images = max(1, int(cfg.get("keep_images", 2)))
        try:
            max_steps = max(1, int(cfg.get("max_steps", 12)))
            for step in range(1, max_steps + 1):
                steps_done = step
                if self.stop_event.is_set():
                    self.log("sys", "已停止（用户急停）")
                    break
                shot = cap.grab(cfg.get("picture_width", 1280), cfg.get("jpeg_quality", 70))
                rect = shot.desktop_rect()
                if rect != viewport_sent:
                    viewport_sent = rect
                    if self.viewport_cb is not None:
                        try:
                            self.viewport_cb(rect)
                        except Exception:
                            pass
                note = build_turn_text(step, max_steps, shot, instruction, last_results, step == 1)
                messages.append({
                    "role": "user",
                    "content": [
                        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": shot.data}},
                        {"type": "text", "text": note},
                    ],
                })
                prune_images(messages, keep=keep_images)

                self.status("第 %d/%d 步 · 请求 DeepSeek…" % (step, max_steps))
                if use_stream:
                    outcome = self._step_stream(llm, ex, messages, shot, step, max_steps)
                else:
                    outcome = self._step_plain(llm, ex, messages, shot, step, max_steps)

                if outcome.get("error"):
                    self.log("err", outcome["error"])
                    final_text = "LLM 调用失败" if "LLM" in outcome["error"] else ""
                    break
                text = outcome.get("text") or ""
                if text:
                    messages.append({"role": "assistant", "content": text})
                if outcome.get("aborted"):
                    self.log("sys", "已停止（用户急停）")
                    break
                if outcome.get("done"):
                    final_text = (outcome.get("done_text")
                                  or "\n".join(t for t in (outcome.get("text_lines") or []) if t.strip().lower() not in ("done", "")).strip()
                                  or text)
                    is_done = True
                    break
                if not outcome.get("has_cmd"):
                    final_text = text
                    break
                last_results = outcome.get("results") or []
                if self.stop_event.is_set():
                    self.log("sys", "已停止（用户急停）")
                    break
                if settle > 0:
                    self._sleep(settle)
            else:
                self.log("sys", "已达最大步数 %d，自动结束" % max_steps)

            if self.stop_event.is_set() and not final_text:
                final_text = "（已停止）"
            return {"ok": True, "final_text": final_text, "steps": steps_done, "done": is_done}
        finally:
            try:
                inp.release_all()
            except Exception:
                pass
            try:
                cap.close()
            except Exception:
                pass
