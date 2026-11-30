"""Timing, state transitions and recovery of the drowsiness detector."""
import unittest

from config import DrowsinessConfig
from drowsiness import DrowsinessDetector

OPEN, CLOSED = 0.30, 0.10


def feed(det, t0, t1, fps=30.0, ear=OPEN, mar=0.05):
    """Feed constant values from t0 (inclusive) to t1 (exclusive). Returns (state, next_t)."""
    t = t0
    state = det.state
    step = 1.0 / fps
    while t < t1 - 1e-9:
        state = det.update(t, ear, mar)
        t += step
    return state, t


class TestEyeClosure(unittest.TestCase):
    def setUp(self):
        self.d = DrowsinessDetector(DrowsinessConfig(), face_lost_grace_s=1.0)

    def test_open_eyes_no_alerts(self):
        s, _ = feed(self.d, 0, 10)
        self.assertFalse(s.eyes_closed)
        self.assertFalse(s.prolonged_closure)
        self.assertEqual(s.blink_count, 0)

    def test_short_blink_counted_not_alerted(self):
        _, t = feed(self.d, 0, 1)
        s, t = feed(self.d, t, t + 0.2, ear=CLOSED)
        self.assertTrue(s.eyes_closed)
        self.assertFalse(s.prolonged_closure)
        s, _ = feed(self.d, t, t + 1)
        self.assertEqual(s.blink_count, 1)
        self.assertEqual(s.long_blink_count, 0)
        self.assertFalse(s.prolonged_closure)

    def test_long_blink(self):
        _, t = feed(self.d, 0, 1)
        _, t = feed(self.d, t, t + 0.9, ear=CLOSED)
        s, _ = feed(self.d, t, t + 0.5)
        self.assertEqual(s.long_blink_count, 1)
        self.assertFalse(s.prolonged_closure)

    def test_prolonged_closure_uses_time(self):
        _, t = feed(self.d, 0, 1)
        s, t2 = feed(self.d, t, t + 1.4, ear=CLOSED)
        self.assertFalse(s.prolonged_closure, "must not fire before 1.5 s")
        s, t3 = feed(self.d, t2, t + 1.6, ear=CLOSED)
        self.assertTrue(s.prolonged_closure)
        self.assertGreaterEqual(s.closure_duration, 1.5)
        # recovery as soon as the eyes open
        s, _ = feed(self.d, t3, t3 + 0.1)
        self.assertFalse(s.prolonged_closure)
        self.assertFalse(s.eyes_closed)
        self.assertEqual(s.blink_count, 0, "a prolonged closure is not a blink")

    def test_frame_rate_independent(self):
        results = []
        for fps in (10, 30, 60):
            d = DrowsinessDetector(DrowsinessConfig())
            _, t = feed(d, 0, 1, fps=fps)
            s, _ = feed(d, t, t + 1.6, fps=fps, ear=CLOSED)
            results.append(s.prolonged_closure)
        self.assertEqual(results, [True, True, True])

    def test_hysteresis_prevents_flicker(self):
        # EAR wobbling between the two thresholds after closing keeps the eye closed
        _, t = feed(self.d, 0, 1)
        self.d.update(t, 0.15)
        for i in range(10):
            s = self.d.update(t + 0.03 * (i + 1), 0.21 if i % 2 else 0.19)
        self.assertTrue(s.eyes_closed)
        self.assertEqual(s.blink_count, 0)

    def test_face_loss_aborts_closure_without_blink(self):
        _, t = feed(self.d, 0, 1)
        _, t = feed(self.d, t, t + 0.3, ear=CLOSED)
        s = self.d.update(t, None)
        self.assertTrue(s.eyes_closed, "short dropout keeps state")
        s = self.d.update(t + 1.2, None)
        self.assertFalse(s.eyes_closed)
        self.assertFalse(s.face_present)
        self.assertEqual(s.blink_count, 0)

    def test_calibrated_thresholds(self):
        self.d.set_baseline(0.40)
        closed, opened = self.d.thresholds
        self.assertAlmostEqual(closed, 0.28)
        self.assertAlmostEqual(opened, 0.32)
        self.d.set_baseline(None)
        self.assertEqual(self.d.thresholds, (0.20, 0.23))


class TestRollingIndicators(unittest.TestCase):
    def test_perclos(self):
        d = DrowsinessDetector(DrowsinessConfig(window_s=10, min_window_coverage=0.5))
        t = 0.0
        # 10 cycles of 0.8 s open + 0.2 s closed -> ~20 % closed
        for _ in range(10):
            _, t = feed(d, t, t + 0.8)
            _, t = feed(d, t, t + 0.2, ear=CLOSED)
        s = d.state
        self.assertAlmostEqual(s.perclos, 0.2, delta=0.04)
        self.assertGreater(s.window_coverage, 0.9)
        self.assertIn("high_perclos", s.warning_reasons)
        self.assertTrue(s.drowsiness_warning)

    def test_perclos_needs_coverage(self):
        d = DrowsinessDetector(DrowsinessConfig(window_s=60, min_window_coverage=0.5))
        _, t = feed(d, 0, 2)
        s, _ = feed(d, t, t + 1.4, ear=CLOSED)          # high perclos but only 3 s of data
        self.assertFalse(s.drowsiness_warning)

    def test_long_blinks_warning_and_recovery(self):
        cfg = DrowsinessConfig(long_blinks_threshold=3, window_s=30, warning_recovery_s=5)
        d = DrowsinessDetector(cfg)
        t = 0.0
        for _ in range(3):
            _, t = feed(d, t, t + 2)
            _, t = feed(d, t, t + 0.8, ear=CLOSED)
        s, t = feed(d, t, t + 0.5)
        self.assertTrue(s.drowsiness_warning)
        self.assertIn("frequent_long_blinks", s.warning_reasons)
        # long blinks age out of the 30 s window, then 5 s recovery is needed
        s, t = feed(d, t, t + 30)
        self.assertFalse(s.drowsiness_warning)

    def test_warning_holds_during_recovery_period(self):
        cfg = DrowsinessConfig(long_blinks_threshold=1, window_s=5, warning_recovery_s=10)
        d = DrowsinessDetector(cfg)
        _, t = feed(d, 0, 1)
        _, t = feed(d, t, t + 0.8, ear=CLOSED)
        s, t = feed(d, t, t + 6)                        # blink has left the window
        self.assertEqual(s.warning_reasons, ())
        self.assertTrue(s.drowsiness_warning, "still inside the recovery period")
        s, t = feed(d, t, t + 10)
        self.assertFalse(s.drowsiness_warning)

    def test_yawn_detection(self):
        d = DrowsinessDetector(DrowsinessConfig(yawn_min_s=1.5))
        _, t = feed(d, 0, 1)
        s, t = feed(d, t, t + 1.0, mar=0.8)
        self.assertFalse(s.yawning, "too short")
        s, t = feed(d, t, t + 1.0, mar=0.8)
        self.assertTrue(s.yawning)
        self.assertEqual(s.yawn_count, 1)
        s, t = feed(d, t, t + 1.0, mar=0.1)
        self.assertFalse(s.yawning)
        self.assertEqual(s.yawn_count, 1, "one long yawn counts once")

    def test_talking_is_not_yawning(self):
        d = DrowsinessDetector(DrowsinessConfig())
        t = 0.0
        for _ in range(20):                              # mouth opening/closing quickly
            _, t = feed(d, t, t + 0.3, mar=0.7)
            _, t = feed(d, t, t + 0.3, mar=0.2)
        self.assertEqual(d.state.yawn_count, 0)

    def test_blink_rate(self):
        d = DrowsinessDetector(DrowsinessConfig(window_s=60))
        t = 0.0
        for _ in range(15):                              # one blink every 4 s for 60 s
            _, t = feed(d, t, t + 3.85)
            _, t = feed(d, t, t + 0.15, ear=CLOSED)
        s, _ = feed(d, t, t + 0.1)
        self.assertAlmostEqual(s.blinks_per_min, 15, delta=1.5)
        self.assertAlmostEqual(s.mean_blink_duration, 0.15, delta=0.05)


if __name__ == "__main__":
    unittest.main()
