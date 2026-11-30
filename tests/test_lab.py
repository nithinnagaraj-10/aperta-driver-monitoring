"""Testing & Simulation Lab: every scenario through the full pipeline, expected vs observed."""
import os
import tempfile
import unittest

from config import AppConfig
from emergency import ContactsStore
from engine import MonitoringEngine
from logger import EventLogger
from sim import SCENARIOS, evaluate
from tests.helpers import NoPhone


class RealModel:            # stands in for the MediaPipe model that must come back after a Lab run
    def detect(self, frame, ts):
        return None

    def close(self):
        pass


class TestLabScenarios(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = AppConfig()
        for k, v in (("incidents_dir", "i"), ("contacts_file", "c.json"), ("profiles_file", "p.json")):
            setattr(self.cfg.storage, k, os.path.join(self.tmp.name, v))
        self.lg = EventLogger(os.path.join(self.tmp.name, "t.db"))
        self.real = RealModel()
        self.eng = MonitoringEngine(self.cfg, self.lg, face_detector_factory=lambda: self.real,
                                    phone_detector_factory=lambda: NoPhone())
        # a real contact exists: a Lab run must still never notify anyone
        self.eng.contacts.add({"name": "Ravi", "ntfy_topic": "ravi-test"})
        self.sent = []
        self.eng.emergency._channels_factory = lambda: self.sent.append("dispatch") or []

    def tearDown(self):
        self.eng.shutdown()
        self.lg.close()
        self.tmp.cleanup()

    def run_scenario(self, key):
        info = self.eng.start_simulation(key, speed=1000, background=False, fps=10)
        sid = info["session_id"]
        self.eng.incidents.flush()
        return sid, evaluate(SCENARIOS[key], self.lg.recent_events(sid, 10000), self.lg.emergency_log(sid, 1000))

    def test_every_scenario_meets_its_expectations(self):
        for key in SCENARIOS:
            with self.subTest(scenario=key):
                sid, checks = self.run_scenario(key)
                failed = [c for c in checks if not c["passed"]]
                self.assertEqual(failed, [], f"{key}: {failed}")
                s = self.lg.get_session(sid)
                self.assertEqual(s["simulated"], 1)
                self.assertEqual(s["source"], f"lab:{key}")
        self.assertEqual(self.sent, [], "no notification was ever dispatched from the Lab")
        self.assertIs(self.eng.face_detector, self.real, "real model restored after the Lab")
        self.assertEqual(self.eng.profiles.list(), [], "Lab runs never create driver profiles")

    def test_scripted_acknowledgement_is_tracked(self):
        sid, _ = self.run_scenario("responsive")
        rows = self.lg.responses_for(sid)
        ack = [r for r in rows if r["event_type"] == "PROLONGED_EYE_CLOSURE"]
        self.assertTrue(ack and ack[0]["outcome"] == "acknowledged")
        self.assertTrue(self.lg.recoveries_for(sid), "full recovery reached after a minute of normal driving")

    def test_calibration_survives_a_lab_run(self):
        self.eng.baseline = {"open_ear": 0.3, "yaw": 12.0, "pitch": -3.0}
        self.run_scenario("alert")
        self.assertEqual(self.eng.baseline["yaw"], 12.0)


if __name__ == "__main__":
    unittest.main()
