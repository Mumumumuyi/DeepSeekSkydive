# -*- coding: utf-8 -*-
"""实时连续观察循环（RealtimeRun）。

DeepSeek 是回合制的图文接口，所以把「实时」做在回合之间：
  1) 采集不停：VideoStream 后台连续抓屏，发请求瞬间取最新帧；动作后等画面稳定（wait_settled）再观察。
  2) 边生成边执行：SSE 逐行解析，一行命令完整就立刻执行。
  3) 随时可打断，打断后丢弃该回复剩余命令、松开所有按键，再用新画面重新决策：
       stop  急停            → 结束任务
       steer 用户追加指令     → 作为 [user update] 进入下一回合
       user  真人动了鼠标键盘 → 让出控制权，等用户停手后继续
  4) 每回合回执：哪些命令已生效、屏幕哪里变了；连续无效的重复动作会被提醒并最终终止。
  5) event_cb(kind, payload) 逐条上报；逐回合延迟打点汇总为 [rt] 日志。
可注入 llm / video / mic / input_ / monitor 做离线测试。
"""
import collections
import re
import threading
import time

from agent import prune_images
from capture import ScreenCapture  # noqa: F401  (保留兼容导入)
from dsl import Executor, describe, has_markup, parse_command, strip_markup
from input_win import WindowsInput
from llm import LLMClient, LLMError, shared_client
from prompts import SYSTEM_PROMPT, build_turn_text
from stream import VideoStream, MicrophoneStream, LoopbackAudioStream  # noqa: F401
from stream import change_between, changed_fraction, reaction, same_around
import controls
import user_guard
from user_guard import PhysicalInputMonitor

_FENCE_LINES = ("```", "```text", "```bash")
COORD_SPACE = 1000          # DeepSeek V4.1 Flash 的原生定位坐标系（见 capture.py）
USER_BUSY_S = 0.6           # 真人这么久内移动过鼠标 → 视为正在操作
USER_IDLE_S = 1.2           # 真人停手这么久后恢复
STALL_LIMIT = 3             # 同样的命令连续几回合都没让屏幕变化就终止

# 指令里有先后、条件或目标状态 → 多步任务，「完成」必须看过结果画面才算数
_MULTI_STEP = re.compile(r"直到|然后|接着|随后|之后|完成后|变化后|再(?!见|来一)|一步步|依次|分别|逐个|所有|每个|until|then|after|\bwhen\b|each|every|all\b", re.I)

# 语音常把同音字写错、标点也不稳：比较两句话是否一样时只看字
def same_words(a, b):
    f = lambda s: re.sub(r"[\W_]+", "", str(s or "")).lower()
    return f(a) == f(b)


HOLD_MAX_S = 8.0            # 听到有人说话后最多暂停这么久

_STOP_WORDS = ("停止", "停下", "停", "停一下", "取消", "别动了", "stop", "cancel")


class Prefetch:
    """用户还没提交时就先问模型：把回复攒着，提交后内容与画面都没变才拿来用，否则作废。绝不提前执行。"""

    MAX_AGE_S = 8.0

    def __init__(self, llm, system, messages, instruction, frame):
        """messages：现成的消息，或返回 (消息, 控件表) 的函数（在后台线程里准备）。"""
        self.instruction, self.frame, self.messages = instruction, frame, messages
        self.table = controls.ControlTable()
        self._cond = threading.Condition()
        self._deltas, self._data, self._error = [], None, None
        self._cancel = threading.Event()
        self.t0 = time.time()
        threading.Thread(target=self._run, args=(llm, system), name="Prefetch", daemon=True).start()

    def _run(self, llm, system):
        try:
            if callable(self.messages):
                self.messages, self.table = self.messages()
            data, err = llm.stream_complete(system, self.messages, on_text=self._push,
                                            stop_check=self._cancel.is_set), None
        except Exception as e:
            data, err = None, e
        with self._cond:
            self._data, self._error = data, err
            self._cond.notify_all()

    def _push(self, delta):
        with self._cond:
            self._deltas.append(delta)
            self._cond.notify_all()

    def cancel(self):
        self._cancel.set()

    def usable(self, instruction, frame):
        if (not same_words(instruction, self.instruction) or self._error is not None or self._cancel.is_set()
                or time.time() - self.t0 > self.MAX_AGE_S):
            return False
        # 别的窗口在滚动、时钟在走都没关系；大面积变化（切了窗口 / 弹了对话框）才整份作废
        return changed_fraction(self.frame, frame) < 0.25

    def still_valid(self, cmd, now):
        """执行前逐条检查：命令要点的位置附近，现在和模型看到的那张图是否一样。"""
        p = cmd.params
        pts = [(p[a], p[b]) for a, b in (("x", "y"), ("x1", "y1"), ("x2", "y2"))
               if p.get(a) is not None and p.get(b) is not None]
        return p.get("relative") or all(same_around(self.frame, now, x, y) for x, y in pts)

    def stream_complete(self, system, messages, on_text=None, stop_check=None, max_tokens=None):
        """与 LLMClient 同接口：先放出已攒下的内容，再跟着后续流。计时从此刻（用户提交）算起。"""
        t0, first, i = time.perf_counter(), None, 0
        aborted = False
        while True:
            with self._cond:
                while i >= len(self._deltas) and self._data is None and self._error is None:
                    self._cond.wait(0.03)
                    if stop_check is not None and stop_check():
                        aborted = True
                        break
                chunk, finished = self._deltas[i:], self._data is not None or self._error is not None
                i = len(self._deltas)
            if chunk and first is None:
                first = (time.perf_counter() - t0) * 1000.0
            for d in chunk:
                on_text(d)
            if aborted or (stop_check is not None and stop_check()):
                self.cancel()
                aborted = True
                break
            if finished:
                break
        if self._error is not None:
            raise self._error
        ms = (time.perf_counter() - t0) * 1000.0
        out = dict(self._data or {"usage": {}})
        out.update(_ttft_ms=ms if first is None else first, _elapsed_ms=ms, _aborted=aborted)
        return out


class RealtimeRun:
    """一次用户指令的实时流式执行。

    log(kind, text) / status(text)：与 AgentRun 相同（工作线程回调）。
    confirm_cb / viewport_cb：同 AgentRun。
    llm / video / mic / input_：可注入假对象做离线测试（默认真实实现）。
    event_cb(kind, payload)：事件回调（可选）。
    """

    def __init__(self, cfg, log, status, overlay_show, stop_event, confirm_cb=None, viewport_cb=None,
                 llm=None, video=None, mic=None, input_=None, event_cb=None, sys_audio=None,
                 monitor=None):
        self.cfg = cfg
        self.log = log
        self.status = status
        self.overlay_show = overlay_show
        self.stop_event = stop_event
        self.confirm_cb = confirm_cb
        self.viewport_cb = viewport_cb
        self._llm = llm
        self._video = video
        self._mic = mic
        self._input = input_
        self._event_cb = event_cb
        self._sys_audio = sys_audio
        self._system_prompt = SYSTEM_PROMPT
        self._monitor = monitor
        self.own_hwnds = lambda: ()      # 自家窗口句柄（UI 注入）
        self.focus_target = lambda: None    # 把键盘焦点还给用户原来的窗口（UI 注入）
        self.target_title = lambda: None    # 该窗口的标题
        self.target_hwnd = user_guard.foreground    # 要操作的窗口（UI 注入）
        self.from_voice = False             # 指令来自语音识别
        self.hint = ""                      # 界面层已经替用户做了的事
        self._table = controls.ControlTable()       # 当前画面对应的控件表
        self._said = ""                     # 用户说过的全部话（判断风险动作是否明确要求过）
        self._approved = False              # 用户刚允许过一次 confirm
        self._hold_until = 0.0              # 有人在说话：先不做新的动作
        self.prefetch = None                # 可能已经在路上的首轮回复
        self._steer = collections.deque()
        self._frame = None
        self._obs_ts = 0.0          # 当前回合所依据画面的时间
        self._cmd_ts = 0.0          # 当前命令开始执行的时间
        self._clicked = None        # 最近一次点击 (桌面x, y, 窗口, 露出的格子, 点之前的帧)
        self._spent = None          # 点过但窗口没反应的位置：本回合不许再点
        self._blocked = 0           # 被拦下的重复点击次数
        self._real_input = input_ is None

    # ---------------------------------------------------------------- 打断
    def steer(self, text):
        """任务进行中追加 / 纠正指令（线程安全）；当前回复立即中断。"""
        text = str(text or "").strip()
        if text:
            self._steer.append(text)

    def hold(self, on):
        """用户开口时先停住还没做的动作；听清是「嗯」之类就继续，是新要求则走 steer。"""
        self._hold_until = time.time() + HOLD_MAX_S if on else 0.0

    def _wait_hold(self):
        while time.time() < self._hold_until and not self._interrupt():
            time.sleep(0.02)

    def _read_controls(self, frame, instruction):
        """画面对应的控件表。没有真实输入设备（单测）或读不到时为空表。"""
        if not self._real_input or not self.cfg.get("read_controls", True):
            return controls.ControlTable()
        raw, seen = controls.reader.read(self.target_hwnd() or 0, frame)
        x, y, w, h = frame.shot.desktop_rect()
        table = controls.pick(raw, (x, y, x + w, y + h), instruction)
        if seen is not None:                    # 稍早读的：只留位置上画面没变的
            table = controls.ControlTable(i for i in table.items
                                          if same_around(seen, frame, *controls.to_shot(i.center, frame.shot)))
        return table

    def _risk_denied(self, cmd, shot):
        """要点的是发送 / 删除 / 付款类按钮、而用户没明说时，由程序强制确认。返回 True = 不许点。"""
        if cmd.name not in ("click", "doubleclick") or cmd.params.get("x") is None:
            return False
        it = self._table.at(*shot.to_desktop(cmd.params["x"], cmd.params["y"]))
        if controls.risk_of(it, self._said) is None:
            return False
        if self._approved:
            self._approved = False
            return False
        self.log("sys", "风险按钮「%s」，请用户确认" % it.name)
        return not (self.confirm_cb is not None and self.confirm_cb("点击「%s」" % it.name))

    def pending_steer(self):
        """run() 返回后仍未处理的追加指令（与收尾撞车时），由调用方接着执行。"""
        out = list(self._steer)
        self._steer.clear()
        return out

    def _interrupt(self):
        """该丢弃当前回复的原因：'stop' / 'steer' / 'user' / None。"""
        if self.stop_event.is_set():
            return "stop"
        if self._steer:
            return "steer"
        m = self._monitor
        if m is not None and (m.last_action > self._obs_ts or time.time() - m.last_move < USER_BUSY_S):
            return "user"
        return None

    def _abort_action(self):
        """动作执行到一半时是否放弃（真人在本命令开始后动了输入设备）。"""
        m = self._monitor
        return self.stop_event.is_set() or (m is not None and m.last_any() > self._cmd_ts)

    def _note_click(self, cmd, shot, frame):
        """记下这次点击：落点、所在窗口、点之前的画面，供下一回合判断它有没有反应。"""
        if cmd.name in ("click", "doubleclick") and cmd.params.get("x") is not None:
            x, y = shot.to_desktop(cmd.params["x"], cmd.params["y"])
            hwnd = user_guard.window_at(x, y, self.own_hwnds()) if self._real_input else 0
            self._clicked = (x, y, hwnd, self._mask(hwnd, frame), frame)

    @staticmethod
    def _mask(hwnd, frame):
        return user_guard.visible_mask(hwnd, frame.shot.desktop_rect(), (90, 160)) if hwnd and frame else None

    def _judge_click(self, frame):
        """回合开始时：上次点击让被点的程序有反应吗？只看它露出来的部分，别的窗口怎么动都不算。"""
        self._spent = None
        if self._clicked is None or frame is None:
            return None
        x, y, hwnd, mask, before = self._clicked
        if hwnd and not user_guard.is_visible(hwnd):
            r = "window"                        # 窗口关掉 / 最小化了
        else:
            r = reaction(before, frame, mask, self._mask(hwnd, frame), (x, y))
        if r == "window":
            self._clicked = None
        else:
            self._spent = (x, y)
        return r

    def _is_blind_repeat(self, cmd, shot):
        """同一处已经点过、窗口没有反应 → 不许再点，防止重复提交 / 把开关又拨回去。"""
        if self._spent is None or cmd.name not in ("click", "doubleclick") or cmd.params.get("x") is None:
            return False
        x, y = shot.to_desktop(cmd.params["x"], cmd.params["y"])
        return abs(x - self._spent[0]) <= 60 and abs(y - self._spent[1]) <= 60

    def _wait_user_idle(self):
        m = self._monitor
        self.log("sys", "你正在操作，已让出控制，停手后继续")
        self.status("你在操作 · 已暂停")
        self._emit("user_takeover", active=True)
        while time.time() - m.last_any() < USER_IDLE_S:
            if self.stop_event.is_set() or self._steer:
                break
            time.sleep(0.05)
        self._emit("user_takeover", active=False)

    # ---------------------------------------------------------------- helpers
    def _emit(self, kind, **payload):
        cb = self._event_cb
        if cb is not None:
            try:
                cb(kind, payload)
            except Exception:
                pass

    def _resolve_system_prompt(self, instruction):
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

    def _realtime_note(self, cycle, max_cycles, frame, frames_sent, instruction, last_results,
                       first_turn, video_stats, mic_info, change=None, updates=(), notices=(), zoomed=False,
                       table=None):
        lines = [build_turn_text(cycle, max_cycles, frame.shot, instruction, last_results, first_turn,
                                 self.target_title())]
        for u in updates:
            lines.append("[user update] " + u)
        if change is not None:
            lines.append("[screen change since previous picture] " +
                         ("none" if not change else "inside (%d,%d)-(%d,%d)" % tuple(change)))
        age_ms = max(0, int((time.time() - frame.ts) * 1000.0))
        vis = "[live video] frame#%d age=%dms" % (frame.seq, age_ms)
        if len(frames_sent) > 1:
            old = frames_sent[0]
            vis += "; %d images attached: image1 = %dms ago, image2 = NOW; emit coordinates for image2" % (
                len(frames_sent), int(round((frame.ts - old.ts) * 1000.0)))
        else:
            vis += "; 1 image attached (NOW)"
        lines.append(vis)
        if zoomed:
            lines.append("[zoomed view] this picture is an enlarged crop; coordinates 0..%d refer to the crop. "
                         "The next picture shows the full screen again." % frame.shot.coord_w)
        if mic_info:
            lines.append("[live audio] " + mic_info)
        if first_turn and self.from_voice:
            lines.append("[speech] the request was spoken and transcribed; a word may be a homophone or a misheard "
                         "English name. Read it as what makes sense with the names on screen")
        if first_turn and self.hint:
            lines.append("[notice] " + self.hint)
        lines.extend("[notice] " + n for n in notices)
        if table:
            lines.append(table.prompt(frame.shot))
        return "\n".join(lines)

    def speculate(self, instruction):
        """提前问：用当前画面发出首轮请求，返回 Prefetch（没有画面时返回 None）。"""
        frame = self._video.latest() if self._video is not None else None
        if frame is None:
            return None

        def build():
            table = self._read_controls(frame, instruction)
            note = self._realtime_note(1, int(self.cfg.get("realtime_max_cycles", 24)), frame, [frame], instruction,
                                       None, True, {}, "", table=table)
            return [{"role": "user", "content": [self._image_block(frame), {"type": "text", "text": note}]}], table
        return Prefetch(self._llm, self._resolve_system_prompt(instruction), build, instruction, frame)

    @staticmethod
    def _image_block(frame):
        return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": frame.shot.data}}

    # ---------------------------------------------------------------- 一回合
    def _cycle(self, llm, ex, messages, shot, cycle, use_stream, guard=None):
        """请求一次模型并执行其命令。stream=False 时整段回复到齐后走同一条逐行执行路径。"""
        state = {"done": False, "done_text": "", "cmds": 0, "exec_ms": 0.0, "first_cmd_ms": None,
                 "halted": False, "interrupt": None, "view": None, "wait_s": 0.0}
        pending_sleep = None
        results, text_lines, text_parts, raws = [], [], [], []
        buf = ""
        shown = 0
        t_call0 = time.perf_counter()

        def halted():
            return state["halted"] or state["interrupt"] is not None

        def should_abort():
            if not halted():
                state["interrupt"] = self._interrupt()
            return halted()

        def handle_line(raw_line):
            nonlocal pending_sleep
            s = strip_markup(raw_line)
            if not s or s in _FENCE_LINES or state["done"]:
                return
            fixed = self._table.resolve(s, shot)
            if fixed is None:
                if not should_abort():
                    state["halted"] = True
                    state["cmds"] += 1
                    results.append("ERR %s - no such control number in the current list" % s)
                return
            cmd = parse_command(fixed)
            if cmd is None:
                if not halted():
                    text_lines.append(s)
                return
            self._wait_hold()
            if should_abort():
                return
            # sleep 先挂起：后面还有命令才真睡；若它是最后一行，改由 wait_settled 等画面（一有反应就继续）
            if pending_sleep is not None:
                held, pending_sleep = pending_sleep, None
                run_command(held)
                if should_abort():
                    return
            if cmd.name == "sleep" and "ms" in cmd.params:
                pending_sleep = cmd
                return
            if cmd.name == "done":
                state["done"] = True
                state["done_text"] = (cmd.params.get("text") or "").strip()
                return
            run_command(cmd)

        def run_command(cmd):
            # 只核对第一个动作：它执行之后画面本来就会变
            if guard is not None and not state["cmds"] and not guard(cmd):
                state["halted"] = True
                results.append("(the screen changed before this reply was used; nothing was done)")
                return
            if self._is_blind_repeat(cmd, shot):
                state["halted"] = True
                self._blocked += 1
                state["cmds"] += 1
                raws.append(cmd.raw)
                results.append("SKIPPED %s - this spot was already clicked successfully. If the request is fulfilled "
                               "answer `done ...`; otherwise do something different" % cmd.raw)
                self.log("sys", "已拦下一次重复点击")
                return
            if self._risk_denied(cmd, shot):
                state["halted"] = True
                state["cmds"] += 1
                results.append("DENIED by the user: %s. Do not do it; finish or ask what they want" % cmd.raw)
                return
            if state["first_cmd_ms"] is None:
                state["first_cmd_ms"] = round((time.perf_counter() - t_call0) * 1000.0, 1)
            self._emit("command", raw=cmd.raw)
            self.status(describe(cmd))
            self._cmd_ts = time.time()
            t0 = time.perf_counter()
            self._note_click(cmd, shot, self._frame)
            out = ex.execute(cmd, shot)
            self._approved = cmd.name == "confirm" and out.ok
            state["exec_ms"] += (time.perf_counter() - t0) * 1000.0
            self.log("cmd", cmd.raw)
            self.log("ok" if out.ok else "err", out.message)
            self._emit("command_result", ok=bool(out.ok), message=out.message)
            # 回执用模型自己的坐标系，不混入桌面像素，避免它学到另一套坐标
            results.append("OK " + cmd.raw if out.ok and cmd.name != "confirm"
                           else ("OK " if out.ok else "ERR ") + out.message)
            raws.append(cmd.raw)
            state["cmds"] += 1
            state["halted"] = out.halt
            state["view"] = out.view or state["view"]

        def on_text(delta):
            nonlocal buf, shown
            text_parts.append(delta)
            buf += delta
            while "\n" in buf:
                ln, buf = buf.split("\n", 1)
                handle_line(ln)
            n = sum(len(p) for p in text_parts)
            if n - shown >= 40:
                shown = n
                self.status("正在规划下一步…")

        try:
            if use_stream:
                hedge = float(self.cfg.get("hedge_after_s", 1.2) or 0)
                if hedge > 0 and isinstance(llm, LLMClient):
                    data = llm.stream_hedged(self._system_prompt, messages, on_text=on_text,
                                             stop_check=should_abort, hedge_after=hedge)
                else:
                    data = llm.stream_complete(self._system_prompt, messages, on_text=on_text,
                                               stop_check=should_abort)
            else:
                data = llm.complete(self._system_prompt, messages)
                elapsed = (time.perf_counter() - t_call0) * 1000.0
                data.setdefault("_ttft_ms", elapsed)
                data.setdefault("_elapsed_ms", elapsed)
                on_text(LLMClient.text_of(data))
        except Exception as e:
            return {"error": "LLM 调用失败: %s" % (e if isinstance(e, LLMError) else repr(e))}

        if buf.strip():
            # 被中止的流最后一行可能只有半截（"click 50" / "text 你"），不能执行
            if data.get("_aborted"):
                buf = ""
            else:
                handle_line(buf)
        if pending_sleep is not None and not halted():
            state["wait_s"] = min(pending_sleep.params["ms"], 15000) / 1000.0
            raws.append(pending_sleep.raw)
            state["cmds"] += 1
        text = "".join(text_parts).strip()
        self._log_usage(data, float(data.get("_elapsed_ms") or 0))
        if not text and not halted() and not data.get("_aborted"):
            return {"error": "模型返回空文本"}
        if text:
            self.log("model", text)
            self._emit("assistant_text", text=text)
        # 只把真正生效的部分写回历史，免得模型以为被跳过的命令也执行了
        history = text
        if halted():
            history = "\n".join(raws) or "(interrupted before acting)"
            if state["view"] is None:
                results.append("(the rest of that reply was skipped)")
        return {"text": text, "history": history, "results": results, "raws": raws,
                "text_lines": text_lines, "ttft_ms": data.get("_ttft_ms"),
                "elapsed_ms": data.get("_elapsed_ms"), **state}

    # ---------------------------------------------------------------- run
    def run(self, instruction):
        cfg = self.cfg
        llm = self._llm or shared_client(cfg)
        if isinstance(llm, LLMClient):
            llm.on_fallback = lambda why: self.log("sys", "主线路暂时不可用，已改走备用线路（%s）" % why)
        own_monitor = False
        if self._monitor is None and self._input is None and cfg.get("user_takeover", True):
            self._monitor = PhysicalInputMonitor(lambda: WindowsInput.last_injected, self.own_hwnds)
            own_monitor = self._monitor.start()
            if not own_monitor:
                self._monitor = None
        inp = self._input or WindowsInput(cursor_speed=cfg.get("cursor_speed", "balanced"),
                                          abort_check=self._abort_action, own_hwnds=self.own_hwnds)
        if isinstance(inp, WindowsInput):
            inp.focus_target = self.focus_target
        ex = Executor(inp, draw_cb=self.overlay_show, stop_check=self.stop_event.is_set,
                      click_delay_ms=cfg.get("click_delay_ms", 60), confirm_cb=self.confirm_cb)
        video = self._video or VideoStream(
            monitor=cfg.get("monitor", 1), fps=float(cfg.get("stream_fps", 10)),
            width=int(cfg.get("stream_width", 1600)),
            quality=int(cfg.get("stream_jpeg_quality", 80)), coord_space=COORD_SPACE)
        own_video = self._video is None
        if own_video:
            video.start()
        sys_audio = self._sys_audio
        own_sys = False
        if sys_audio is None and cfg.get("send_system_audio", False):
            sys_audio = LoopbackAudioStream(device=(cfg.get("system_audio_device") or None))
            own_sys = True
            try:
                if not sys_audio.start():
                    sys_audio = None
            except Exception:
                sys_audio = None
        self._system_prompt = self._resolve_system_prompt(instruction)
        self._said = instruction
        max_cycles = max(1, int(cfg.get("realtime_max_cycles", 24)))
        per_turn = max(1, min(2, int(cfg.get("stream_frames_per_turn", 1))))
        keep_images = max(1, int(cfg.get("keep_images", 2)))
        use_stream = bool(cfg.get("stream", True))
        settle = max(0.0, float(cfg.get("action_settle_ms", 200)) / 1000.0)
        messages = []
        last_results = None
        updates, notices = [], []   # 用户追加指令（全程有效）/ 仅本回合的提示
        prev_full = None            # 上一回合看到的整屏帧
        view = None                 # zoom 请求的区域
        stall, last_raws = 0, None
        garbled = 0                 # 回复格式错乱的次数
        wait_s = 0.0                # 模型要求的额外等待上限
        acted_ts = None             # 上一回合动作完成的时刻
        final_text = ""
        cycles_done = 0
        is_done = False
        viewport_sent = None
        metrics = {"cycles": []}
        t_task0 = time.perf_counter()
        self._emit("state_snapshot", status="started", monitor=cfg.get("monitor", 1),
                   stream_fps=float(cfg.get("stream_fps", 10)),
                   stream_width=int(cfg.get("stream_width", 1600)))
        self._emit("user_text", text=instruction)
        try:
            first = video.wait_first(timeout=4.0) if hasattr(video, "wait_first") else video.latest()
            if first is None:
                self.log("err", "视频流无帧（采集失败）")
                self._emit("finish", ok=False, final_text="", steps=0, done=False)
                return {"ok": False, "final_text": "", "steps": 0, "done": False, "rt": metrics}
            last_seq_sent = None
            for cycle in range(1, max_cycles + 1):
                if self.stop_event.is_set():
                    self.log("sys", "已停止（用户急停）")
                    break
                cycles_done = cycle
                if self._interrupt() == "user" and self._monitor.last_any() > time.time() - USER_IDLE_S:
                    self._wait_user_idle()
                    if self.stop_event.is_set():
                        self.log("sys", "已停止（用户急停）")
                        break
                    acted_ts = time.time()
                    notices.append("the user just used the mouse/keyboard; the screen may differ from what you expect")
                while self._steer:
                    u = self._steer.popleft()
                    updates.append(u)
                    self._hold_until = 0.0
                    self._said += "\n" + u
                    self._emit("user_text", text=u, source="steer")
                if view is not None and hasattr(video, "crop_frame"):
                    cur = video.crop_frame(view) or video.latest()
                elif acted_ts is not None and hasattr(video, "wait_settled"):
                    self.status("等画面稳定…")
                    cur = video.wait_settled(acted_ts, baseline=prev_full,
                                              nochange_timeout=max(0.9, wait_s),
                                              timeout=max(1.5, wait_s + 0.5)) or video.latest() or first
                else:
                    cur = video.latest() or first
                    if last_seq_sent is not None and cur.seq <= last_seq_sent and hasattr(video, "wait_newer"):
                        cur = video.wait_newer(last_seq_sent, timeout=0.8) or video.latest() or cur
                zoomed, view = view is not None, None
                self._obs_ts = cur.ts
                self._frame = prev_full if zoomed else cur      # 点击前的整屏画面
                change = None if zoomed else change_between(prev_full, cur)
                effect = self._judge_click(cur if not zoomed else video.latest())
                if effect in ("none", "local"):
                    notices.append("your last click WAS delivered%s. Many buttons show no reaction. If that click is what "
                                   "the user asked for, reply `done ...` now; never click the same spot again" % (
                                       "" if effect == "none" else " and only the control itself changed"))
                if change == () and last_raws:
                    stall += 1
                    if stall >= STALL_LIMIT:
                        final_text = "同样的操作连续 %d 次都没有让屏幕变化，已停下，请换个说法或手动处理这一步" % stall
                        self.log("err", final_text)
                        break
                elif change:
                    stall = 0
                if not zoomed:
                    prev_full = cur
                rect = cur.shot.desktop_rect()
                if rect != viewport_sent and not zoomed:
                    viewport_sent = rect
                    if self.viewport_cb is not None:
                        try:
                            self.viewport_cb(rect)
                        except Exception:
                            pass
                # 组帧：NOW + 可选 ~0.3s 前旧帧（时间上下文/微视频）
                frames_sent = [cur]
                if per_turn >= 2 and not zoomed and hasattr(video, "recent"):
                    try:
                        prevs = [f for f in video.recent(16) if f.seq < cur.seq]
                        if prevs:
                            target_ts = cur.ts - 0.30
                            old = min(prevs, key=lambda f: abs(f.ts - target_ts))
                            if cur.ts - old.ts >= 0.05:
                                frames_sent = [old, cur]
                    except Exception:
                        frames_sent = [cur]
                # 实时音频：成句 → 打断口令 / 语音输入事件；状态写进观察文本
                mic_info = ""
                if self._mic is not None:
                    utts = []
                    try:
                        while True:
                            u = self._mic.pop_utterance()
                            if not u:
                                break
                            utts.append(u[1])
                    except Exception:
                        utts = []
                    for ut in utts:
                        self.log("sys", "语音流: %s" % ut)
                        self._emit("user_text", text=ut, source="voice")
                        norm = ut.strip("。！!？?，,. ~").lower()
                        if norm in _STOP_WORDS:
                            self.stop_event.set()
                            self.log("sys", "语音口令「%s」→ 急停" % ut)
                            break
                    if self.stop_event.is_set():
                        break
                    try:
                        mic_info = "speaking=%s level=%.2f partial=%s" % (
                            "yes" if self._mic.speaking() else "no", float(self._mic.level),
                            repr(self._mic.partial or "")[:60])
                        if utts:
                            mic_info += " said=%r" % (utts[-1][:60],)
                    except Exception:
                        mic_info = ""
                if sys_audio is not None and getattr(sys_audio, "alive", False):
                    try:
                        extra = "system_level=%.2f system_speaking=%s" % (
                            float(sys_audio.level), "yes" if sys_audio.speaking() else "no")
                        mic_info = (mic_info + " " + extra) if mic_info else extra
                    except Exception:
                        pass
                self._table = controls.ControlTable() if zoomed else self._read_controls(cur, instruction)
                vstats = video.stats() if hasattr(video, "stats") else {}
                note = self._realtime_note(cycle, max_cycles, cur, frames_sent, instruction,
                                           last_results, cycle == 1, vstats, mic_info,
                                           change, updates, notices, zoomed, self._table)
                notices = []
                content = []
                for f in frames_sent:
                    content.append(self._image_block(f))
                content.append({"type": "text", "text": note})
                messages.append({"role": "user", "content": content})
                prune_images(messages, keep=keep_images)
                self._emit("observation", cycle=cycle, frame_seq=cur.seq, motion=float(cur.motion or 0.0),
                           bbox=cur.bbox, frames=[f.seq for f in frames_sent],
                           age_ms=round((time.time() - cur.ts) * 1000.0, 1))
                for f in frames_sent:
                    self._emit("image_header", seq=f.seq, bytes=f.shot.jpeg_bytes,
                               w=f.shot.picture_w, h=f.shot.picture_h)
                send_age_ms = round((time.time() - cur.ts) * 1000.0, 1)
                self.status("正在看屏幕…")
                t_cyc0 = time.perf_counter()
                pre, self.prefetch = self.prefetch, None
                source, guard = llm, None
                if pre is not None:
                    if cycle == 1 and use_stream and not updates and pre.usable(instruction, cur):
                        now_frame = cur
                        source, cur = pre, pre.frame        # 坐标以它看到的那张图为准
                        self._table = pre.table
                        guard = lambda cmd, p=pre, f=now_frame: p.still_valid(cmd, f)
                        self._emit("prefetch_hit", age_ms=round((time.time() - pre.t0) * 1000.0))
                    else:
                        pre.cancel()
                outcome = self._cycle(source, ex, messages, cur.shot, cycle, use_stream, guard)
                acted_ts = time.time()
                cycle_ms = (time.perf_counter() - t_cyc0) * 1000.0
                metrics["cycles"].append({
                    "cycle": cycle, "frame": cur.seq,
                    "age_ms": send_age_ms,
                    "ttft_ms": outcome.get("ttft_ms"),
                    "elapsed_ms": outcome.get("elapsed_ms"),
                    "exec_ms": round(float(outcome.get("exec_ms") or 0.0), 1),
                    "first_cmd_ms": outcome.get("first_cmd_ms"),
                    "cycle_ms": round(cycle_ms, 1),
                    "cmds": outcome.get("cmds", 0),
                })
                if outcome.get("error"):
                    self.log("err", outcome["error"])
                    final_text = "LLM 调用失败" if "LLM" in outcome["error"] else ""
                    break
                messages.append({"role": "assistant", "content": outcome["history"]})
                why = outcome["interrupt"]
                if why == "stop" or self.stop_event.is_set():
                    self.log("sys", "已停止（用户急停）")
                    break
                last_results = outcome["results"]
                last_seq_sent = cur.seq
                if self._blocked >= 2:
                    final_text = "已经点过了，但界面没有出现变化，请看一下是否已生效"
                    is_done = True
                    break
                if outcome["halted"] or why:
                    # 打断 / 失败 / 等确认：松开所有按键，带着回执重新观察
                    inp.release_all()
                    if why == "steer":
                        self.status("收到新指令 · 重新规划…")
                elif (outcome["done"] and outcome["cmds"] and cycle < max_cycles
                      and _MULTI_STEP.search(" ".join([instruction] + updates))):
                    # DeepSeek 会在点完第一步时就宣布完成（实测约 2/10，提示词管不住）：看一眼结果再说
                    notices.append("you announced done together with an action, before seeing its result. Check this "
                                   "picture: if every step is really finished reply `done <answer>`, else continue")
                elif not outcome["done"] and not outcome["cmds"] and has_markup(outcome["text"]) and garbled < 3:
                    garbled += 1            # 全是内部标记、没有一条能执行的命令：让它按格式重答，不能当成回答
                    notices.append("your last reply used tool-call markup and nothing was executed. Reply with plain "
                                   "command lines only, e.g. `click 500,300`")
                elif outcome["done"] or not outcome["cmds"]:
                    if self._steer:         # 收尾瞬间用户又补了一句：继续做，不结束
                        continue
                    is_done = outcome["done"]
                    final_text = (outcome["done_text"] or "\n".join(outcome["text_lines"]).strip()
                                  or "\n".join(filter(None, map(strip_markup, outcome["text"].splitlines()))))
                    break
                view = outcome["view"]
                wait_s = outcome["wait_s"]
                raws = outcome["raws"]
                if raws != last_raws:
                    stall = 0
                last_raws = raws
                if settle > 0 and view is None:
                    self._sleep(settle)
            else:
                self.log("sys", "已达最大回合数 %d，自动结束" % max_cycles)

            if self.stop_event.is_set() and not final_text:
                final_text = "（已停止）"
            cs = metrics["cycles"]

            def _avg(key):
                vals = [c[key] for c in cs if isinstance(c.get(key), (int, float))]
                return (sum(vals) / len(vals)) if vals else 0.0

            vst = video.stats() if hasattr(video, "stats") else {}
            metrics.update({
                "task_ms": round((time.perf_counter() - t_task0) * 1000.0, 1),
                "frames": int(vst.get("frames", 0)),
                "fps": float(vst.get("fps", 0.0) or 0.0),
                "avg_capture_age_ms": round(_avg("age_ms"), 1),
                "avg_ttft_ms": round(_avg("ttft_ms"), 1),
                "avg_cycle_ms": round(_avg("cycle_ms"), 1),
                "avg_exec_ms": round(_avg("exec_ms"), 1),
                "avg_first_cmd_ms": round(_avg("first_cmd_ms"), 1),
            })
            self.log("sys", "[rt] 实时流: frames=%s fps=%s cycles=%d avg_ttft=%.2fs avg_cycle=%.2fs "
                           "avg_first_cmd=%.0fms avg_capture_age=%.0fms total=%.2fs" % (
                               metrics["frames"], metrics["fps"], len(cs),
                               metrics["avg_ttft_ms"] / 1000.0, metrics["avg_cycle_ms"] / 1000.0,
                               metrics["avg_first_cmd_ms"],
                               metrics["avg_capture_age_ms"], metrics["task_ms"] / 1000.0))
            result = {"ok": True, "final_text": final_text, "steps": cycles_done, "done": is_done,
                      "rt": metrics}
            self._emit("finish", ok=True, final_text=final_text, steps=cycles_done, done=is_done)
            return result
        finally:
            if own_monitor:
                self._monitor.stop()
            try:
                inp.release_all()
            except Exception:
                pass
            if own_video:
                try:
                    video.stop()
                except Exception:
                    pass
            if own_sys and sys_audio is not None:
                try:
                    sys_audio.stop()
                except Exception:
                    pass
