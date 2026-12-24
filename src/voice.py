# -*- coding: utf-8 -*-
"""Windows 语音：TTS（System.Speech 合成播报）与 ASR（System.Speech 听写识别）。

走 PowerShell + .NET System.Speech，不引入第三方依赖：
  - TTS：本机已装 zh-CN 语音 Microsoft Huihui Desktop / en-US Microsoft Zira Desktop
  - ASR：本机已装 zh-CN 听写识别器 MS-2052-80-DESK
文本经 stdin（UTF-8）传递，避免命令行转义问题；子进程带超时；CREATE_NO_WINDOW 不闪黑窗。
"""
import os
import re
import shutil
import subprocess
import threading

import paths

POWERSHELL = shutil.which("powershell") or "powershell"
CREATE_NO_WINDOW = 0x08000000
_CJK_RE = re.compile(r"[一-鿿]")

_TTS_PS = r"""
[Console]::InputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech
$text = [Console]::In.ReadToEnd()
if (-not $text) { exit 0 }
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
if ($env:DS_TTS_VOICE) { try { $s.SelectVoice($env:DS_TTS_VOICE) } catch {} }
$s.Speak($text)
"""

_ASR_PS = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech
$r = New-Object System.Speech.Recognition.SpeechRecognitionEngine
try { $r.SetInputToDefaultAudioDevice() } catch { exit 3 }
$r.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
$res = $r.Recognize([TimeSpan]::FromSeconds([double]$env:DS_ASR_SECONDS))
if ($res) { [Console]::Out.Write($res.Text) }
$r.Dispose()
"""


def has_cjk(text):
    return bool(_CJK_RE.search(str(text or "")))


def pick_voice(text, preferred=""):
    """中文文本默认用 zh-CN 语音（Huihui），其它返回空=系统默认。"""
    if preferred:
        return preferred
    return "Microsoft Huihui Desktop" if has_cjk(text) else ""


def speak(text, timeout=60, voice=None):
    """同步朗读；返回是否成功（子进程退出码 0）。"""
    text = str(text or "").strip()
    if not text:
        return False
    v = pick_voice(text) if voice is None else voice
    env = os.environ.copy()
    env["DS_TTS_VOICE"] = v or ""
    try:
        cp = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", _TTS_PS],
                            input=text.encode("utf-8"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=timeout, env=env, creationflags=CREATE_NO_WINDOW)
        return cp.returncode == 0
    except Exception:
        return False


def speak_async(text, voice=None, timeout=60):
    """后台线程朗读（不阻塞 UI / agent 线程）。"""
    t = threading.Thread(target=speak, args=(text,), kwargs={"voice": voice, "timeout": timeout}, daemon=True)
    t.start()
    return t


_LISTEN_LOCK = threading.Lock()
_LISTEN_PROC = None


def cancel_listen():
    """取消正在进行的 listen()（终止 ASR 子进程）；有进程被终止返回 True。"""
    global _LISTEN_PROC
    with _LISTEN_LOCK:
        p = _LISTEN_PROC
        _LISTEN_PROC = None
    if p is not None:
        try:
            p.kill()
        except Exception:
            pass
        return True
    return False


def listen(seconds=8, timeout=None):
    """听写一句（阻塞）：最多等 seconds 秒的首个语音；返回识别文本，未识别/麦克风不可用/被取消返回 ''。
    可用 cancel_listen() 从其它线程取消（会终止子进程）。"""
    global _LISTEN_PROC
    env = os.environ.copy()
    env["DS_ASR_SECONDS"] = str(max(1, int(seconds)))
    try:
        proc = subprocess.Popen([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", _ASR_PS],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                                creationflags=CREATE_NO_WINDOW)
    except Exception:
        return ""
    with _LISTEN_LOCK:
        _LISTEN_PROC = proc
    try:
        out, _ = proc.communicate(timeout=timeout or (int(seconds) + 15))
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        out = b""
    finally:
        with _LISTEN_LOCK:
            if _LISTEN_PROC is proc:
                _LISTEN_PROC = None
    if proc.returncode != 0:
        return ""
    return (out or b"").decode("utf-8", errors="ignore").strip()


_LIST_PS = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
'TTS|' + (($s.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name + '(' + $_.VoiceInfo.Culture + ')' }) -join ', ')
'ASR|' + (([System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers() | ForEach-Object { $_.Name + '(' + $_.Culture + ')' }) -join ', ')
"""


def cue_path(name):
    """提示音（start / end）的 WAV 路径；未知或缺失返回 ''。"""
    nm = str(name or "").strip().lower()
    if nm not in ("start", "end"):
        return ""
    try:
        base = os.path.join(paths.RESOURCE_DIR, "assets", "sounds")
    except Exception:
        base = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "sounds")
    p = os.path.join(base, nm + ".wav")
    return p if os.path.isfile(p) else ""


def play_cue(name, async_=True):
    """播放 start/end 语音提示音（winsound；默认 SND_ASYNC 不阻塞）。成功返回 True。"""
    p = cue_path(name)
    if not p:
        return False
    try:
        import winsound
        flags = winsound.SND_FILENAME | winsound.SND_NODEFAULT
        if async_:
            flags |= winsound.SND_ASYNC
        winsound.PlaySound(p, flags)
        return True
    except Exception:
        return False


def probe(timeout=25):
    """查询本机语音引擎：返回 {'tts': ['Name(Culture)', ...], 'asr': [...]}（失败返回空列表）。"""
    out = {"tts": [], "asr": []}
    try:
        cp = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", _LIST_PS],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout,
                            creationflags=CREATE_NO_WINDOW)
        for line in cp.stdout.decode("utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line.startswith("TTS|"):
                out["tts"] = [x.strip() for x in line[4:].split(",") if x.strip()]
            elif line.startswith("ASR|"):
                out["asr"] = [x.strip() for x in line[4:].split(",") if x.strip()]
    except Exception:
        pass
    return out
