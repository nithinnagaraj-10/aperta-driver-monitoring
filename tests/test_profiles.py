"""Personal driver profiles: persistence, blending and use in the next session."""
import os
import tempfile
import unittest
from pathlib import Path

from adaptive import MouthBaseline
from config import AppConfig
from engine import MonitoringEngine
from logger import EventLogger
from profiles import ProfileStore, profile_key
from tests.helpers import NoPhone, ScriptedFaceDetector
from tests.test_integration import write_video


class TestProfileStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "p.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_blend_persist_and_delete(self):
        s = ProfileStore(self.path)
        s.update("Asha Rao", eyes={"open_left": 0.20, "open_right": 0.22})
        s.update("asha  rao", eyes={"open_left": 0.30, "open_right": 0.22})      # same driver, new session
        p = ProfileStore(self.path).get("ASHA RAO")
        self.assertEqual(p["sessions"], 2)
        self.assertAlmostEqual(p["eyes"]["open_left"], 0.65 * 0.20 + 0.35 * 0.30, places=4)
        self.assertEqual(profile_key("Asha Rao"), "asha-rao")
        self.assertTrue(s.delete("asha-rao"))
        self.assertIsNone(s.get("Asha Rao"))

    def test_anonymous_sessions_not_remembered(self):
        s = ProfileStore(self.path)
        self.assertIsNone(s.update("Driver", eyes={"open_left": 0.3, "open_right": 0.3}))
        self.assertIsNone(s.update("", eyes={"open_left": 0.3, "open_right": 0.3}))
        self.assertEqual(s.list(), [])


class TestMouthBaseline(unittest.TestCase):
    def test_open_mouth_at_rest_raises_threshold(self):
        m = MouthBaseline()
        for i in range(100):
            m.add(i * 0.5, 0.42 + 0.05 * (i % 3), yawning=False)    # talkative / mouth often open
        self.assertGreater(m.threshold(0.6), 0.6)
        self.assertLess(m.threshold(0.6), 0.9)                     # a real yawn (0.9+) still counts
        quiet = MouthBaseline()
        for i in range(100):
            quiet.add(i * 0.5, 0.05, False)
        self.assertEqual(quiet.threshold(0.6), 0.6)                 # never lowered below config


class TestProfileInEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.video = os.path.join(self.tmp.name, "v.avi")
        write_video(self.video, 12)
        self.cfg = AppConfig()
        self.cfg.camera.realtime_video = False
        for k, v in (("incidents_dir", "inc"), ("contacts_file", "c.json"), ("profiles_file", "p.json")):
            setattr(self.cfg.storage, k, os.path.join(self.tmp.name, v))
        self.logger = EventLogger(os.path.join(self.tmp.name, "t.db"))

    def tearDown(self):
        self.logger.close()
        self.tmp.cleanup()

    def engine(self, script):
        return MonitoringEngine(self.cfg, self.logger, face_detector_factory=lambda: ScriptedFaceDetector(script),
                                phone_detector_factory=lambda: NoPhone())

    def test_second_session_starts_personalised(self):
        narrow = lambda t: {"ear": 0.05 if (t % 4) < 0.15 else 0.17, "yaw": 15}   # narrow eyes, off-centre camera
        eng = self.engine(narrow)
        eng.start_session(self.video, "Asha", background=False)
        p = eng.profiles.get("Asha")
        self.assertIsNotNone(p)
        self.assertAlmostEqual(p["eyes"]["open_left"], 0.17, delta=0.01)
        self.assertAlmostEqual(p["pose"]["yaw"], 15, delta=2)

        seen = []
        eng2 = self.engine(narrow)
        eng2.start_session(self.video, "Asha", background=False,
                           on_frame=lambda img, st: seen.append((st["eyes"] or {}).get("mode")))
        self.assertEqual(seen[1], "profile", "uses the remembered eye levels from the first frames")
        self.assertEqual(eng2.get_status()["profile"]["sessions"], 2)
        types = [e["event_type"] for e in self.logger.recent_events()]
        self.assertNotIn("PROLONGED_EYE_CLOSURE", types)
        self.assertNotIn("LOOKING_AWAY", types)


if __name__ == "__main__":
    unittest.main()
