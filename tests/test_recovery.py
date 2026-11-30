"""Fatigue recovery: risk returns to safe only after sustained normal behaviour."""
import os
import tempfile
import unittest

from alerts import AlertManager, EventType
from config import AlertConfig, AppConfig, RecoveryConfig
from distraction import DistractionState
from drowsiness import DrowsinessState
from engine import MonitoringEngine
from logger import EventLogger
from recovery import RecoveryMonitor
from tests.helpers import NoPhone, ScriptedFaceDetector, blank_frame

PEC = EventType.PROLONGED_EYE_CLOSURE
AWAY = EventType.LOOKING_AWAY
OPEN = DrowsinessState(face_present=True)
CLOSED = DrowsinessState(face_present=True, eyes_closed=True, closure_duration=1.0)
FWD = DistractionState(pose_reliable=True)


class TestRecoveryMonitor(unittest.TestCase):
    def setUp(self):
        self.m = AlertManager(AlertConfig(merge_gap_s=1))
        self.r = RecoveryMonitor(RecoveryConfig(fatigue_s=60, distraction_s=15))
        self.t = 0.0

    def run_(self, seconds, conds, drowsy=OPEN, dist=FWD):
        end = self.t + seconds
        while self.t < end - 1e-9:
            self.m.update(self.t, self.t, conds)
            st = self.r.update(self.t, self.t, self.m.open_events, True, drowsy, dist)
            self.t += 0.1
        return st

    def test_fatigue_needs_sustained_normal_and_lapse_resets(self):
        self.run_(2, {PEC: {"closure_s": 2}}, CLOSED)
        st = self.run_(30, {})
        self.assertTrue(st.active)
        self.assertEqual(st.kind, "fatigue")
        self.assertGreater(self.r.risk_points(), 0)
        self.run_(1.2, {}, CLOSED)                       # eyes drop again: clock resets
        self.assertEqual(self.r.state.progress_s, 0.0)
        self.assertEqual(self.r.state.resets, 1)
        st = self.run_(61, {})
        self.assertFalse(st.active)
        self.assertEqual(st.recovered, 1)
        self.assertEqual(self.r.risk_points(), 0.0)

    def test_distraction_is_quicker_and_fatigue_dominates(self):
        self.run_(3, {AWAY: {}})
        st = self.run_(16, {})
        self.assertFalse(st.active)
        self.run_(3, {AWAY: {}})
        self.run_(2, {PEC: {"closure_s": 2}}, CLOSED)
        self.assertEqual(self.r.state.kind, "fatigue")
        self.assertEqual(self.r.state.required_s, 60)


class TestRecoveryInEngine(unittest.TestCase):
    def test_risk_stays_elevated_after_alarm_stops(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = AppConfig()
            for k, v in (("incidents_dir", "i"), ("contacts_file", "c.json"), ("profiles_file", "p.json")):
                setattr(cfg.storage, k, os.path.join(d, v))
            lg = EventLogger(os.path.join(d, "t.db"))
            script = lambda t: {"ear": 0.06} if 5 <= t < 8 else {"ear": 0.30}
            eng = MonitoringEngine(cfg, lg, face_detector_factory=lambda: ScriptedFaceDetector(script),
                                   phone_detector_factory=lambda: NoPhone())
            seen = {}
            t = 0.0
            while t < 80:
                eng.process_frame(blank_frame(), t, 1000 + t)
                seen[round(t, 1)] = (eng.alerts.alarm_level(t), eng.risk["level"], eng.recovery.state.to_dict())
                t += 0.1
            alarm, level, rec = seen[12.0]
            self.assertIsNone(alarm, "alarm stopped as soon as the eyes opened")
            self.assertNotEqual(level, "safe", "but the risk waits for sustained recovery")
            self.assertTrue(rec["active"])
            self.assertEqual(rec["kind"], "fatigue")
            self.assertEqual(seen[79.9][1], "safe")
            lg.close()


if __name__ == "__main__":
    unittest.main()
