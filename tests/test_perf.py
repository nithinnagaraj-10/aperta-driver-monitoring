"""Performance and detection-reliability monitor."""
import unittest

import numpy as np

from perf import PerfMonitor, _rss_mb
from tests.helpers import make_measurement


class TestPerf(unittest.TestCase):
    def test_stages_latency_and_resources(self):
        p = PerfMonitor()
        for _ in range(50):
            p.stage("face", 0.004)
            p.stage("decide", 0.001)
            p.frame_done(0.006)
        s = p.summarize(0.0, 120, 50, "ok")
        self.assertAlmostEqual(s["stages_ms"]["face"], 4.0, places=1)
        self.assertAlmostEqual(s["latency_ms"], 6.0, places=1)
        self.assertIsNotNone(s["latency_p95_ms"])
        self.assertGreaterEqual(s["cpu_pct"], 0)
        mem = _rss_mb()
        self.assertTrue(mem["peak_mb"] is None or mem["peak_mb"] > 1)
        self.assertIs(p.summarize(0.5, 120, 50, "ok"), s, "cached within a second")

    def feed(self, p, seconds, jitter_px=0.0, face=True, eye_conf=1.0, t0=0.0):
        rng = np.random.default_rng(0)
        t = t0
        while t < t0 + seconds:
            m = make_measurement(ear=0.3) if face else None
            if m is not None and jitter_px:
                m.landmarks_px = m.landmarks_px + rng.normal(0, jitter_px, m.landmarks_px.shape)
            p.observe(t, m, eye_conf if face else None, 3.0 if face else None)
            t += 0.1
        return t

    def test_reliability_good_vs_bad(self):
        good = PerfMonitor()
        t = self.feed(good, 10)
        r = good.reliability(t, 120, 50)
        self.assertGreaterEqual(r["score"], 85)
        shaky = PerfMonitor()
        t = self.feed(shaky, 10, jitter_px=8.0, eye_conf=0.4)
        r2 = shaky.reliability(t, 30, 10)                       # dark, flat, jittery tracking
        self.assertLess(r2["score"], 50)
        self.assertIn(r2["weakest"], ("tracking_stability", "lighting", "eye_measurement"))

    def test_degraded_needs_persistence(self):
        p = PerfMonitor()
        t = self.feed(p, 10, face=False)
        self.assertFalse(p.summarize(t, 120, 50, "ok")["degraded"])      # low, but only just
        self.assertTrue(p.summarize(t + 3.5, 120, 50, "ok")["degraded"])  # still low 3 s later


if __name__ == "__main__":
    unittest.main()
