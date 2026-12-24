# -*- coding: utf-8 -*-
"""本地秒执行：整句就是一个简单动作时直接做，不问模型。

只收「安全、可撤回、没有歧义」的说法，而且必须整句匹配；多一个字的附加要求都交给模型。
删除 / 发送 / 付款 / 关闭窗口这类不在此列。
"""
import json
import os
import re
import subprocess
import threading

_PRE = re.compile(r"^(请|麻烦|帮我|帮忙|给我|你|可以|能不能|能否|现在|再)+")
_POST = re.compile(r"(一下子|一下|一点|吧|呗|啊|呀|哦|了|谢谢|好吗|可以吗|行吗)+$")
_PUNCT = re.compile(r"[\s，。！？、,.!?~～:：;；\"'“”‘’]+")

# 说法（整句正则） → (提示, 动作类型, 参数)
_RULES = [(re.compile("^(?:%s)$" % p), label, kind, arg) for p, label, kind, arg in (
    (r"(?:页面|屏幕)?(?:向|往|朝)?下(?:滚动|滚|滑动|滑|翻)(?:页面|屏幕)?", "向下滚动", "wheel", 5),
    (r"(?:页面|屏幕)?(?:向|往|朝)?上(?:滚动|滚|滑动|滑|翻)(?:页面|屏幕)?", "向上滚动", "wheel", -5),
    (r"(?:滚动?|滑动?|翻)?(?:到|回)(?:页面)?(?:最)?(?:顶部|顶上|最上面)|回到顶部", "已回到顶部", "keys", "ctrl+home"),
    (r"(?:滚动?|滑动?|翻)?到(?:页面)?(?:最)?(?:底部|底下|最下面)", "已到底部", "keys", "ctrl+end"),
    (r"复制", "已复制", "keys", "ctrl+insert"),            # 终端里 ctrl+c 会中断程序
    (r"粘贴", "已粘贴", "keys", "shift+insert"),
    (r"全选", "已全选", "keys", "ctrl+a"),
    (r"撤销|撤回上一步", "已撤销", "keys", "ctrl+z"),
    (r"重做|恢复上一步", "已重做", "keys", "ctrl+y"),
    (r"保存|保存文件", "已保存", "keys", "ctrl+s"),
    (r"刷新|刷新页面|刷新网页", "已刷新", "keys", "f5"),
    (r"(?:网页|页面)?(?:后退|返回上一页|返回上页)", "已后退", "keys", "alt+left"),
    (r"(?:网页|页面)?前进", "已前进", "keys", "alt+right"),
    (r"(?:打开|新建|开)(?:一个)?新?标签页?", "新标签页", "keys", "ctrl+t"),
    (r"(?:显示|回到|返回)桌面", "已显示桌面", "keys", "win+d"),
    (r"切换窗口|切到上一个窗口", "已切换窗口", "keys", "alt+tab"),
    (r"截图|截屏|截个图|截个屏", "请框选截图区域", "keys", "win+shift+s"),
    (r"最小化|最小化窗口|窗口最小化", "已最小化", "window", 6),
    (r"最大化|最大化窗口|窗口最大化", "已最大化", "window", 3),
    (r"(?:音量|声音)(?:调)?(?:大|高)(?:点)?|(?:调)?大声点?|增大音量", "音量已调大", "media", (0xAF, 4)),
    (r"(?:音量|声音)(?:调)?(?:小|低)(?:点)?|(?:调)?小声点?|减小音量", "音量已调小", "media", (0xAE, 4)),
    (r"静音|取消静音|关闭声音", "已切换静音", "media", (0xAD, 1)),
    (r"暂停(?:播放|音乐|视频)|继续播放|播放音乐", "播放 / 暂停", "media", (0xB3, 1)),
    (r"下一首|下一曲|切歌", "下一首", "media", (0xB0, 1)),
    (r"上一首|上一曲", "上一首", "media", (0xB1, 1)),
)]
_OPEN = re.compile(r"^(?:打开|启动|运行|开启|open)(.+?)(?:软件|应用|程序|app)?$")
_ALIAS = {"浏览器": ("microsoft edge", "google chrome"), "谷歌浏览器": ("google chrome",), "chrome": ("google chrome",),
          "edge": ("microsoft edge",), "word": ("word",), "excel": ("excel",), "ppt": ("powerpoint",),
          "记事本": ("记事本", "notepad"), "计算器": ("计算器", "calculator"), "画图": ("画图", "paint"),
          "资源管理器": ("文件资源管理器", "file explorer"), "文件管理器": ("文件资源管理器", "file explorer"),
          "终端": ("终端", "windows terminal", "terminal"), "vscode": ("visual studio code",),
          "任务管理器": ("任务管理器", "task manager")}


# 「打开微信，然后给张三发消息」：后半句开始了，说明应用名已经说完，可以先打开
_EARLY = re.compile(r"^[\s，,]*(?:请|麻烦|帮我|帮忙|给我|你|可以|能不能)*(?:打开|启动|运行)\s*(.{1,16}?)[\s，,]*"
                    r"(?:然后|接着|并且|之后|以后|再(?!生)|，|,|搜索|搜一下|给|播放|新建|发)")
# 只有这些不算话：任务进行中听到它们就当没听见
_FILLER = re.compile(r"^(?:嗯|啊|哦|噢|喔|呃|额|唔|哎|哈|嘿|呵|咳|好|好的|好啊|行|对|对的|是|是的|可以|没事|不错|ok|okay|yeah|um|uh)+$", re.I)


def is_filler(text):
    s = _PUNCT.sub("", str(text or "")).lower()
    return not s or bool(_FILLER.match(s))


def normalize(text):
    s = _PUNCT.sub("", str(text or "")).lower()
    prev = None
    while s != prev:
        prev = s
        s = _POST.sub("", _PRE.sub("", s))
    return s


class QuickActions:
    def __init__(self, apps=None):
        self._apps = {} if apps is None else {_PUNCT.sub("", k).lower(): v for k, v in apps.items()}

    def load_apps_async(self):
        """后台读取开始菜单应用清单（约 1 秒，只做一次）。"""
        threading.Thread(target=self._load, name="AppIndex", daemon=True).start()

    def _load(self):
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
                capture_output=True, timeout=20, creationflags=0x08000000).stdout.decode("utf-8", "replace")
            items = json.loads(out)
            self._apps = {_PUNCT.sub("", a["Name"]).lower(): a["AppID"]
                          for a in (items if isinstance(items, list) else [items])
                          if not re.search(r"卸载|uninstall", a["Name"], re.I)}
        except Exception:
            pass                                # 没有清单时「打开 X」一律交给模型

    def app_names(self):
        """短应用名：给语音识别按读音纠错用。"""
        return [n for n in list(self._apps) if 2 <= len(n) <= 10]

    def early(self, text):
        """话还没说完就能先做的事：只有「打开某个应用」。→ 与 match() 相同的动作或 None。"""
        m = _EARLY.match(str(text or ""))
        return self.match("打开" + m.group(1)) if m else None

    def settled(self, text):
        """说话停顿时就能先做的：整句已是简单动作。应用名还可能更长（微信 → 微信读书）时先不做。"""
        action = self.match(text)
        if action and action[1] == "launch":
            m = _OPEN.match(normalize(text))
            name = m.group(1) if m else ""
            if any(a.startswith(name) and a != name for a in self._apps):
                return None
        return action

    def match(self, text):
        """→ (提示, 动作类型, 参数)；不是简单动作返回 None。"""
        s = normalize(text)
        if not s or len(s) > 24:
            return None
        for rx, label, kind, arg in _RULES:
            if rx.match(s):
                return label, kind, arg
        m = _OPEN.match(s)
        if m:
            name = m.group(1)
            for cand in _ALIAS.get(name, ()) + (name,):
                app = self._apps.get(_PUNCT.sub("", cand))
                if app:
                    return "正在打开 " + m.group(1), "launch", app
        return None


def run(action, inp, target):
    """执行 match() 的结果。target：用户原先所在窗口的句柄（可为 0）。"""
    import user_guard
    _, kind, arg = action
    if kind == "launch":
        os.startfile("shell:AppsFolder\\" + arg)
        return
    if kind == "media":
        vk, n = arg
        for _ in range(n):
            inp.key_down(vk)
            inp.key_up(vk)
        return
    if target:
        user_guard.activate(target)
    if kind == "window":
        if target:
            user_guard.user32.ShowWindow(target, arg)
    elif kind == "wheel":
        rect = user_guard.window_rect(target) if target else None
        if rect:                                # 滚轮作用于指针下的窗口，先移过去
            inp.move_to((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2, duration=0)
        inp.scroll(arg)
    else:
        inp.hotkey(arg)
