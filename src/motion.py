# -*- coding: utf-8 -*-
"""动画原语：缓动、弹簧、电平包络、说话节奏（纯 Python，不依赖界面与 numpy / PIL）。

弹簧用 response（秒）/ damping 描述，数值按实际观感调出来的，可以直接改。
"""
import math

# ---------------------------------------------------------------- 基础缓动
def clamp(x, lo=0.0, hi=1.0):
    return lo if x < lo else (hi if x > hi else x)


def lerp(a, b, t):
    return a + (b - a) * t


def smoothstep(e0, e1, x):
    if e1 == e0:
        return 1.0 if x >= e1 else 0.0
    t = clamp((x - e0) / (e1 - e0))
    return t * t * (3.0 - 2.0 * t)


def ease_out_cubic(t):
    t = clamp(t)
    return 1.0 - (1.0 - t) ** 3


def ease_in_out_cubic(t):
    t = clamp(t)
    return 4.0 * t * t * t if t < 0.5 else 1.0 - (-2.0 * t + 2.0) ** 3 / 2.0


def decay(t, tau):
    """指数衰减包络：t=0 → 1，t=tau → e^-1；t<0 视为 0。"""
    if t <= 0.0:
        return 1.0
    return math.exp(-t / max(1e-6, tau))


# ---------------------------------------------------------------- 弹簧（SwiftUI spring(response, dampingFraction) 语义）
def spring_unit(t, response=0.4, damping=0.8):
    """单位阶跃响应：0 → 1（欠阻尼时有过冲）。t 单位秒，t<=0 返回 0。"""
    if t <= 0.0:
        return 0.0
    w0 = 2.0 * math.pi / max(1e-3, float(response))
    z = max(0.0, float(damping))
    if abs(z - 1.0) < 1e-4:                       # 临界阻尼：1 - e^{-w0 t}(1 + w0 t)
        return 1.0 - math.exp(-w0 * t) * (1.0 + w0 * t)
    if z < 1.0:                                   # 欠阻尼
        wd = w0 * math.sqrt(1.0 - z * z)
        e = math.exp(-z * w0 * t)
        return 1.0 - e * (math.cos(wd * t) + (z / math.sqrt(1.0 - z * z)) * math.sin(wd * t))
    # 过阻尼：r1,2 = w0(-z ± sqrt(z^2-1))
    s = math.sqrt(z * z - 1.0)
    r1 = w0 * (-z + s)
    r2 = w0 * (-z - s)
    return 1.0 + (r2 * math.exp(r1 * t) - r1 * math.exp(r2 * t)) / (r1 - r2)


class Spring:
    """命名弹簧预设。call(t) → 0..1 单位阶跃响应；duration 为收敛到 0.2% 所需秒数。"""

    def __init__(self, response, damping, name=""):
        self.response = float(response)
        self.damping = float(damping)
        self.name = name
        self._duration = None

    def __call__(self, t):
        return spring_unit(t, self.response, self.damping)

    @property
    def duration(self):
        if self._duration is None:
            d = 0.0
            steps = 240
            t = 0.0
            limit = 3.0
            while t < limit:
                if abs(spring_unit(t, self.response, self.damping) - 1.0) > 0.002:
                    d = t
                t += 1.0 / steps
            self._duration = max(0.12, d + 1.0 / steps)
        return self._duration

    def progress(self, t):
        """归一化时间进度 0..1（t/duration）。"""
        return clamp(t / self.duration)


# 命名预设
SPRINGS = {
    "flight_in":        Spring(0.44, 0.80, "flight_in"),   # 胶囊从 orb 飞入
    "flight_out":       Spring(0.32, 0.88, "flight_out"), # 收回 orb
    "pill_materialize": Spring(0.30, 0.80, "pill_materialize"),           # 物化淡入
    "pill_landing":     Spring(0.40, 0.78, "pill_landing"),                   # 落位/展开卡
    "pill_bounce":      Spring(0.34, 0.62, "pill_bounce"),                    # 提交弹跳
    "pill_recoil":      Spring(0.26, 0.86, "pill_recoil"),                    # 急停回弹
    "voice_reveal":     Spring(0.36, 0.82, "voice_reveal"),               # 语音条出现
}


def spring_of(name):
    return SPRINGS.get(name, SPRINGS["flight_in"])


def bounce_offset(t, amp=6.0, duration=0.42, upward=True):
    """提交 / 急停时的位移脉冲：t=0 与 t>=duration 都为 0，中间单峰阻尼振荡。
    upward=True 返回负值（屏幕坐标向上），否则正值。"""
    if t <= 0.0 or t >= duration:
        return 0.0
    k = t / float(duration)
    env = math.exp(-3.2 * k) * (1.0 - k) ** 2
    v = amp * env * math.sin(math.pi * 2.0 * k)
    return -v if upward else v


# ---------------------------------------------------------------- 语音时间常数 + 电平包络
# 单位：秒 / 采样数 / 阈值
BLOSSOM_TIMING = {
    "speaking_threshold": 0.06,       # 判定「正在说话」的语音电平阈值
    "noise_rise_during_speech": 1.6,  # 说话期间噪声底抬升倍率（避免句尾掉得太快）
    "fft_window": 1024,               # 电平计的 FFT 窗
    "meter_attack": 0.06,             # 电平上升时间常数（s）
    "meter_release": 0.28,            # 电平回落时间常数（s）
    "idle_threshold": 0.03,           # 静音阈值
    "fade_in": 0.30,                  # 语音激活淡入（s）
    "fade_out": 0.45,                 # 语音退出淡出（s）
}


class Meter:
    """非对称 attack/release 电平包络。"""

    def __init__(self, attack=None, release=None, value=0.0):
        self.attack = float(BLOSSOM_TIMING["meter_attack"] if attack is None else attack)
        self.release = float(BLOSSOM_TIMING["meter_release"] if release is None else release)
        self.value = float(value)

    def step(self, x, dt):
        x = clamp(float(x))
        dt = max(0.0, float(dt))
        if dt <= 0.0:
            return self.value
        target_tc = self.attack if x > self.value else self.release
        a = 1.0 - math.exp(-dt / max(1e-4, target_tc))
        self.value += (x - self.value) * a
        self.value = clamp(self.value)
        return self.value

    def reset(self, value=0.0):
        self.value = clamp(float(value))
        return self.value


class SpeechDriver:
    """语音聆听时的程序化音节包络 + 积分语音相位。

    输入是归一化监听电平 voice(0..1)；输出：
      level(t)   音节包络 0..1（多正弦叠加 + 停顿，像说话节奏；由 Meter 平滑后再用）
      phase(t)   积分相位：idle 时缓慢爬行，voice/speech 越高推进越快
    确定性：同一 t 返回同一值（可测试、可复现）。
    """

    def __init__(self, idle_rate=0.45, voice_rate=2.4, response=1.0):
        self.idle_rate = float(idle_rate)
        self.voice_rate = float(voice_rate)
        self.response = float(response)
        self._last_t = 0.0
        self._phase = 0.0
        self._level = 0.0

    def _syllable(self, t):
        # 4 个不同频率的「音节」包络 + 轻微停顿（非周期性但平滑）
        a = 0.5 + 0.5 * math.sin(t * 7.3 + 0.4)
        b = 0.5 + 0.5 * math.sin(t * 11.1 + 1.7)
        c = 0.5 + 0.5 * math.sin(t * 3.7 + 2.9)
        raw = (a * 0.55 + b * 0.30 + c * 0.35)
        gate = smoothstep(0.32, 0.58, 0.5 + 0.5 * math.sin(t * 2.1 + 0.8))
        return clamp(raw * (0.35 + 0.65 * gate))

    def step(self, t, voice=0.0, dt=None):
        """推进到时刻 t（连续时间），返回 (level, phase)。voice=0..1 语音激活电平。"""
        v = clamp(float(voice))
        if dt is None:
            dt = max(0.0, min(0.25, float(t) - self._last_t)) if t >= self._last_t else 0.0
        self._last_t = float(t)
        rate = self.idle_rate + (self.voice_rate - self.idle_rate) * v
        self._phase = (self._phase + rate * dt) % 4096.0
        target = self._syllable(t) * v if v > 0.0 else 0.0
        self._level = target
        return self._level, self._phase

    def phase(self, t, voice=0.0, dt=None):
        return self.step(t, voice, dt)[1]

    def level(self, t, voice=0.0):
        return clamp(self._syllable(t) * clamp(float(voice)) * self.response)


# ---------------------------------------------------------------- 动画帧间隔
FPS_TICK_MS = 90          # orb 连续渲染（≈11fps，参考 Blossom 是慢速呼吸/流动）
FPS_FLIGHT_MS = 16        # 窗口/胶囊弹簧飞行动画帧间隔（≈60fps）
