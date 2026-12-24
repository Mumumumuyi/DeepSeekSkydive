# -*- coding: utf-8 -*-
"""配置：config.json（项目根目录 / exe 同目录）+ 环境变量覆盖。"""
import copy
import json
import os

import paths

APP_DIR = paths.APP_DIR
CONFIG_PATH = paths.CONFIG_PATH

DEFAULTS = {
    # DeepSeek 官方直连（Anthropic Messages 兼容）；密钥从环境变量读，不写进文件
    "base_url": "https://api.deepseek.com/anthropic",
    "api_key": "env:DEEPSEEK_API_KEY",
    "model": "deepseek-flash",
    # 官方不可用（断网 / 余额不足 / 限流）时自动改走这条（任何兼容 Anthropic Messages 的地址；空=不用）
    "fallback_base_url": "",
    "fallback_api_key": "",
    "fallback_model": "",
    "model_display": "DeepSeek V4.1 Flash 1214",
    # 推理参数
    "max_tokens": 2048,
    "max_steps": 12,
    # 截图（monitor: mss 监视器序号，1 = 主屏；0 = 全部显示器拼成一张）
    "monitor": 1,
    "picture_width": 1600,
    "jpeg_quality": 80,
    # HTTP（429/5xx/网络错误自动重试次数与指数退避基数秒）
    "request_timeout": 180,
    "max_retries": 2,
    "retry_backoff_s": 1.5,
    # 速度：流式边收边执行；thinking disabled 实测单步 1.2s vs 3-6s；动作后等待 ms；保留几张历史截图
    "stream": True,
    "thinking": "disabled",
    "action_settle_ms": 200,
    "keep_images": 2,
    # 实时流：连续屏幕视频流 + 连续麦克风流 + 连续观察循环
    "realtime_observe": True,
    "stream_fps": 10,
    "stream_width": 1600,          # 实测小目标命中：960=3/10，1280=6/10，1600=8/10；1920 无提升
    "stream_jpeg_quality": 80,
    "stream_frames_per_turn": 1,     # 上一回合的图已在历史里，天然是动作前后对比
    "realtime_max_cycles": 24,
    "voice_stream": True,
    "stream_system_audio_device": "",
    # 本地离线 ASR（v0.10）：复用 cc-voice（~/.claude-voice）FunASR-Nano-LLM / SenseVoice 模型
    "asr_engine": "auto",              # auto|ccvoice|sapi（auto: cc-voice 可用则用，否则 SAPI）
    "ccvoice_root": "",                # 空=~/.claude-voice（或 env CCVOICE_ROOT）
    "ccvoice_python": "",              # 空=<root>/.venv/Scripts/python.exe
    "ccvoice_model": "x-asr-480ms",    # 流式：边说边出字；见 assets/voice_runner.py
    "voice_early": True,               # 「打开微信，然后…」话没说完就先打开
    "voice_refine": True,              # 说完后用 funasr-nano-llm（带热词）复核整句
    "ccvoice_threads": 4,
    "ccvoice_language": "auto",
    "ccvoice_hotwords": "DeepSeek,Chrome,VS Code,Excel,QQ音乐,API key,issue,微信",   # 另会读 cc-voice 的 hotwords.txt
    "mic_device": "",                  # sounddevice 输入设备（空=默认）
    "mic_vad_threshold": 0.012,        # VAD 基础阈值（自适应底噪再乘系数）
    "mic_silence_ms": 450,             # 说完静音多久算一句结束（话明显没说完会自动多等）
    "voice_ready_timeout_s": 14,       # 等识别模型/麦克风就绪的超时秒（cc-voice 首次 load ~4-6s）
    # v0.11：系统音频回环（WASAPI loopback，soundcard）+ orb 配置
    "send_system_audio": False,
    "system_audio_device": "",
    "auto_orb": True,
    "auto_orb_ms": 4000,
    # 设置窗外观（胶囊自动适应背景明暗）
    "theme": "light",
    # 行为
    "read_controls": True,           # 读取窗口里真实的按钮，点得更准，并对发送/删除/付款强制确认
    "quick_actions": True,           # 「打开记事本」「向下滚动」这类整句简单动作本地直接做
    "hedge_after_s": 1.2,            # 首字超过这么久没来就补发一份、用先到的（0=关闭）
    "prefetch": True,                # 打字停顿 / 说完未确认时提前问模型（会多用一些额度）
    "cursor_speed": "balanced",      # fast|balanced|deliberate
    "user_takeover": True,           # 真人动鼠标/键盘时让出控制
    "hide_from_capture": True,       # 执行任务时自家窗口不进截图
    "click_delay_ms": 60,
    "show_annotations": True,
    "overlay_seconds": 4.0,
    "reduce_motion": False,
    # 会话持久化（JSONL，目录相对 APP_DIR）
    "save_sessions": True,
    "runs_dir": "runs",
    # 全局热键（RegisterHotKey 语法）
    "hotkey_toggle": "ctrl+alt+space",
    "hotkey_stop": "ctrl+alt+end",
    "hotkey_voice": "ctrl+alt+v",
    # 托盘 / 语音 / 技能（few-shot）
    "tray_icon": True,
    "tts_final": False,
    "tts_voice": "",
    "voice_listen_seconds": 8,
    "voice_loop": True,
    "voice_cues": True,
    "use_skills": True,
    "skills_dir": "skills",
}

# 各版本的旧默认值：config.json 会把默认值全部落盘，升级时只替换「用户没改过」的旧默认
_OLD_DEFAULTS = (
    ("cursor_speed", {"stream_width": 960, "stream_jpeg_quality": 65, "stream_frames_per_turn": 2,
                      "picture_width": 1280}),
    ("quick_actions", {"ccvoice_model": "funasr-nano-llm", "mic_silence_ms": 800}),
    ("voice_refine", {"ccvoice_model": "funasr-nano", "mic_silence_ms": 550, "ccvoice_hotwords": ""}),
)

ENV_OVERRIDES = {
    "DS_SKYDIVE_BASE_URL": "base_url",
    "DS_SKYDIVE_API_KEY": "api_key",
    "DS_SKYDIVE_MODEL": "model",
}


def load_config(path=CONFIG_PATH):
    cfg = copy.deepcopy(DEFAULTS)
    existed = os.path.exists(path)
    try:
        if existed:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for k in list(DEFAULTS.keys()):
                    if k in data:
                        cfg[k] = data[k]
                for marker, olds in _OLD_DEFAULTS:  # 没有该版本新增的键 → 更旧的配置文件
                    if marker not in data:
                        for k, old in olds.items():
                            if data.get(k) == old:
                                cfg[k] = DEFAULTS[k]
    except Exception:
        pass
    if not existed:
        try:
            save_config(cfg, path)
        except Exception:
            pass
    for env, key in ENV_OVERRIDES.items():
        val = os.environ.get(env)
        if val:
            cfg[key] = val
    return cfg


def save_config(cfg, path=CONFIG_PATH):
    keep = {k: cfg.get(k, DEFAULTS[k]) for k in DEFAULTS}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(keep, f, ensure_ascii=False, indent=2)
    return path
