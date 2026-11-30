"""Event lifecycle, cooldown, merge gap, escalation, acknowledge and priority."""
import unittest

from alerts import AlertManager, EventType
from config import AlertConfig

PEC = EventType.PROLONGED_EYE_CLOSURE
AWAY = EventType.LOOKING_AWAY
FACE = EventType.FACE_NOT_VISIBLE


def drive(m, t0, t1, conds, fps=10):
    out, t = [], t0
    while t < t1 - 1e-9:
        out += m.update(t, 1000 + t, conds)
        t += 1 / fps
    return out, t


class TestAlertManager(unittest.TestCase):
    def setUp(self):
        self.cfg = AlertConfig(cooldown_s=10, merge_gap_s=2, escalate_after_s=5, ack_silence_s=15)
        self.m = AlertManager(self.cfg)

    def kinds(self, trs):
        return [(tr.kind, tr.event.event_type) for tr in trs]

    def test_one_event_per_episode(self):
        trs, t = drive(self.m, 0, 4, {PEC: {"closure_s": 1.6}})
        self.assertEqual(self.kinds(trs), [("started", PEC)])
        trs, t = drive(self.m, t, t + 3, {})
        self.assertEqual(self.kinds(trs), [("ended", PEC)])
        ev = trs[0].event
        self.assertAlmostEqual(ev.duration, 3.9, delta=0.15)
        self.assertAlmostEqual(trs[0].end_wall - ev.start_wall, ev.duration, places=6)

    def test_merge_gap_prevents_duplicates(self):
        trs1, t = drive(self.m, 0, 2, {AWAY: {}})
        trs2, t = drive(self.m, t, t + 1, {})            # 1 s gap < merge_gap
        trs3, t = drive(self.m, t, t + 2, {AWAY: {}})
        self.assertEqual(len(trs1 + trs2 + trs3), 1)      # just the single start
        trs4, _ = drive(self.m, t, t + 3, {})
        self.assertEqual(self.kinds(trs4), [("ended", AWAY)])

    def test_evidence_keeps_peak(self):
        self.m.update(0, 0, {PEC: {"closure_s": 1.5}})
        self.m.update(0.1, 0.1, {PEC: {"closure_s": 3.2}})
        self.m.update(0.2, 0.2, {PEC: {"closure_s": 0.4}})
        self.assertEqual(self.m.open_events[PEC].evidence["closure_s"], 3.2)

    def test_alarm_stops_on_recovery(self):
        drive(self.m, 0, 1, {PEC: {}})
        self.assertEqual(self.m.alarm_level(1), "critical")
        self.m.update(1.1, 1.1, {})
        self.assertIsNone(self.m.alarm_level(1.1))

    def test_cooldown_suppresses_repeat_alarm_but_logs_event(self):
        drive(self.m, 0, 1, {AWAY: {}})
        self.assertEqual(self.m.alarm_level(0.9), "warning")
        _, t = drive(self.m, 1, 4, {})                    # event ends at ~3 s
        trs, t = drive(self.m, t, t + 1, {AWAY: {}})       # new episode 4 s after the first alarm
        self.assertEqual(self.kinds(trs), [("started", AWAY)])
        self.assertIsNone(self.m.alarm_level(t), "inside 10 s cooldown")
        _, t = drive(self.m, t, t + 3, {})
        trs, t = drive(self.m, 12, 13, {AWAY: {}})
        self.assertEqual(self.m.alarm_level(t), "warning", "cooldown elapsed")

    def test_escalation(self):
        trs, t = drive(self.m, 0, 5.5, {AWAY: {}})
        self.assertIn(("escalated", AWAY), self.kinds(trs))
        self.assertEqual(self.m.open_events[AWAY].severity, "critical")
        self.assertEqual(self.m.alarm_level(t), "critical")

    def test_acknowledge_mutes_then_expires(self):
        drive(self.m, 0, 1, {PEC: {}})
        self.m.acknowledge(1.0)
        self.assertIsNone(self.m.alarm_level(2))
        self.assertTrue(self.m.muted(15.9))
        self.assertEqual(self.m.alarm_level(16.5), "critical")
        self.assertIn(PEC, self.m.open_events, "event is still tracked while muted")

    def test_priority_of_current_reason(self):
        self.m.update(0, 0, {FACE: {}, AWAY: {}})
        self.assertEqual(self.m.current(0).event_type, AWAY)
        self.m.update(0.1, 0.1, {FACE: {}, AWAY: {}, PEC: {}})
        self.assertEqual(self.m.current(0.1).event_type, PEC)

    def test_close_all(self):
        self.m.update(0, 0, {PEC: {}, AWAY: {}})
        trs = self.m.close_all(3.0)
        self.assertEqual(sorted(tr.event.event_type.value for tr in trs), sorted([PEC.value, AWAY.value]))
        self.assertEqual(self.m.open_events, {})
        self.assertAlmostEqual(trs[0].event.duration, 3.0)

    def test_snapshot_shape(self):
        self.m.update(0, 0, {AWAY: {"abs_yaw_deg": 40}})
        snap = self.m.snapshot(0.5)
        self.assertEqual(snap["current"]["event_type"], "LOOKING_AWAY")
        self.assertEqual(snap["alarm_level"], "warning")
        self.assertEqual(len(snap["active"]), 1)


if __name__ == "__main__":
    unittest.main()
