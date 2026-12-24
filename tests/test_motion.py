# -*- coding: utf-8 -*-
"""motion 原语测试：弹簧 / 缓动 / 包络 / 语音驱动 / 语音提示音资源。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import motion as om  # noqa: E402
import voice  # noqa: E402


class TestSpring(unittest.TestCase):
    def test_endpoints(self):
        for name in om.SPRINGS:
            sp = om.spring_of(name)
            self.assertAlmostEqual(sp(0.0), 0.0, places=6)
            self.assertLess(abs(sp(5.0) - 1.0), 0.01, name)

    def test_underdamped_overshoots(self):
        vals = [om.spring_unit(i / 240.0, 0.34, 0.62) for i in range(0, 240)]
        self.assertGreater(max(vals), 1.02)   # PillBounce 预设应有过冲
        self.assertGreater(min(vals), -0.35)

    def test_critically_damped_no_overshoot(self):
        vals = [om.spring_unit(i / 120.0, 0.4, 1.0) for i in range(1, 300)]
        self.assertLessEqual(max(vals), 1.0001)
        self.assertGreater(min(vals), 0.0)

    def test_overdamped_slow_no_overshoot(self):
        vals = [om.spring_unit(i / 120.0, 0.4, 1.8) for i in range(1, 400)]
        self.assertLessEqual(max(vals), 1.0001)
        self.assertGreater(min(vals), -0.01)

    def test_duration_and_progress(self):
        for name, sp in om.SPRINGS.items():
            self.assertGreater(sp.duration, 0.1, name)
            self.assertLess(sp.duration, 2.0, name)
            self.assertEqual(sp.progress(0.0), 0.0)
            self.assertEqual(sp.progress(sp.duration * 2), 1.0)

    def test_spring_of_fallback(self):
        self.assertIs(om.spring_of("nope"), om.SPRINGS["flight_in"])


class TestEasingPulse(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(om.clamp(-1), 0.0)
        self.assertEqual(om.clamp(2), 1.0)
        self.assertEqual(om.lerp(2, 4, 0.5), 3.0)
        self.assertEqual(om.smoothstep(0, 1, 0), 0.0)
        self.assertEqual(om.smoothstep(0, 1, 1), 1.0)
        self.assertAlmostEqual(om.ease_out_cubic(0.5), 0.875)
        self.assertAlmostEqual(om.ease_in_out_cubic(0.5), 0.5)
        self.assertGreater(om.ease_in_out_cubic(0.25), 0.0)

    def test_decay(self):
        self.assertEqual(om.decay(0, 0.3), 1.0)
        self.assertAlmostEqual(om.decay(0.3, 0.3), 0.36787944, places=5)
        self.assertLess(om.decay(2.0, 0.3), 0.01)

    def test_bounce_offset_shape(self):
        for upward in (True, False):
            self.assertEqual(om.bounce_offset(0.0, 6.0, 0.4, upward), 0.0)
            self.assertEqual(om.bounce_offset(0.4, 6.0, 0.4, upward), 0.0)
            self.assertEqual(om.bounce_offset(0.6, 6.0, 0.4, upward), 0.0)
            mid = [om.bounce_offset(i / 100.0 * 0.4, 6.0, 0.4, upward) for i in range(1, 100)]
            self.assertLessEqual(max(abs(v) for v in mid), 6.0)
            self.assertGreater(max(abs(v) for v in mid), 0.2)
            if upward:
                self.assertLess(min(mid), 0.0)
            else:
                self.assertGreater(max(mid), 0.0)


class TestBlossomTimingMeter(unittest.TestCase):
    def test_timing_fields(self):
        for k in ("speaking_threshold", "noise_rise_during_speech", "fft_window", "meter_attack",
                  "meter_release", "idle_threshold", "fade_in", "fade_out"):
            self.assertIn(k, om.BLOSSOM_TIMING)

    def test_meter_attack_faster_than_release(self):
        m = om.Meter(attack=0.05, release=0.4)
        up = [m.step(1.0, 0.05) for _ in range(4)]
        self.assertGreater(up[-1], 0.5)
        m2 = om.Meter(attack=0.05, release=0.4)
        m2.reset(1.0)
        down = [m2.step(0.0, 0.05) for _ in range(4)]
        self.assertLess(down[-1], 0.9)
        self.assertGreater(down[-1], up[-1] - 1.0)
        # 同 dt 下上升增益 > 下降幅度
        self.assertGreater(up[0], 1.0 - down[0])

    def test_meter_clamped_and_zero_dt(self):
        m = om.Meter()
        self.assertEqual(m.step(5.0, 0.0), 0.0)
        for _ in range(50):
            m.step(1.0, 0.1)
        self.assertLessEqual(m.value, 1.0)
        self.assertGreater(m.value, 0.99)
        m.reset(0.0)
        self.assertEqual(m.value, 0.0)


class TestSpeechDriver(unittest.TestCase):
    def test_level_range_and_voice_gate(self):
        sd = om.SpeechDriver()
        vals = [sd.level(i / 40.0, 1.0) for i in range(240)]
        self.assertTrue(all(0.0 <= v <= 1.0 for v in vals))
        self.assertGreater(max(vals), 0.2)
        self.assertEqual(sd.level(1.23, 0.0), 0.0)

    def test_phase_advances_faster_with_voice(self):
        a = om.SpeechDriver(idle_rate=0.4, voice_rate=2.0)
        b = om.SpeechDriver(idle_rate=0.4, voice_rate=2.0)
        pa = 0.0
        for i in range(1, 30):
            pa = a.phase(i * 0.05, 0.0, 0.05)
        pb = 0.0
        for i in range(1, 30):
            pb = b.phase(i * 0.05, 1.0, 0.05)
        self.assertGreater(pb, pa * 2.0)
        self.assertGreater(pa, 0.0)

    def test_deterministic_level(self):
        sd = om.SpeechDriver()
        self.assertEqual(sd.level(2.5, 0.8), sd.level(2.5, 0.8))
        lv, ph = sd.step(0.1, 1.0, 0.1)
        self.assertTrue(0.0 <= lv <= 1.0)
        self.assertGreaterEqual(ph, 0.0)


class TestVoiceCues(unittest.TestCase):
    def test_cue_assets_exist(self):
        for name in ("start", "end"):
            p = voice.cue_path(name)
            self.assertTrue(os.path.isfile(p), p)
            self.assertGreater(os.path.getsize(p), 10000)
            self.assertTrue(p.endswith(".wav"))

    def test_cue_path_unknown(self):
        self.assertEqual(voice.cue_path("nope"), "")

    def test_cancel_listen_noop(self):
        # 没有进行中的聆听时应安全返回 False
        self.assertFalse(voice.cancel_listen())

    def test_layered_module_api(self):
        import layered
        self.assertTrue(callable(getattr(layered, "LayeredWindow", None)))
        self.assertTrue(hasattr(layered, "ULW_ALPHA"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
