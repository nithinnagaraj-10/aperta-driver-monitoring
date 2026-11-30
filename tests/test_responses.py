"""Driver response intelligence."""
import os
import tempfile
import unittest

from alerts import AlertManager, EventType
from config import AlertConfig, ResponseConfig
from logger import EventLogger
from responses import ResponseTracker, summarize

AWAY = EventType.LOOKING_AWAY
PEC = EventType.PROLONGED_EYE_CLOSURE


class Rig:
    def __init__(self, logger=None, sid=None):
        self.m = AlertManager(AlertConfig(cooldown_s=0, merge_gap_s=1, escalate_after_s=5))
        self.r = ResponseTracker(ResponseConfig(ignore_after_s=10, follow_s=10, relapse_s=60), logger)
        self.r.reset(sid)
        self.t = 0.0

    def run(self, seconds, conds, safety):
        end = self.t + seconds
        while self.t < end - 1e-9:
            self.m.update(self.t, self.t, conds)
            self.r.update(self.t, self.m.open_events, safety)
            self.t += 0.1


class TestResponses(unittest.TestCase):
    def test_self_correction_and_improvement(self):
        g = Rig()
        g.run(5, {}, 95)
        g.run(2.0, {AWAY: {}}, 40)                 # looked away, came back after ~2 s
        g.run(15, {}, 95)
        rec = g.r.done[0]
        self.assertEqual(rec.outcome, "self_corrected")
        self.assertAlmostEqual(rec.response_s, 2.0, delta=0.2)
        self.assertFalse(rec.ignored)
        self.assertTrue(rec.improved)

    def test_acknowledged(self):
        g = Rig()
        g.run(1, {PEC: {"closure_s": 1.6}}, 20)
        g.m.acknowledge(g.t)
        g.r.acknowledge(g.t)
        g.run(1, {}, 90)
        g.run(12, {}, 90)
        self.assertEqual(g.r.done[0].outcome, "acknowledged")
        self.assertAlmostEqual(g.r.done[0].response_s, 1.0, delta=0.2)

    def test_ignored_escalation_and_relapse(self):
        g = Rig()
        g.run(7, {AWAY: {}}, 30)                    # escalates to critical at 5 s with no response
        g.run(12, {}, 50)
        g.run(1, {AWAY: {}}, 30)                    # same problem again within a minute
        g.run(12, {}, 50)
        first, second = g.r.done
        self.assertTrue(first.ignored)
        self.assertTrue(first.escalated)
        self.assertEqual(first.peak_level, "critical")
        self.assertFalse(first.improved)            # safety stayed at 50 afterwards
        self.assertTrue(second.relapsed)
        self.assertEqual(g.r.recent_ignored(g.t), 1)
        st = g.r.stats()
        self.assertEqual((st["alerts"], st["ignored"], st["relapsed"]), (2, 1, 1))
        self.assertLess(st["responsiveness"], 80)

    def test_session_end_marks_unresolved_and_persists(self):
        with tempfile.TemporaryDirectory() as d:
            lg = EventLogger(os.path.join(d, "t.db"))
            sid = lg.start_session("A", "0", {})
            g = Rig(lg, sid)
            g.run(3, {AWAY: {}}, 30)
            g.r.close(g.t)
            rows = lg.responses_for(sid)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["outcome"], "unresolved")
            self.assertEqual(summarize(rows)["alerts"], 1)
            lg.close()

    def test_voice_acknowledgement_counted(self):
        g = Rig()
        g.run(1, {PEC: {"closure_s": 1.6}}, 20)
        g.r.acknowledge(g.t, "voice")
        g.run(13, {}, 90)
        self.assertEqual(g.r.done[0].outcome, "acknowledged_voice")
        st = g.r.stats()
        self.assertEqual((st["acknowledged"], st["by_voice"]), (1, 1))

    def test_empty_summary(self):
        self.assertIsNone(summarize([])["responsiveness"])


if __name__ == "__main__":
    unittest.main()
