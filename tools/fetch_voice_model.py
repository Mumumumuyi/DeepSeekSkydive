# -*- coding: utf-8 -*-
"""下载流式语音识别模型到 models/（约 134MB，来自 sherpa-onnx 官方发布页，逐个校验 sha256）。

X-ASR 480ms（Apache-2.0，https://github.com/Gilgamesh-J/X-ASR）+ silero VAD（MIT）。
用法：python tools/fetch_voice_model.py
"""
import hashlib
import os
import shutil
import tarfile

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.path.join(ROOT, "models")
BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
ASR = "sherpa-onnx-x-asr-480ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05.tar.bz2"
SHA = {ASR: "fa5f63d618e5a01526e275a358bb7772e403f84808a4769fba52cffd8160bf74",
       "silero_vad.onnx": "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6"}
KEEP = ("encoder.int8.onnx", "decoder.onnx", "joiner.int8.onnx", "tokens.txt", "README.md")


def get(name):
    path = os.path.join(MODELS, name)
    if not (os.path.isfile(path) and digest(path) == SHA[name]):
        print("下载", name)
        with requests.get(BASE + name, stream=True, timeout=60) as r:
            r.raise_for_status()
            with open(path + ".part", "wb") as f:
                shutil.copyfileobj(r.raw, f, 1 << 20)
        if digest(path + ".part") != SHA[name]:
            os.remove(path + ".part")
            raise SystemExit("校验失败，请重试：" + name)
        os.replace(path + ".part", path)
    return path


def digest(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main():
    dst = os.path.join(MODELS, "x-asr-480ms")
    os.makedirs(dst, exist_ok=True)
    get("silero_vad.onnx")
    tar = get(ASR)
    with tarfile.open(tar) as t:
        for m in t:
            name = os.path.basename(m.name)
            if m.isfile() and name in KEEP and m.name.count("/") == 1:
                with t.extractfile(m) as src, open(os.path.join(dst, name), "wb") as f:
                    shutil.copyfileobj(src, f)
    missing = [n for n in KEEP[:4] if not os.path.isfile(os.path.join(dst, n))]
    if missing:
        raise SystemExit("压缩包里缺文件：" + ", ".join(missing))
    os.remove(tar)
    print("OK", dst)


if __name__ == "__main__":
    main()
