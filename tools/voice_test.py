# -*- coding: utf-8 -*-
"""语音自检：列出 TTS 声音 / ASR 识别器；可选试听朗读 / 麦克风听写。

用法：
    python tools/voice_test.py                # 列出声音 + 识别器
    python tools/voice_test.py --speak "测试"  # 朗读一句（TTS）
    python tools/voice_test.py --listen 5     # 听写一句（5 秒内开口；说话测试 ASR）
"""
import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import voice  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--speak", default="")
    ap.add_argument("--listen", type=int, default=0)
    ap.add_argument("--voice", default="")
    args = ap.parse_args()
    info = voice.probe()
    print("TTS voices    :", "; ".join(info.get("tts") or []) or "(none)")
    print("ASR recognizers:", "; ".join(info.get("asr") or []) or "(none)")
    if args.speak:
        t0 = time.time()
        ok = voice.speak(args.speak, voice=(args.voice or None), timeout=60)
        print("speak %r -> %s (%.1fs)" % (args.speak, "OK" if ok else "FAILED", time.time() - t0))
    if args.listen > 0:
        t0 = time.time()
        txt = voice.listen(args.listen)
        print("listen(%ds) -> %r (%.1fs)" % (args.listen, txt, time.time() - t0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
