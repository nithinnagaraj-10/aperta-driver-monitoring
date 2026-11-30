"""Adaptive per-driver eye model: different eye shapes, asymmetry, pose and blendshapes."""
import unittest

from adaptive import AdaptiveEyeModel, PoseBaselineLearner
from config import AdaptiveEyeConfig, DrowsinessConfig
from drowsiness import DrowsinessDetector
from tests.helpers import make_measurement

FPS = 20


def run(model, det, seq, t0=0.0):
    """seq: list of (seconds, kwargs for make_measurement). Returns (t_end, list of states)."""
    t, states = t0, []
    for dur, kw in seq:
        extra = kw.pop("_blink", None) if isinstance(kw, dict) else None
        for _ in range(int(dur * FPS)):
            m = make_measurement(**kw)
            if extra is not None:
                m.blink_left = m.blink_right = extra
            sig = model.update(t, m, 0.0, kw.get("pitch", 0.0))
            states.append((sig, det.update(t, sig.openness, m.mar, (sig.closed_threshold, sig.open_threshold))))
            t += 1 / FPS
        if extra is not None:
            kw["_blink"] = extra
    return t, states


def blinks(ear_open, ear_closed, n=6, **kw):
    """n cycles of 4.7 s open + 0.15 s blink."""
    seq = []
    for _ in range(n):
        seq += [(4.7, {"ear": ear_open, **kw}), (0.15, {"ear": ear_closed, **kw})]
    return seq


class TestAdaptiveEyeModel(unittest.TestCase):
    def setUp(self):
        self.cfg = AdaptiveEyeConfig()
        self.dcfg = DrowsinessConfig()

    def new(self):
        return AdaptiveEyeModel(self.cfg, self.dcfg), DrowsinessDetector(self.dcfg)

    def test_narrow_eyes_are_not_permanently_closed(self):
        """Open EAR 0.17 is below the classic fixed 0.20 threshold - a fixed system says 'closed' forever."""
        model, det = self.new()
        t, states = run(model, det, blinks(0.17, 0.04) + [(1.0, {"ear": 0.17})])
        self.assertFalse(any(st.prolonged_closure for _, st in states), "no false alarm, even at the start")
        sig, st = states[-1]
        self.assertEqual(sig.mode, "adaptive")
        self.assertFalse(st.eyes_closed)
        self.assertFalse(st.prolonged_closure)
        self.assertGreater(sig.openness, 0.8)
        self.assertLess(sig.ear_threshold, 0.17)
        # ... and a real closure is still detected for this driver
        t, states = run(model, det, [(2.0, {"ear": 0.04})], t)
        self.assertTrue(states[-1][1].prolonged_closure)

    def test_wide_eyes_detect_half_closure(self):
        """Open EAR 0.40: a droop to 0.19 is clearly closing for this driver (fixed 0.20 would miss it)."""
        model, det = self.new()
        t, _ = run(model, det, blinks(0.40, 0.06))
        t, states = run(model, det, [(2.0, {"ear": 0.17})], t)
        self.assertTrue(states[-1][1].eyes_closed)
        self.assertTrue(states[-1][1].prolonged_closure)

    def test_learning_ignores_turned_head(self):
        model, _ = self.new()
        m = make_measurement(ear=0.30)
        for i in range(200):
            model.update(i / FPS, m, rel_yaw=45.0, rel_pitch=0.0)   # looking at a mirror
        self.assertEqual(model.last.samples, 0)
        self.assertIn(model.last.mode, ("default", "learning"))

    def test_pitch_compensation(self):
        model, _ = self.new()
        for i in range(200):
            model.update(i / FPS, make_measurement(ear=0.30), 0.0, 0.0)
        level = model.update(10.0, make_measurement(ear=0.22), 0.0, 0.0).openness
        compensated = model.update(10.05, make_measurement(ear=0.22), 0.0, 25.0).openness
        self.assertGreater(compensated, level)

    def test_calibration_bounds_drift(self):
        """A drowsy driver's droopy eyes must not become the new 'normal open'."""
        model, _ = self.new()
        model.seed(0.32, 0.32)
        for i in range(1200):
            model.update(i / FPS, make_measurement(ear=0.18), 0.0, 0.0)
        sig = model.last
        self.assertGreaterEqual(sig.open_ear_left, 0.32 * (1 - self.cfg.max_drift) - 1e-6)
        self.assertEqual(sig.mode, "calibrated")
        self.assertLess(sig.openness, 0.7)

    def test_blendshape_fusion_used_when_informative(self):
        model, _ = self.new()
        seq = []
        for _ in range(6):
            seq += [(4.7, {"ear": 0.28, "_blink": 0.05}), (0.15, {"ear": 0.05, "_blink": 0.95})]
        run(model, DrowsinessDetector(self.dcfg), seq)
        m = make_measurement(ear=0.28)
        m.blink_left = m.blink_right = 0.9          # geometry says open, learned model says closing
        fused = model.update(100.0, m, 0.0, 0.0).openness
        m.blink_left = m.blink_right = 0.05
        agree = model.update(100.05, m, 0.0, 0.0).openness
        self.assertLess(fused, agree - 0.2)

    def test_fallback_matches_config_threshold(self):
        model, _ = self.new()
        sig = model.update(0.0, make_measurement(ear=0.30), 0.0, 0.0)
        self.assertAlmostEqual(sig.ear_threshold, self.dcfg.ear_closed, places=3)


class TestPoseLearner(unittest.TestCase):
    def test_median_ignores_mirror_checks(self):
        p = PoseBaselineLearner(history_s=60, sample_hz=5, min_samples=25)
        t = 0.0
        for i in range(300):
            yaw = 40.0 if i % 10 == 0 else 12.0     # camera mounted off-centre; 10 % mirror glances
            p.add(t, yaw, -4.0)
            t += 0.2
        self.assertTrue(p.ready)
        yaw, pitch = p.baseline()
        self.assertAlmostEqual(yaw, 12.0, places=3)
        self.assertAlmostEqual(pitch, -4.0, places=3)


if __name__ == "__main__":
    unittest.main()
