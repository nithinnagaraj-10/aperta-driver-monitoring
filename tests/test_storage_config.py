"""SQLite logging, CSV export, failure handling and configuration validation."""
import csv
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from config import AppConfig
from logger import EventLogger


class TestEventLogger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "t.db")
        self.log = EventLogger(self.db)

    def tearDown(self):
        self.log.close()
        self.tmp.cleanup()

    def test_session_event_lifecycle(self):
        sid = self.log.start_session("P01", "0", {"a": 1})
        self.assertIsInstance(sid, int)
        eid = self.log.open_event(sid, "PROLONGED_EYE_CLOSURE", "critical", 1000.0, {"closure_s": 1.6})
        self.log.close_event(eid, 1002.5, 2.5, "critical", {"closure_s": 2.5})
        self.log.add_metric(sid, 1000.0, {"ear": 0.3, "face_present": 1, "attention": 90})
        self.log.add_metric(sid, 1001.0, {"ear": 0.1, "face_present": 1, "attention": 40})
        self.log.end_session(sid, frames=300, avg_fps=29.7)

        ev = self.log.recent_events(sid)[0]
        self.assertEqual(ev["event_type"], "PROLONGED_EYE_CLOSURE")
        self.assertEqual(ev["duration_s"], 2.5)
        self.assertEqual(ev["evidence"], {"closure_s": 2.5})

        summary = self.log.session_summary(sid)
        self.assertEqual(summary["total_events"], 1)
        self.assertEqual(summary["session"]["status"], "completed")
        self.assertAlmostEqual(summary["metrics"]["avg_ear"], 0.2)
        self.assertEqual(summary["metrics"]["samples"], 2)

        sessions = self.log.list_sessions()
        self.assertEqual(sessions[0]["event_count"], 1)
        self.assertEqual(sessions[0]["driver_label"], "P01")

    def test_csv_export(self):
        sid = self.log.start_session("P02", "video.mp4", {})
        eid = self.log.open_event(sid, "LOOKING_AWAY", "warning", 1_700_000_000.0, {"abs_yaw_deg": 41})
        self.log.close_event(eid, 1_700_000_003.0, 3.0, "warning", {"abs_yaw_deg": 41})
        rows = list(csv.DictReader(io.StringIO(self.log.export_events_csv(sid))))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["event_type"], "LOOKING_AWAY")
        self.assertEqual(rows[0]["driver_label"], "P02")
        self.assertEqual(float(rows[0]["duration_s"]), 3.0)
        self.assertEqual(json.loads(rows[0]["evidence"])["abs_yaw_deg"], 41)
        self.log.add_metric(sid, 1_700_000_000.0, {"ear": 0.31})
        mrows = list(csv.DictReader(io.StringIO(self.log.export_metrics_csv(sid))))
        self.assertEqual(float(mrows[0]["ear"]), 0.31)
        # all-sessions export includes header + row
        self.assertEqual(len(self.log.export_events_csv().strip().splitlines()), 2)

    def test_delete_cascades(self):
        sid = self.log.start_session("P03", "0", {})
        self.log.open_event(sid, "PHONE_DETECTED", "warning", 1.0, {})
        self.log.add_metric(sid, 1.0, {})
        self.assertTrue(self.log.delete_session(sid))
        self.assertEqual(self.log.recent_events(sid), [])
        self.assertEqual(self.log.metrics_for(sid), [])
        self.assertFalse(self.log.delete_session(sid))

    def test_running_session_marked_interrupted_after_restart(self):
        sid = self.log.start_session("P04", "0", {})
        self.log.close()
        log2 = EventLogger(self.db)
        self.assertEqual(log2.get_session(sid)["status"], "interrupted")
        log2.close()

    def test_database_failure_does_not_raise(self):
        os.makedirs(os.path.join(self.tmp.name, "dir_db"), exist_ok=True)
        broken = EventLogger(os.path.join(self.tmp.name, "dir_db"))   # a directory, not a file
        self.assertFalse(broken.healthy)
        self.assertIsNone(broken.start_session("x", "0", {}))
        self.assertEqual(broken.recent_events(), [])
        self.assertIn("Error", broken.last_error)
        broken.close()

    def test_metrics_downsampling(self):
        sid = self.log.start_session("P05", "0", {})
        for i in range(1000):
            self.log.add_metric(sid, float(i), {"ear": 0.3})
        self.assertEqual(len(self.log.metrics_for(sid, max_points=100)), 100)


class TestConfig(unittest.TestCase):
    def test_update_and_coerce(self):
        c = AppConfig()
        applied = c.update_from_dict({"drowsiness": {"prolonged_closure_s": "2.5"}, "phone": {"enabled": "false"}})
        self.assertEqual(c.drowsiness.prolonged_closure_s, 2.5)
        self.assertFalse(c.phone.enabled)
        self.assertEqual(applied["drowsiness"]["prolonged_closure_s"], 2.5)

    def test_rejects_unknown_and_invalid(self):
        c = AppConfig()
        with self.assertRaises(ValueError):
            c.update_from_dict({"drowsiness": {"nope": 1}})
        with self.assertRaises(ValueError):
            c.update_from_dict({"nosection": {}})
        with self.assertRaises(ValueError):
            c.update_from_dict({"drowsiness": {"ear_closed": "abc"}})
        with self.assertRaises(ValueError):
            c.update_from_dict({"drowsiness": {"ear_closed": -1}})
        with self.assertRaises(ValueError):
            c.update_from_dict({"server": {"port": 1}}, editable_only=True)

    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "settings.json"
            c = AppConfig()
            c.distraction.yaw_threshold_deg = 33.0
            c.save_overrides(p)
            self.assertEqual(AppConfig.load(p).distraction.yaw_threshold_deg, 33.0)
            p.write_text("{not json")
            self.assertEqual(AppConfig.load(p).distraction.yaw_threshold_deg, 30.0)


if __name__ == "__main__":
    unittest.main()
