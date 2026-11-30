"""Multi-session analytics and privacy controls."""
import os
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

from analytics import compute, to_csv
from config import AppConfig
from dashboard import create_app
from engine import MonitoringEngine
from logger import EventLogger
from privacy import apply_retention, delete_all, delete_simulated, overview
from tests.helpers import NoPhone


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = AppConfig()
        for k, v in (("incidents_dir", "inc"), ("contacts_file", "c.json"), ("profiles_file", "p.json")):
            setattr(self.cfg.storage, k, os.path.join(self.tmp.name, v))
        self.cfg.storage.db_path = os.path.join(self.tmp.name, "t.db")
        self.lg = EventLogger(self.cfg.storage.db_path)
        self.eng = MonitoringEngine(self.cfg, self.lg, face_detector_factory=lambda: None,
                                    phone_detector_factory=lambda: NoPhone())

    def tearDown(self):
        self.eng.shutdown()
        self.lg.close()
        self.tmp.cleanup()

    def session(self, driver, start, minutes, closures=0, aways=0, simulated=False, risk=None):
        sid = self.lg.start_session(driver, "0", {}, simulated=simulated)
        self.lg._exec("UPDATE sessions SET started_at=? WHERE id=?", (start, sid))
        for i in range(int(minutes * 60)):
            self.lg.add_metric(sid, start + i, {"face_present": 1, "attention": 80, "perclos": 0.05})
        for k in range(closures):
            eid = self.lg.open_event(sid, "PROLONGED_EYE_CLOSURE", "critical", start + 600 + 60 * k, {"closure_s": 2})
            self.lg.close_event(eid, start + 602 + 60 * k, 2.0, "critical", {"closure_s": 2}, "critical", 80, "critical")
            self.lg.add_response(sid, {"event_type": "PROLONGED_EYE_CLOSURE", "level": "critical",
                                       "started_wall": start + 600 + 60 * k, "response_s": 12.0,
                                       "outcome": "self_corrected", "ignored": True, "improved": False})
        for k in range(aways):
            eid = self.lg.open_event(sid, "LOOKING_AWAY", "warning", start + 300 + 30 * k, {})
            self.lg.close_event(eid, start + 303 + 30 * k, 3.0, "warning", {})
        self.lg._exec("UPDATE sessions SET ended_at=?, status='completed', risk_score=? WHERE id=?",
                      (start + minutes * 60, risk, sid))
        return sid


class TestAnalytics(Base):
    def test_trends_repeats_and_insights(self):
        day = 86400
        t0 = time.time() - 10 * day
        for i, (cl, risk) in enumerate([(0, 20), (1, 40), (2, 60), (3, 80)]):
            self.session("Asha", t0 + i * day, 30, closures=cl, aways=2, risk=risk)
        self.session("Asha", t0, 30, closures=5, simulated=True, risk=99)          # Lab run: excluded
        self.session("Ravi", t0, 20, risk=10)
        res = compute(self.lg, driver="asha")
        self.assertEqual(res["totals"]["sessions"], 4)
        self.assertEqual(res["trend"]["direction"], "worsening")
        self.assertEqual(res["totals"]["microsleeps"], 6)
        rep = {r["event_type"]: r for r in res["repeated"]}
        self.assertEqual(rep["LOOKING_AWAY"]["sessions"], 4)
        self.assertAlmostEqual(res["fatigue_onset_min"], 10.0, places=1)
        eff = res["alert_effectiveness"][0]
        self.assertEqual((eff["alerts"], eff["ignored_pct"]), (6, 100))
        text = " ".join(res["insights"])
        self.assertIn("getting worse", text)
        self.assertIn("escalate faster", text)
        self.assertIn("10 minutes", text)
        self.assertIn("microsleep", text)
        self.assertEqual(sorted(res["drivers"]), ["Asha", "Ravi"])
        self.assertTrue(to_csv(res).startswith("session_id,driver"))
        self.assertEqual(sum(t["incidents"] for t in res["time_of_day"]), 6 + 8)

    def test_empty(self):
        self.assertEqual(compute(self.lg)["sessions"], [])


class TestPrivacy(Base):
    def test_retention_simulated_and_delete_all(self):
        old = self.session("Asha", time.time() - 40 * 86400, 1)
        new = self.session("Asha", time.time() - 3600, 1)
        sim = self.session("Lab", time.time() - 600, 1, simulated=True)
        media = Path(self.cfg.storage.incidents_dir) / f"session_{old}"
        media.mkdir(parents=True)
        (media / "x.jpg").write_bytes(b"x")
        self.assertEqual(apply_retention(self.eng, 30), 1)
        self.assertFalse(media.exists(), "media deleted with the session")
        self.assertIsNotNone(self.lg.get_session(new))
        self.assertEqual(delete_simulated(self.eng), 1)
        self.assertIsNone(self.lg.get_session(sim))
        ov = overview(self.eng, self.cfg, Path(self.tmp.name) / "up")
        self.assertEqual(ov["counts"]["sessions"], 1)
        self.assertTrue(ov["local_only"])
        self.eng.profiles.update("Asha", eyes={"open_left": 0.3, "open_right": 0.3})
        self.eng.contacts.add({"name": "Ravi", "email": "r@example.com"})
        out = delete_all(self.eng, Path(self.tmp.name) / "up", True, True, False, True)
        self.assertEqual((out["sessions"], out["profiles"]), (1, 1))
        self.assertEqual(len(self.eng.contacts.all()), 1, "contacts kept when not selected")
        self.assertEqual(self.lg.list_sessions(), [])

    def test_api_requires_confirmation(self):
        c = create_app(self.eng, self.cfg, settings_path=Path(self.tmp.name) / "s.json",
                       upload_dir=Path(self.tmp.name) / "up").test_client()
        self.assertEqual(c.post("/api/privacy/delete-all", json={"sessions": True}).status_code, 400)
        self.assertEqual(c.post("/api/privacy/delete-all", json={"sessions": True, "confirm": "DELETE"}).status_code, 200)
        self.assertEqual(c.get("/api/privacy").status_code, 200)
        self.assertEqual(c.get("/api/analytics?days=30").status_code, 200)
        self.assertEqual(c.get("/api/analytics.csv").headers["Content-Type"].split(";")[0], "text/csv")


if __name__ == "__main__":
    unittest.main()
