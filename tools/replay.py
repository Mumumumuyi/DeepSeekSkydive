# -*- coding: utf-8 -*-
"""回放/查看一次会话 JSONL（runs/ 目录）。

用法：
    python tools/replay.py --last              # 最新一次会话（时间 + 标签 + 文本）
    python tools/replay.py runs/xxx.jsonl      # 指定文件
    python tools/replay.py --list              # 列出所有会话文件
    python tools/replay.py --summary           # 最近 20 条会话摘要（指令 / 步数 / 用时 / 结果）
"""
import argparse
import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from session import format_record, list_sessions, load_session, resolve_runs_dir  # noqa: E402
import config as cfgmod  # noqa: E402


def _parse_t(s):
    try:
        return datetime.fromisoformat(str(s))
    except Exception:
        return None


def _clip(s, n=60):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def summarize(path):
    """单条会话摘要 dict：start / dur_s / steps / done / instruction / final。"""
    recs = load_session(path)
    meta = next((r for r in recs if r.get("kind") == "meta"), {})
    fin = next((r for r in reversed(recs) if r.get("kind") == "finish"), {})
    ts = [r.get("t") for r in recs if r.get("t")]
    dur = None
    if len(ts) >= 2:
        t0, t1 = _parse_t(ts[0]), _parse_t(ts[-1])
        if t0 and t1:
            dur = (t1 - t0).total_seconds()
    result = fin.get("result") or {}
    return {
        "file": os.path.basename(path),
        "start": ts[0] if ts else "",
        "dur_s": dur,
        "steps": result.get("steps"),
        "done": result.get("done"),
        "instruction": meta.get("instruction", ""),
        "final": result.get("final_text", ""),
        "model": meta.get("model", ""),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="?")
    ap.add_argument("--last", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--summary", action="store_true")
    args = ap.parse_args()
    runs_dir = resolve_runs_dir(cfgmod.load_config())
    sessions = list_sessions(runs_dir)
    if args.list:
        for p in sessions:
            print(p)
        return 0
    if args.summary:
        if not sessions:
            print("no sessions in", runs_dir)
            return 1
        for p in sessions[:20]:
            s = summarize(p)
            dur = ("%.1fs" % s["dur_s"]) if s["dur_s"] is not None else "?"
            print("%s  dur=%-6s steps=%-3s done=%-5s | %s => %s" % (
                s["start"][:19] or s["file"], dur, s["steps"], s["done"],
                _clip(s["instruction"], 44), _clip(s["final"], 60)))
        return 0
    path = args.path
    if args.last or not path:
        if not sessions:
            print("no sessions in", runs_dir)
            return 1
        path = sessions[0]
    for rec in load_session(path):
        print(format_record(rec))
    return 0


if __name__ == "__main__":
    sys.exit(main())
