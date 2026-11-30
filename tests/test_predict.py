"""Predictive drowsiness: personal baseline, trend slope and early warning."""
import unittest

from config import DrowsinessConfig, PredictionConfig
from drowsiness import DrowsinessDetector
from predict import FatiguePredictor, NodDetector

FPS = 10


def drive(det, pred, t, seconds, blink_dur, period=4.0, pitch=0.0):
    """Eyes open except one blink of `blink_dur(t)` seconds every `period` seconds."""
    end = t + seconds
    states = []
    while t < end:
        phase = t % period
        closed = phase < blink_dur(t)
        st = det.update(t, 0.08 if closed else 0.30)
        pred.observe_frame(t, pitch)
        states.append((t, st, pred.update(t, st, True)))
        t += 1 / FPS
    return t, states


class TestFatiguePredictor(unittest.TestCase):
    def setUp(self):
        self.det = DrowsinessDetector(DrowsinessConfig())
        self.pred = FatiguePredictor(PredictionConfig())

    def test_alert_driver_stays_stable(self):
        t, _ = drive(self.det, self.pred, 0.0, 180, lambda t: 0.15)
        self.assertTrue(self.pred.state.ready)
        t, states = drive(self.det, self.pred, t, 420, lambda t: 0.15)
        self.assertFalse(any(tr.early_warning for _, _, tr in states))
        self.assertIn(states[-1][2].state, ("stable",))
        self.assertLess(states[-1][2].score, 10)

    def test_gradual_fatigue_warns_before_drowsiness_thresholds(self):
        t0, _ = drive(self.det, self.pred, 0.0, 180, lambda t: 0.15)
        # blinks lengthen from 0.15 s to 0.48 s over 6 minutes - never a "long blink" (>= 0.5 s)
        ramp = lambda t: 0.15 + 0.33 * min(1.0, (t - t0) / 360.0)
        t, states = drive(self.det, self.pred, t0, 420, ramp)
        warned = [x for x, st, tr in states if tr.early_warning]
        classic = [x for x, st, tr in states if st.drowsiness_warning]
        self.assertTrue(warned, "trend predictor must warn")
        self.assertTrue(not classic or warned[0] < classic[0], "and before the classic warning")
        last = states[-1][2]
        self.assertGreater(last.factors["blink_duration"], 15)
        proj = last.projection
        self.assertEqual(proj[0][0], 0.0)
        self.assertEqual(len(proj), 11)
        self.assertGreaterEqual(proj[10][1], proj[0][1], "rising trend projects upward")
        from predict import project
        mid = project(40.0, 1.0, 3.0, 0.8, 300)
        widths = [hi - lo for _, _, lo, hi in mid]
        self.assertTrue(all(b > a for a, b in zip(widths, widths[1:])), "uncertainty widens with time")
        self.assertGreater(project(40.0, 1.0, 3.0, 0.2, 300)[5][3], mid[5][3], "lower confidence -> wider band")
        self.assertTrue(all(0 <= lo <= m <= hi <= 100 for _, m, lo, hi in proj))
        rising = [tr for _, _, tr in states if tr.state == "rising"]
        self.assertTrue(rising and any(tr.minutes_to_drowsy is not None for tr in rising))

    def test_drowsy_start_is_not_learned_as_normal(self):
        drive(self.det, self.pred, 0.0, 200, lambda t: 0.6, period=3.0)    # long blinks from the start
        self.assertFalse(self.pred.state.ready)

    def test_stored_baseline_skips_learning(self):
        self.pred.set_baseline({"blink_dur": 0.15, "blink_rate": 15, "perclos": 0.04, "long_blinks": 0,
                                "yawns": 0, "nods": 0})
        _, states = drive(self.det, self.pred, 0.0, 40, lambda t: 0.15)
        self.assertTrue(states[-1][2].ready)


class TestNods(unittest.TestCase):
    def test_nod_vs_looking_down(self):
        n = NodDetector(12)
        t = 0.0
        for pitch, dur in ((0, 1), (20, 0.8), (0, 1), (25, 6.0), (0, 1)):   # one nod, one long look down
            for _ in range(int(dur * FPS)):
                n.update(t, pitch)
                t += 1 / FPS
        self.assertEqual(n.count_since(0), 1)


if __name__ == "__main__":
    unittest.main()
