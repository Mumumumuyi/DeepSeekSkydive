# -*- coding: utf-8 -*-
"""读取前台窗口里真实的按钮 / 输入框 / 链接（Windows UI Automation，只读）。

给模型一张带编号的控件表，它可以直接回 `click #12`，不用从图里猜坐标；程序也据此知道
「这一下会点在什么上」，用来做风险确认。读不到（自绘界面、游戏）时返回空表，照旧看图。
"""
import ctypes
import re
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass

import user_guard

MAX_ITEMS = 90
_ROLES = {50000: "button", 50002: "checkbox", 50003: "combo", 50004: "input", 50005: "link", 50007: "item",
          50011: "menu", 50013: "radio", 50015: "slider", 50019: "tab", 50024: "item", 50029: "item", 50031: "button"}
_REF = re.compile(r"#(\d{1,3})\b")

# 点下去收不回来的按钮。user=用户自己说了这件事就不必再问；付款无论如何都问
_RISK = (
    ("send", re.compile(r"发送|发布|发表|发出|提交|群发|\b(?:send|post|publish|submit|tweet)\b", re.I)),
    ("delete", re.compile(r"删除|清空|抹掉|格式化|移除|\b(?:delete|erase|format|wipe|remove)\b", re.I)),
    ("remove", re.compile(r"卸载|注销账|解散|退群|\buninstall\b", re.I)),
    ("pay", re.compile(r"付款|支付|购买|下单|转账|充值|结算|提现|\b(?:pay|purchase|buy|checkout|place order|transfer)\b", re.I)),
)
_NEG = r"(?:不要|不用|不必|不许|别|先不|勿|don'?t|do not|without)[^，。,.；;]{0,8}"


@dataclass
class Item:
    id: int
    role: str
    name: str
    rect: tuple         # 桌面像素 (left, top, right, bottom)

    @property
    def center(self):
        return (self.rect[0] + self.rect[2]) / 2.0, (self.rect[1] + self.rect[3]) / 2.0


class ControlTable:
    def __init__(self, items=()):
        self.items = list(items)
        self._by_id = {i.id: i for i in self.items}

    def __bool__(self):
        return bool(self.items)

    def resolve(self, line, shot):
        """把命令里的 #N 换成坐标；编号不存在返回 None。"""
        if "#" not in line or not re.match(r"\s*(?:click|doubleclick|move|drag)\b", line, re.I):
            return line
        bad = False

        def sub(m):
            nonlocal bad
            it = self._by_id.get(int(m.group(1)))
            if it is None:
                bad = True
                return m.group(0)
            x, y = to_shot(it.center, shot)
            return "%d,%d" % (x, y)
        out = _REF.sub(sub, line)
        return None if bad else out

    def at(self, x, y):
        """桌面坐标处最小的控件。"""
        hit = [i for i in self.items if i.rect[0] <= x < i.rect[2] and i.rect[1] <= y < i.rect[3]]
        return min(hit, key=lambda i: (i.rect[2] - i.rect[0]) * (i.rect[3] - i.rect[1])) if hit else None

    def prompt(self, shot):
        rows = []
        for i in self.items:
            x, y = to_shot(i.center, shot)
            rows.append('#%d %s "%s" %d,%d' % (i.id, i.role, i.name, x, y))
        return "[controls] real controls of the focused window; `click #N` hits one exactly\n" + "\n".join(rows)


def to_shot(pt, shot):
    return (int(round((pt[0] - shot.origin_x) / shot.scale_x)), int(round((pt[1] - shot.origin_y) / shot.scale_y)))


def risk_of(item, said):
    """这个控件要不要先问用户。said：用户说过的话。返回风险类别或 None。"""
    if item is None or item.role not in ("button", "menu", "link", "item") or len(item.name) > 16:
        return None             # 太长的是列表内容（邮件标题之类），不是操作按钮
    for kind, rx in _RISK:
        if rx.search(item.name):
            if kind == "pay":
                return kind
            asked = rx.search(said or "")
            denied = re.search(_NEG + "(?:" + rx.pattern + ")", said or "", re.I)
            return None if asked and not denied else kind
    return None


def _bigrams(s):
    s = re.sub(r"\W+", "", s.lower())
    return {s[i:i + 2] for i in range(len(s) - 1)} or {s}


def pick(raw, area, hint="", limit=MAX_ITEMS):
    """[(role, name, rect)] → 编号表：去重、去掉画面外的；太多时优先留下和用户的话沾边的。"""
    seen, rows = set(), []
    for role, name, r in raw:
        name = " ".join(name.split())[:40].replace('"', "'")
        cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
        if ((not name and role != "input") or r[2] - r[0] < 4 or r[3] - r[1] < 4 or (role, name, r) in seen
                or not (area[0] <= cx < area[2] and area[1] <= cy < area[3])):
            continue
        seen.add((role, name, r))
        rows.append((role, name, r))
    if len(rows) > limit:
        want = _bigrams(hint)
        rank = sorted(range(len(rows)), key=lambda i: (-len(want & _bigrams(rows[i][1])), i))[:limit]
        rows = [rows[i] for i in sorted(rank)]
    return ControlTable(Item(n, *row) for n, row in enumerate(rows, 1))


class ControlReader:
    """UIA 调用可能被卡死的程序拖住，所以放在专用线程，调用方只等有限时间。"""

    def __init__(self, own_pid=None):
        self._own = own_pid
        self._cv = threading.Condition()
        self._want = None               # (序号, hwnd, 当时的画面)
        self._done = (0, 0, [], None)   # (序号, hwnd, 原始列表, 当时的画面)
        self._seq = 0
        self._thread = None
        self.last_ms = 0.0
        self.error = ""

    def request(self, hwnd, frame=None):
        """后台读一次（不等结果）。"""
        with self._cv:
            if self._thread is None:
                self._thread = threading.Thread(target=self._loop, name="ControlReader", daemon=True)
                self._thread.start()
            self._seq += 1
            self._want = (self._seq, hwnd, frame)
            self._cv.notify_all()
            return self._seq

    def read(self, hwnd, frame=None, timeout=0.15):
        """→ (控件, 读取时的画面)。画面为 None 表示就是现在读的；否则是上一次读的，调用方要核对位置没变。
        有些老程序读一遍要近 1 秒，不能让用户等，所以超时就先用上一次的。"""
        if not hwnd:
            return [], None
        with self._cv:
            if self._done[1] == hwnd and self.last_ms > 250:
                timeout = 0.02
        seq, end = self.request(hwnd, frame), time.monotonic() + timeout
        with self._cv:
            while self._done[0] < seq:
                left = end - time.monotonic()
                if left <= 0:
                    _, h, raw, seen = self._done
                    return (raw, seen) if h == hwnd and seen is not None else ([], None)
                self._cv.wait(left)
            return (self._done[2] if self._done[1] == hwnd else []), None

    def names(self):
        with self._cv:
            return [n for _, n, _ in self._done[2] if 2 <= len(n) <= 12]

    def _loop(self):
        try:
            import comtypes             # 导入时会替当前线程初始化 COM；早就导入过则补一次
            comtypes.CoInitialize()
            find = _make_finder()
        except Exception as e:
            self.error, find = repr(e), lambda h: []
        while True:
            with self._cv:
                while self._want is None:
                    self._cv.wait()
                (seq, hwnd, frame), self._want = self._want, None
            t0 = time.perf_counter()
            raw = []
            try:
                for h in _windows_of(hwnd):
                    raw += [r for r in find(h) if _exposed(h, r[2])]
            except Exception as e:
                self.error = repr(e)
            self.last_ms = (time.perf_counter() - t0) * 1000.0
            with self._cv:
                self._done = (seq, hwnd, raw, frame)
                self._cv.notify_all()


def _make_finder():
    import comtypes.client as cc
    cc.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as U
    uia = cc.CreateObject(U.CUIAutomation8, interface=U.IUIAutomation2)
    uia.ConnectionTimeout = 400
    uia.TransactionTimeout = 600
    req = uia.CreateCacheRequest()
    for p in (U.UIA_NamePropertyId, U.UIA_ControlTypePropertyId, U.UIA_BoundingRectanglePropertyId):
        req.AddProperty(p)
    req.AutomationElementMode = U.AutomationElementMode_None
    cond = uia.CreatePropertyCondition(U.UIA_ControlTypePropertyId, 50000)
    for t in list(_ROLES)[1:]:
        cond = uia.CreateOrCondition(cond, uia.CreatePropertyCondition(U.UIA_ControlTypePropertyId, t))
    for prop, val in ((U.UIA_IsOffscreenPropertyId, False), (U.UIA_IsEnabledPropertyId, True)):
        cond = uia.CreateAndCondition(cond, uia.CreatePropertyCondition(prop, val))

    def find(hwnd):
        arr = uia.ElementFromHandle(hwnd).FindAllBuildCache(U.TreeScope_Descendants, cond, req)
        out = []
        for i in range(min(arr.Length, 1500)):
            e = arr.GetElement(i)
            r = e.CachedBoundingRectangle
            out.append((_ROLES.get(e.CachedControlType, "item"), e.CachedName or "", (r.left, r.top, r.right, r.bottom)))
        return out
    return find


def _windows_of(hwnd):
    """窗口本身 + 同一程序弹出的菜单 / 对话框。"""
    out, pid = [hwnd], user_guard.window_pid(hwnd)

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        if h != hwnd and len(out) < 4 and user_guard.is_visible(h) and user_guard.window_pid(h) == pid:
            owner = user_guard.user32.GetWindow(h, 4)
            cls = ctypes.create_unicode_buffer(32)
            user_guard.user32.GetClassNameW(h, cls, 32)
            if owner or cls.value == "#32768":
                out.append(h)
        return True
    user_guard.user32.EnumWindows(cb, 0)
    return out


def _exposed(hwnd, r):
    """控件中心没有被别的窗口盖住。"""
    at = user_guard.window_at((r[0] + r[2]) / 2, (r[1] + r[3]) / 2, _exposed.skip())
    return at == hwnd or user_guard.root_hwnd(at) == user_guard.root_hwnd(hwnd)


_exposed.skip = lambda: ()          # 自家窗口（UI 注入）


reader = ControlReader()
