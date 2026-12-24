# -*- coding: utf-8 -*-
"""环境体检（只读）：Python / 依赖 / config / API 端点 / 显示器 / 语音引擎 / 技能 / 会话目录 / exe。

用法：python tools/doctor.py
不执行任何鼠标键盘动作，不调用模型。
"""
import os
import socket
import subprocess
import sys
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def ok(label, detail=""):
    print("[ OK ] %-16s %s" % (label, detail))


def warn(label, detail=""):
    print("[WARN] %-16s %s" % (label, detail))


def main():
    print("== DeepSeek Skydive doctor ==")
    print("[ OK ] %-16s %s" % ("python", sys.version.split()[0]))

    for mod in ("mss", "PIL", "requests"):
        try:
            __import__(mod)
            ok(mod, "import ok")
        except Exception as e:
            warn(mod, "import failed: %r" % (e,))

    try:
        import paths
        import config as cfgmod
        cfg = cfgmod.load_config()
        ok("config", paths.CONFIG_PATH)
        ok("model", "%s (%s), stream=%s thinking=%s" % (
            cfg.get("model"), cfg.get("model_display"), cfg.get("stream"), cfg.get("thinking")))
    except Exception as e:
        warn("config", repr(e))
        return 1

    # API 端点 TCP 连通性（不请求模型）
    u = urllib.parse.urlparse(str(cfg.get("base_url", "")))
    host = u.hostname or "127.0.0.1"
    port = u.port or (443 if u.scheme == "https" else 80)
    try:
        s = socket.create_connection((host, port), timeout=2)
        s.close()
        ok("api endpoint", "%s:%d reachable" % (host, port))
    except Exception as e:
        warn("api endpoint", "%s:%d unreachable: %s" % (host, port, e))

    # 显示器
    try:
        from capture import list_monitors
        mons = list_monitors()
        ok("monitors", "%d: %s" % (len(mons), "; ".join(
            "%d=%dx%d%s" % (m["index"], m["width"], m["height"], "*primary" if m.get("is_primary") else "")
            for m in mons)))
    except Exception as e:
        warn("monitors", repr(e))

    # 技能
    try:
        import skills
        sdir = skills.resolve_skills_dir(cfg)
        sk = skills.load_skills(sdir)
        ok("skills", "%s | %d files: %s" % (sdir, len(sk), ", ".join(s["name"] for s in sk)))
    except Exception as e:
        warn("skills", repr(e))

    # 会话目录
    try:
        import session
        rd = session.resolve_runs_dir(cfg)
        n = len(session.list_sessions(rd)) if os.path.isdir(rd) else 0
        ok("sessions", "%s (%d files)" % (rd, n))
    except Exception as e:
        warn("sessions", repr(e))

    # 语音引擎（TTS 声音 + ASR 识别器）
    ps = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; Add-Type -AssemblyName System.Speech; "
          "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          "'TTS: ' + (($s.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name + '(' + $_.VoiceInfo.Culture + ')' }) -join ', '); "
          "'ASR: ' + (([System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers() | ForEach-Object { $_.Name + '(' + $_.Culture + ')' }) -join ', ')")
    try:
        cp = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                            capture_output=True, timeout=25, creationflags=0x08000000)
        lines = [ln.strip() for ln in cp.stdout.decode("utf-8", "ignore").splitlines() if ln.strip()]
        if lines:
            for ln in lines:
                ok("voice", ln)
        else:
            warn("voice", "no output (rc=%s)" % cp.returncode)
    except Exception as e:
        warn("voice", repr(e))

    # exe
    exe = os.path.join(paths.APP_DIR, "dist", "DeepSeekSkydive.exe")
    if os.path.exists(exe):
        ok("exe", "%s (%.1f MB)" % (exe, os.path.getsize(exe) / 1048576.0))
    else:
        print("[ -- ] %-16s not built (%s)" % ("exe", exe))
    print("done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
