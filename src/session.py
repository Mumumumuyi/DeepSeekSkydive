# -*- coding: utf-8 -*-
"""会话持久化：每次用户指令写一个 JSONL 文件（runs/YYYYMMDD-HHMMSS-mmm.jsonl）。

记录格式（一行一个 JSON 对象）：
  {"t": "2026-12-17T10:00:00.123", "kind": "user|model|cmd|ok|err|sys|usage|meta|finish", "text": "..."}
  meta 行带 instruction / model；finish 行带 result（ok / final_text / steps / done）。
读取：load_session(path) → list[dict]；list_sessions(runs_dir) → 新→旧路径列表。
"""
import json
import os
import time

import paths


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S") + ".%03d" % (int(time.time() * 1000) % 1000)


def resolve_runs_dir(cfg=None):
    rd = str((cfg or {}).get("runs_dir") or "runs")
    if not os.path.isabs(rd):
        rd = os.path.join(paths.APP_DIR, rd)
    return rd


def new_session_path(runs_dir):
    os.makedirs(runs_dir, exist_ok=True)
    base = time.strftime("%Y%m%d-%H%M%S") + "-%03d" % (int(time.time() * 1000) % 1000)
    p = os.path.join(runs_dir, base + ".jsonl")
    n = 1
    while os.path.exists(p):
        p = os.path.join(runs_dir, "%s-%d.jsonl" % (base, n))
        n += 1
    return p


class SessionRecorder:
    def __init__(self, runs_dir, instruction, cfg=None):
        self.path = None
        self.instruction = instruction
        self._fh = None
        try:
            self.path = new_session_path(runs_dir)
            self._fh = open(self.path, "a", encoding="utf-8")
            self.write("meta", model=(cfg or {}).get("model"), instruction=instruction)
        except Exception:
            self._fh = None

    def write(self, kind, text=None, **extra):
        if not self._fh:
            return
        rec = {"t": _now_iso(), "kind": kind}
        if text is not None:
            rec["text"] = str(text)
        if extra:
            rec.update(extra)
        try:
            self._fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            self._fh.flush()
        except Exception:
            pass

    def log(self, kind, text):
        self.write(kind, text)

    def finish(self, result):
        self.write("finish", result=result)

    def close(self):
        try:
            if self._fh is not None:
                self._fh.close()
        except Exception:
            pass
        self._fh = None


def load_session(path):
    """读 JSONL → list[dict]；坏行跳过。"""
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if isinstance(rec, dict):
                out.append(rec)
    return out


def list_sessions(runs_dir):
    """runs 目录下所有 .jsonl，按修改时间新→旧。"""
    try:
        names = [os.path.join(runs_dir, n) for n in os.listdir(runs_dir) if n.endswith(".jsonl")]
    except Exception:
        return []
    names.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return names


def format_record(rec):
    """单行可读化（给 tools/replay.py 用）。"""
    kind = str(rec.get("kind", ""))
    t = str(rec.get("t", ""))
    hms = t[11:19] if len(t) >= 19 else t
    if kind == "meta":
        return "=== %s  model=%s  instruction=%s" % (t, rec.get("model", ""), rec.get("instruction", ""))
    if kind == "finish":
        return "=== DONE  %s" % json.dumps(rec.get("result", {}), ensure_ascii=False)
    text = str(rec.get("text", ""))
    tag = {"user": "YOU", "model": "AI ", "cmd": "CMD", "ok": "OK ", "err": "ERR",
           "sys": "SYS", "usage": "USE"}.get(kind, kind.upper())
    if kind == "usage":
        return "      %s" % text
    return "[%s] %s %s" % (hms, tag, text)
