# -*- coding: utf-8 -*-
"""Skydive 风格逐行命令 DSL：解析 + 执行（模型坐标 -> desktop px）。

支持的命令（行首单词，大小写不敏感；非命令的行视为给用户的文字）：
  move X,Y / moveX,Y / move+X,+Y        click [left|right|middle] X,Y
  doubleclick X,Y                        drag X1,Y1 X2,Y2 [X3,Y3 ...]
  scroll N                               press KEY
  hotkey COMBO                           text <literal>
  sleep MS                               hold KEY|left|right|middle
  release [KEY]                          zoom X1,Y1,X2,Y2
  done                                    label X,Y : TEXT
  box X1,Y1,X2,Y2                         circle CX,CY,R
  line X1,Y1,X2,Y2                        confirm <message>

一条回复里某条命令失败 / 被打断 / 需要用户确认 / 请求放大时 Outcome.halt=True：
调用方必须丢弃该回复剩余的命令，重新观察屏幕后再决定。
"""
import re
import time
from dataclasses import dataclass, field

from input_win import InputInterrupted, key_name_to_vk

_NUM_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")
# DeepSeek 偶尔把工具调用的内部标记漏进正文（如 "scroll 40</｜DSML｜ parameter>"）
_DSML_RE = re.compile(r"</?\s*[｜|]+\s*DSML\s*[｜|]+[^>\n]*>?")
# 用户说中文时 DeepSeek 偶尔把命令词也写成中文（实测 "点击 498,630"）。只认「动词 + 坐标 / 数字」，避免误伤叙述句
_NUM2 = r"\(?\s*[+-]?\d+(?:\.\d+)?\s*[,，]\s*[+-]?\d+(?:\.\d+)?\s*\)?"
_CN_CMDS = [(re.compile("^(?:%s)[\\s:：]*(?=%s)" % (w, t)), en) for w, t, en in (
    ("右键点击|右键单击|右击", _NUM2, "click right "), ("双击", _NUM2, "doubleclick "),
    ("点击|单击|左键点击|左键单击", _NUM2, "click "), ("移动到|移动", _NUM2, "move "),
    ("拖拽|拖动", _NUM2 + r"\s*(?:到|→|->)?\s*" + _NUM2, "drag "), ("放大", _NUM2 + r"\s*[,，]", "zoom "),
    ("滚动", r"[+-]?\d+\s*$", "scroll "))]
_CMD_WORDS = {
    "move", "click", "doubleclick", "double-click", "dblclick", "drag",
    "scroll", "press", "hotkey", "text", "sleep", "release", "done", "finish",
    "label", "box", "rect", "circle", "line", "confirm",
    "hold", "zoom",
}


@dataclass
class Command:
    name: str
    args: list = field(default_factory=list)
    raw: str = ""
    params: dict = field(default_factory=dict)


@dataclass
class Outcome:
    ok: bool
    message: str
    done: bool = False
    draw: list = field(default_factory=list)
    halt: bool = False      # 丢弃本回复剩余命令
    view: tuple = None      # zoom 请求的桌面矩形 (x1, y1, x2, y2)


def _nums(s):
    return [float(x) if ("." in x) else int(x) for x in _NUM_RE.findall(s)]


# 有时整条命令被塞进工具调用标记：<｜｜DSML｜｜ invoke name="move 460,500</｜｜DSML｜｜ parameter>
_DSML_INVOKE = re.compile(r"<\s*[｜|]+\s*DSML\s*[｜|]+\s*(?:invoke|parameter)\s+name=\"?([^\"<>\n]*)\"?[^<>\n]*>?")


def has_markup(text):
    return "DSML" in str(text)


def strip_markup(line):
    """去掉 DeepSeek 漏出的内部标记；命令写在标记属性里时把它取出来。"""
    if "DSML" not in line:
        return line.strip()
    m = _DSML_INVOKE.search(line)
    if m:
        inner = m.group(1).strip()
        # 只有带参数的才算命令：光秃秃的 name="click" 若当真，会在当前指针处乱点
        if " " in inner and inner.split()[0].lower() in _CMD_WORDS:
            return inner
        line = _DSML_INVOKE.sub("", line)
        rest = _DSML_RE.sub("", line).strip()
        return rest if " " in rest and rest.split()[0].lower() in _CMD_WORDS else ""
    return _DSML_RE.sub("", line).strip()


def _strip_decoration(line):
    s = strip_markup(line)
    if not s:
        return ""
    if s in ("```", "```text", "```bash"):
        return ""
    # 去掉列表符号 / 整体反引号
    if s[:2] in ("- ", "* ") or s[:1] == "•":
        s = s[2:].strip() if s[:2] in ("- ", "* ") else s[1:].strip()
    if len(s) >= 2 and s[0] == "`" and s[-1] == "`":
        s = s.strip("`").strip()
    for rx, en in _CN_CMDS:
        if rx.match(s):
            return rx.sub(en, s, count=1).replace("，", ",")
    return s


def parse_command(line):
    """返回 Command，或 None（不是命令、当文本处理）。"""
    s = _strip_decoration(line)
    if not s:
        return None
    low = s.lower()
    first = re.split(r"[\s]+", low, maxsplit=1)[0].rstrip(":：.,;")

    # ---------- move X,Y  /  moveX,Y  /  move+X,-Y ----------
    m = re.match(r"^move\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)$", low)
    if m:
        xs, ys = m.group(1), m.group(2)
        rel = xs.startswith(("+", "-")) or ys.startswith(("+", "-"))
        return Command("move", [xs, ys], s, {"x": float(xs), "y": float(ys), "relative": rel})

    if first not in _CMD_WORDS:
        return None

    if first in ("click",):
        rest = s[len(first):].strip()
        btn = "left"
        rl = rest.lower()
        for b in ("right", "middle", "left"):
            if re.search(r"\b%s\b" % b, rl):
                btn = b
                break
        if re.match(r"[^\W\d_]", re.sub(r"^(right|middle|left)\b\s*", "", rl)):
            return None          # "Click the button." 这类叙述句，不能当成原地点击
        nums = _nums(rest)
        if len(nums) >= 2:
            return Command("click", [str(nums[0]), str(nums[1])], s, {"x": nums[0], "y": nums[1], "button": btn})
        if len(nums) == 0:
            return Command("click", [], s, {"x": None, "y": None, "button": btn})
        return Command("click", [str(nums[0])], s, {"error": "click 需要 X,Y 两个坐标"})

    if first in ("doubleclick", "double-click", "dblclick"):
        rest = s[len(re.split(r"\s+", s, maxsplit=1)[0]):]
        nums = _nums(rest)
        if len(nums) >= 2:
            return Command("doubleclick", [str(nums[0]), str(nums[1])], s, {"x": nums[0], "y": nums[1]})
        return Command("doubleclick", [], s, {"error": "doubleclick 需要 X,Y 两个坐标"})

    if first == "drag":
        nums = _nums(s)
        if len(nums) >= 4:
            pts = list(zip(nums[0::2], nums[1::2]))
            return Command("drag", [str(n) for n in nums], s,
                           {"x1": nums[0], "y1": nums[1], "x2": pts[-1][0], "y2": pts[-1][1],
                            "via": pts[1:-1]})
        return Command("drag", [], s, {"error": "drag 需要 4 个坐标 X1,Y1 X2,Y2"})

    if first == "scroll":
        nums = _nums(s)
        if len(nums) >= 1:
            return Command("scroll", [str(n) for n in nums[:2]], s,
                           {"dy": nums[0], "dx": nums[1] if len(nums) > 1 else 0})
        return Command("scroll", [], s, {"error": "scroll 需要 N"})

    if first == "press":
        rest = s.split(None, 1)[1].strip() if len(s.split(None, 1)) > 1 else ""
        key = rest.split()[0].strip("`") if rest else ""
        return Command("press", [key], s, {"key": key})

    if first == "hotkey":
        rest = s.split(None, 1)[1].strip() if len(s.split(None, 1)) > 1 else ""
        combo = rest.replace("`", "").strip()
        return Command("hotkey", [combo], s, {"combo": combo})

    if first == "text":
        m = re.match(r"^text\s+(.*)$", s, re.IGNORECASE | re.DOTALL)
        if m:
            return Command("text", [m.group(1)], s, {"text": m.group(1)})
        return Command("text", [], s, {"error": "text 需要字面文本"})

    if first == "sleep":
        nums = _nums(s)
        if nums:
            return Command("sleep", [str(nums[0])], s, {"ms": max(0, int(nums[0]))})
        return Command("sleep", [], s, {"error": "sleep 需要毫秒数"})

    if first == "release":
        key = s.split(None, 1)[1].strip().lower() if len(s.split(None, 1)) > 1 else ""
        return Command("release", [key] if key else [], s, {"key": key})

    if first == "hold":
        key = s.split(None, 1)[1].strip().lower() if len(s.split(None, 1)) > 1 else ""
        return Command("hold", [key], s, {"key": key} if key else {"error": "hold 需要按键名"})

    if first == "zoom":
        nums = _nums(s)
        if len(nums) >= 4:
            return Command("zoom", [str(n) for n in nums[:4]], s,
                           {"x1": nums[0], "y1": nums[1], "x2": nums[2], "y2": nums[3]})
        return Command("zoom", [], s, {"error": "zoom 需要 X1,Y1,X2,Y2"})

    if first in ("done", "finish"):
        rest = s.split(None, 1)[1].strip() if len(s.split(None, 1)) > 1 else ""
        return Command("done", [rest], s, {"text": rest})

    if first == "label":
        m = re.match(r"^label\s+([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*[:：]\s*(.+)$", s,
                     re.IGNORECASE | re.DOTALL)
        if m:
            return Command("label", [m.group(1), m.group(2), m.group(3)], s,
                           {"x": float(m.group(1)), "y": float(m.group(2)), "text": m.group(3).strip()})
        return Command("label", [], s, {"error": "label 语法: label X,Y : TEXT"})

    if first in ("box", "rect"):
        nums = _nums(s)
        if len(nums) >= 4:
            return Command("box", [str(n) for n in nums[:4]], s,
                           {"x1": nums[0], "y1": nums[1], "x2": nums[2], "y2": nums[3]})
        return Command("box", [], s, {"error": "box 需要 X1,Y1,X2,Y2"})

    if first == "circle":
        nums = _nums(s)
        if len(nums) >= 3:
            return Command("circle", [str(n) for n in nums[:3]], s, {"cx": nums[0], "cy": nums[1], "r": nums[2]})
        return Command("circle", [], s, {"error": "circle 需要 CX,CY,R"})

    if first == "line":
        nums = _nums(s)
        if len(nums) >= 4:
            return Command("line", [str(n) for n in nums[:4]], s,
                           {"x1": nums[0], "y1": nums[1], "x2": nums[2], "y2": nums[3]})
        return Command("line", [], s, {"error": "line 需要 X1,Y1,X2,Y2"})

    if first == "confirm":
        rest = s.split(None, 1)[1].strip() if len(s.split(None, 1)) > 1 else ""
        rest = rest.lstrip(":： ").strip("`").strip()
        return Command("confirm", [rest], s, {"text": rest or "确认执行该操作？"})

    return None


def parse_response(text):
    """把模型回复拆成 (commands, texts)。"""
    cmds, texts = [], []
    for raw in str(text or "").splitlines():
        ln = strip_markup(raw)
        if not ln or ln in ("```", "```text", "```bash"):
            continue
        c = parse_command(ln)
        if c is not None:
            cmds.append(c)
        else:
            texts.append(ln)
    return cmds, texts


_BTN_CN = {"left": "点击", "right": "右键点击", "middle": "中键点击"}
_NAME_CN = {"move": "移动指针", "doubleclick": "双击", "drag": "拖拽", "release": "松开按键",
            "done": "完成", "label": "标注文字", "box": "框出位置", "circle": "圈出位置",
            "line": "画线", "zoom": "放大查看局部", "sleep": "等待"}


def describe(cmd):
    """命令 → 给用户看的一句中文。"""
    p, n = cmd.params, cmd.name
    if n == "click":
        return _BTN_CN.get(p.get("button"), "点击")
    if n == "text":
        t = p.get("text") or ""
        return "输入「%s」" % (t if len(t) <= 40 else t[:40] + "…")
    if n == "press":
        return "按下 %s" % str(p.get("key", "")).capitalize()
    if n == "hotkey":
        return "快捷键 %s" % "+".join(k.strip().capitalize() for k in str(p.get("combo", "")).split("+"))
    if n == "scroll":
        return "向上滚动" if (p.get("dy") or 0) < 0 else "向下滚动"
    if n in ("hold", "release") and p.get("key"):
        return ("按住 %s" if n == "hold" else "松开 %s") % p["key"].capitalize()
    if n == "confirm":
        return "请你确认：%s" % (p.get("text") or "")
    return _NAME_CN.get(n, cmd.raw)


class Executor:
    """把 Command 打到真实桌面。"""

    def __init__(self, inp, draw_cb=None, stop_check=None, click_delay_ms=60, confirm_cb=None):
        self.inp = inp
        self.draw_cb = draw_cb          # draw_cb(list_of_items) 画到 overlay（desktop 坐标）
        self.stop_check = stop_check or (lambda: False)
        self.click_delay_ms = click_delay_ms
        self.confirm_cb = confirm_cb    # confirm_cb(text) -> bool；没有 UI 时为 None（按拒绝处理）

    def _delay(self):
        time.sleep(max(0, self.click_delay_ms) / 1000.0)

    def execute(self, cmd, shot):
        """执行一条命令；任何执行异常都收成 Outcome(False)，不打断 agent 循环。"""
        try:
            out = self._execute(cmd, shot)
        except InputInterrupted:
            return Outcome(False, "%s 被打断，未完成" % cmd.name, halt=True)
        except Exception as e:
            return Outcome(False, "%s 执行异常: %r" % (cmd.name, e), halt=True)
        # 失败后，后面的命令多半建立在它成功的前提上；confirm 期间屏幕可能已变，也要重新观察
        if not out.ok or cmd.name == "confirm":
            out.halt = True
        return out

    @staticmethod
    def _out_of_range(cmd, shot):
        """归一化坐标模式下，越界坐标说明模型看错了坐标系：拒绝执行，而不是夹到屏幕边缘乱点。"""
        lim = getattr(shot, "coord_space", 0) or 0
        if not lim or cmd.params.get("relative"):
            return None
        vals = [cmd.params[k] for k in ("x", "y", "x1", "y1", "x2", "y2", "cx", "cy")
                if cmd.params.get(k) is not None]
        vals += [v for pt in cmd.params.get("via") or () for v in pt]
        if any(v < 0 or v > lim for v in vals):
            return Outcome(False, "%s 坐标超出 0..%d，未执行" % (cmd.raw, lim))
        return None

    def _execute(self, cmd, shot):
        p = cmd.params
        if "error" in p:
            return Outcome(False, "参数错误: %s" % p["error"])
        bad = self._out_of_range(cmd, shot)
        if bad is not None:
            return bad
        name = cmd.name

        if name == "move":
            if p.get("relative"):
                cx, cy = self.inp.cursor_pos()
                self.inp.move_to(cx + p["x"] * shot.scale_x, cy + p["y"] * shot.scale_y)
            else:
                x, y = shot.to_desktop(p["x"], p["y"])
                self.inp.move_to(x, y)
            return Outcome(True, "move %s,%s → desktop %s" % (p["x"], p["y"], self._fmt_desktop(p, shot)))

        if name == "click":
            if p.get("x") is None:
                self.inp.click(None, None, p.get("button", "left"))
                return Outcome(True, "click %s (当前指针位置)" % p.get("button"))
            x, y = shot.to_desktop(p["x"], p["y"])
            self.inp.click(x, y, p.get("button", "left"))
            self._delay()
            return Outcome(True, "click %s %s,%s → desktop (%.0f,%.0f)" % (p.get("button"), p["x"], p["y"], x, y))

        if name == "doubleclick":
            x, y = shot.to_desktop(p["x"], p["y"])
            self.inp.click(x, y, "left", count=2)
            self._delay()
            return Outcome(True, "doubleclick %s,%s → desktop (%.0f,%.0f)" % (p["x"], p["y"], x, y))

        if name == "drag":
            x1, y1 = shot.to_desktop(p["x1"], p["y1"])
            x2, y2 = shot.to_desktop(p["x2"], p["y2"])
            via = [shot.to_desktop(*pt) for pt in p.get("via") or ()]
            if via:
                self.inp.drag(x1, y1, x2, y2, via=via)
            else:
                self.inp.drag(x1, y1, x2, y2)
            self._delay()
            return Outcome(True, "drag %s,%s → %s,%s (desktop 换算后)" % (p["x1"], p["y1"], p["x2"], p["y2"]))

        if name == "scroll":
            self.inp.scroll(p.get("dy", 0), p.get("dx", 0))
            self._delay()
            return Outcome(True, "scroll dy=%s dx=%s" % (p.get("dy"), p.get("dx")))

        if name == "press":
            key = p.get("key", "")
            if not key:
                return Outcome(False, "press 缺少按键名")
            self.inp.press(key)
            self._delay()
            return Outcome(True, "press %s" % key)

        if name == "hotkey":
            combo = p.get("combo", "")
            if not combo:
                return Outcome(False, "hotkey 缺少组合键")
            self.inp.hotkey(combo)
            self._delay()
            return Outcome(True, "hotkey %s" % combo)

        if name == "text":
            txt = p.get("text", "")
            self.inp.type_text(txt)
            self._delay()
            return Outcome(True, "text %r (%d chars)" % (txt[:40], len(txt)))

        if name == "sleep":
            ms = min(int(p.get("ms", 500)), 15000)
            # 分段睡，便于急停
            t0 = time.time()
            while (time.time() - t0) * 1000 < ms:
                if self.stop_check():
                    break
                time.sleep(min(0.05, ms / 1000.0))
            return Outcome(True, "sleep %d ms" % ms)

        if name == "zoom":
            x1, y1 = shot.to_desktop(p["x1"], p["y1"])
            x2, y2 = shot.to_desktop(p["x2"], p["y2"])
            return Outcome(True, "zoom（下一张图是该区域的放大图）", halt=True, view=(x1, y1, x2, y2))

        if name in ("hold", "release") and p.get("key"):
            key, down = p["key"], name == "hold"
            if key in ("left", "right", "middle"):
                (self.inp.button_down if down else self.inp.button_up)(key)
            else:
                vk = key_name_to_vk(key)
                (self.inp.key_down if down else self.inp.key_up)(vk)
            return Outcome(True, "%s %s" % (name, key))

        if name == "release":
            self.inp.release_all()
            return Outcome(True, "release（清空持有的键/鼠标）")

        if name == "done":
            return Outcome(True, "done", done=True)

        if name == "confirm":
            text = p.get("text") or "确认执行该操作？"
            if self.confirm_cb is None:
                return Outcome(False, "confirm 需要 UI 弹窗确认；当前无确认回调，按拒绝处理: %s" % text)
            try:
                allowed = bool(self.confirm_cb(text))
            except Exception as e:
                return Outcome(False, "confirm 回调出错: %r" % (e,))
            if self.stop_check():
                return Outcome(False, "confirm 被急停中断: %s" % text)
            if allowed:
                return Outcome(True, "confirm 用户允许: %s" % text)
            return Outcome(False, "confirm 用户拒绝: %s" % text)

        if name in ("label", "box", "circle", "line"):
            item = self._to_draw_item(cmd, shot)
            if self.draw_cb:
                try:
                    self.draw_cb([item])
                except Exception:
                    pass
            return Outcome(True, "标注 %s" % name, draw=[item])

        return Outcome(False, "未知命令: %s" % cmd.raw)

    @staticmethod
    def _fmt_desktop(p, shot):
        x, y = shot.to_desktop(p["x"], p["y"])
        return "(%.0f,%.0f)" % (x, y)

    @staticmethod
    def _to_draw_item(cmd, shot):
        p = cmd.params
        name = cmd.name
        if name == "label":
            x, y = shot.to_desktop(p["x"], p["y"])
            return {"kind": "label", "x": x, "y": y, "text": p["text"]}
        if name == "box":
            x1, y1 = shot.to_desktop(p["x1"], p["y1"])
            x2, y2 = shot.to_desktop(p["x2"], p["y2"])
            return {"kind": "box", "x1": x1, "y1": y1, "x2": x2, "y2": y2}
        if name == "circle":
            cx, cy = shot.to_desktop(p["cx"], p["cy"])
            return {"kind": "circle", "cx": cx, "cy": cy, "r": p["r"] * shot.scale_x}
        if name == "line":
            x1, y1 = shot.to_desktop(p["x1"], p["y1"])
            x2, y2 = shot.to_desktop(p["x2"], p["y2"])
            return {"kind": "line", "x1": x1, "y1": y1, "x2": x2, "y2": y2}
        return {"kind": "none"}
