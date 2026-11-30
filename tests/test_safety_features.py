"""Alert levels, risk scoring, emergency workflow, incident capture, reports and exports."""
import io
import json
import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

import numpy as np

from alerts import AlertManager, EventType
from config import AlertConfig, AppConfig, EmergencyConfig, IncidentConfig
from emergency import ContactsStore, EmergencyManager
from incidents import IncidentRecorder
from logger import EventLogger
from notifiers import Channel, Result, dispatch
from risk import analyse_session, incident_risk, live_risk, risk_factors
from vehicle import NoVehicleAdapter

PEC = EventType.PROLONGED_EYE_CLOSURE
AWAY = EventType.LOOKING_AWAY
DROWSY = EventType.DROWSINESS_WARNING


class TestAlertLevels(unittest.TestCase):
    def setUp(self):
        self.m = AlertManager(AlertConfig(cooldown_s=10, escalate_after_s=5, emergency_closure_s=4,
                                          unresponsive_after_s=10, fatigue_escalate_index=75))

    def test_fatigue_is_advisory_then_warning(self):
        self.m.update(0, 0, {DROWSY: {"fatigue_index": 50}})
        self.assertEqual(self.m.alarm_level(0), "advisory")
        self.m.update(1, 1, {DROWSY: {"fatigue_index": 80}})
        self.assertEqual(self.m.alarm_level(1), "warning")

    def test_long_closure_becomes_emergency_and_ignores_ack(self):
        trs = self.m.update(0, 0, {PEC: {"closure_s": 1.5}})
        self.assertEqual(self.m.alarm_level(0), "critical")
        self.m.acknowledge(0.5)
        trs = self.m.update(1, 1, {PEC: {"closure_s": 4.2}})
        self.assertIn("emergency", [t.kind for t in trs])
        self.assertEqual(self.m.alarm_level(1), "emergency", "acknowledge must not mute an emergency")
        self.assertEqual(self.m.open_events[PEC].peak_level, "emergency")

    def test_unanswered_critical_becomes_emergency_unless_acknowledged(self):
        t = 0.0
        while t < 12:
            self.m.update(t, t, {AWAY: {}})
            t += 0.5
        self.assertEqual(self.m.alarm_level(t), "emergency")
        m2 = AlertManager(self.m.cfg)
        t = 0.0
        while t < 12:
            if abs(t - 8) < 1e-9:
                m2.acknowledge(t)        # the driver responded
            m2.update(t, t, {AWAY: {}})
            t += 0.5
        self.assertEqual(m2.top_level(t), "critical")

    def test_ack_mutes_current_level_but_escalation_breaks_through(self):
        self.m.update(0, 0, {AWAY: {}})
        self.m.acknowledge(0.5)
        self.m.update(1, 1, {AWAY: {}})
        self.assertIsNone(self.m.alarm_level(1))
        self.m.update(6, 6, {AWAY: {}})                     # escalates to critical after 5 s
        self.assertEqual(self.m.alarm_level(6), "critical")

    def test_cooldown_never_silences_critical(self):
        self.m.update(0, 0, {PEC: {"closure_s": 1.6}})
        for i in range(1, 30):                       # ends after merge gap
            self.m.update(i * 0.1, i * 0.1, {})
        self.m.update(4, 4, {PEC: {"closure_s": 1.6}})   # well inside the 10 s cooldown
        self.assertEqual(self.m.alarm_level(4), "critical")

    def test_advisory_chimes_once_then_stays_visual(self):
        t = 0.0
        while t < 30:
            self.m.update(t, t, {DROWSY: {"fatigue_index": 40}})
            t += 0.5
        self.assertIsNone(self.m.alarm_level(t), "silent after the first chime")
        self.assertEqual(self.m.top_level(t), "advisory", "but still shown")
        self.m.update(t, t, {DROWSY: {"fatigue_index": 80}})   # escalates -> sounds again at once
        self.assertEqual(self.m.alarm_level(t), "warning")
        m = AlertManager(self.m.cfg)
        for i in range(0, 377):                                # 0 .. 188 s
            m.update(i * 0.5, i * 0.5, {DROWSY: {"fatigue_index": 40}})
        self.assertEqual(m.alarm_level(188.0), "advisory", "re-chimes after advisory_repeat_s (6 s + 180 s)")

    def test_fast_escalation_for_ignoring_driver(self):
        self.m.set_fast_escalation(True, "2 ignored")
        t = 0.0
        while t < 3.0:
            self.m.update(t, t, {AWAY: {}})
            t += 0.5
        self.assertEqual(self.m.open_events[AWAY].severity, "critical", "2.5 s instead of 5 s")
        self.assertTrue(self.m.snapshot(t)["fast_escalation"])

    def test_intensity_ramps(self):
        self.m.update(0, 0, {AWAY: {}})
        a = self.m.intensity(0)
        self.m.update(4, 4, {AWAY: {}})
        b = self.m.intensity(4)
        self.assertLess(a, b)
        self.assertLessEqual(b, 1.0)


class TestRisk(unittest.TestCase):
    def test_incident_ordering(self):
        closure = incident_risk("PROLONGED_EYE_CLOSURE", 2.0, {"closure_s": 3.5}, "critical")
        glance = incident_risk("LOOKING_AWAY", 2.5, {}, "warning")
        self.assertGreater(closure["score"], glance["score"])
        self.assertIn(closure["level"], ("high", "critical"))
        self.assertEqual(incident_risk("PHONE_DETECTED", 1, {}, peak_level="emergency")["level"], "critical")

    def test_live_risk_emergency_only_from_alerts(self):
        many = [{"key": k, "label": k, "points": 40.0, "detail": ""} for k in "abc"]
        self.assertEqual(live_risk(many, None, True)["level"], "danger")          # capped at 85
        self.assertEqual(live_risk([], "emergency", True)["level"], "emergency")
        self.assertEqual(live_risk([], None, True)["level"], "safe")
        self.assertEqual(live_risk([], None, True)["safety_score"], 100)
        self.assertEqual(live_risk([], None, False)["level"], "idle")

    def test_explanation_sums_to_score(self):
        from drowsiness import DrowsinessState
        from distraction import DistractionState
        d = DrowsinessState(eyes_closed=True, closure_duration=1.0, perclos=0.14, window_coverage=1.0,
                            long_blinks_in_window=2)
        x = DistractionState(pose_reliable=True, deviating=True, deviation_duration=1.0)
        f = risk_factors(face_present=True, missing_s=0, drowsy=d, dist=x)
        self.assertEqual(f[0]["key"], "eyes_closed")                           # biggest first
        self.assertEqual({i["key"] for i in f}, {"eyes_closed", "perclos", "long_blinks", "head_turned"})
        r = live_risk(f, None, True)
        self.assertAlmostEqual(r["score"], sum(i["points"] for i in r["factors"]), places=1)
        r = live_risk(f, "critical", True)                                      # alarm floor is explained too
        self.assertEqual(r["factors"][-1]["key"], "alarm")
        self.assertAlmostEqual(r["score"], 80.0)
        gone = risk_factors(face_present=False, missing_s=2.0)
        self.assertEqual(gone[0]["key"], "face_missing")

    def test_analysis_without_incidents(self):
        summary = {"duration_s": 600, "session": {"driver_label": "A"}, "metrics": {"avg_attention": 92}}
        a = analyse_session(summary, [], [])
        self.assertEqual(a["level"], "low")
        self.assertEqual(a["risk_periods"], [])
        self.assertTrue(any("No risk indicators" in r for r in a["recommendations"]))

    def test_analysis_with_microsleep(self):
        t0 = 1_700_000_000.0
        events = [{"id": 1, "event_type": "PROLONGED_EYE_CLOSURE", "severity": "critical", "started_at": t0 + 100,
                   "ended_at": t0 + 103, "duration_s": 3.0, "evidence": {"closure_s": 4.5}}]
        metrics = [{"ts": t0 + i, "attention": 90.0 if not 95 <= i <= 110 else 10.0} for i in range(300)]
        a = analyse_session({"duration_s": 300, "session": {}, "metrics": {"avg_attention": 80}}, events, metrics)
        self.assertIn("microsleep", a["issues"])
        self.assertGreaterEqual(a["score"], 70)
        self.assertEqual(len(a["risk_periods"]), 1)
        self.assertLessEqual(a["risk_periods"][0]["start"], t0 + 100)
        self.assertEqual(a["longest_closure_s"], 4.5)


class FakeChannel(Channel):
    name = "fake"

    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def configured(self):
        return True

    def target_for(self, c):
        return c.get("ntfy_topic", "")

    def send(self, c, msg):
        if self.fail:
            raise RuntimeError("boom")
        self.sent.append((c["name"], msg))
        return Result(self.name, c["ntfy_topic"], True, "ok")


class TestEmergency(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ContactsStore(Path(self.tmp.name) / "c.json")
        self.ch = FakeChannel()
        self.cfg = EmergencyConfig(countdown_s=5, auto_cancel_recovery_s=2, redispatch_cooldown_s=300)
        self.em = EmergencyManager(self.cfg, self.store, channels_factory=lambda: [self.ch])
        self.em.start_session(1, "Asha")

    def tearDown(self):
        self.tmp.cleanup()

    def wait_state(self, state, timeout=2):
        end = time.time() + timeout
        while time.time() < end and self.em.state != state:
            time.sleep(0.01)
        return self.em.state

    def test_contact_validation_and_persistence(self):
        with self.assertRaises(ValueError):
            self.store.add({"name": "No address"})
        with self.assertRaises(ValueError):
            self.store.add({"name": "Bad", "email": "not-an-email"})
        c = self.store.add({"name": "Ravi", "phone": "+91 98765 43210", "ntfy_topic": "ravi-alerts"})
        again = ContactsStore(Path(self.tmp.name) / "c.json")
        self.assertEqual(again.all()[0]["id"], c["id"])
        self.assertTrue(again.delete(c["id"]))

    def test_telegram_contact_validation(self):
        c = self.store.add({"name": "Meena", "telegram_chat_id": "123456789"})
        self.assertEqual(c["telegram_chat_id"], "123456789")
        with self.assertRaises(ValueError):
            self.store.add({"name": "Bad", "telegram_chat_id": "@meena"})

    def test_telegram_channel_hides_token_on_failure(self):
        import notifiers
        from unittest import mock
        with mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "123:SECRET"}):
            ch = notifiers.TelegramChannel()
            self.assertTrue(ch.configured())
            with mock.patch.object(notifiers, "_http", side_effect=RuntimeError("bad url bot123:SECRET")):
                with self.assertRaises(RuntimeError) as ctx:
                    ch.send({"telegram_chat_id": "42"}, notifiers.Message("t", "b"))
            self.assertNotIn("SECRET", str(ctx.exception))
            with mock.patch.object(notifiers, "_http", return_value="HTTP 200") as http:
                r = ch.send({"telegram_chat_id": "42"}, notifiers.Message("Alert", "Driver unresponsive"))
            self.assertTrue(r.ok)
            self.assertIn(b'"chat_id": "42"', http.call_args[0][1])

    def test_countdown_then_dispatch_with_location(self):
        self.store.add({"name": "Ravi", "ntfy_topic": "ravi"})
        self.em.set_location(12.97, 77.59, 8.0, 10.0)
        self.em.update(0.0, "emergency", "Prolonged eye closure (4.2 s)")
        self.assertEqual(self.em.state, "countdown")
        self.em.update(3.0, "emergency")
        self.assertAlmostEqual(self.em.countdown_remaining(), 2.0)
        self.em.update(5.1, "emergency")
        self.assertEqual(self.wait_state("notified"), "notified")
        name, msg = self.ch.sent[0]
        self.assertEqual(name, "Ravi")
        self.assertIn("maps.google.com/?q=12.97,77.59", msg.body)
        self.assertIn("112", msg.body)
        self.assertIn("36 km/h", msg.body)
        self.assertTrue(any(r["action"] == "hazard_lights" and not r["performed"]
                            for r in self.em.vehicle_results), "vehicle actions are reported, never faked")

    def test_cancel_and_auto_cancel(self):
        self.em.update(0.0, "emergency")
        self.assertTrue(self.em.cancel())
        self.assertEqual(self.em.state, "idle")
        self.em.update(0.5, "emergency")
        self.assertEqual(self.em.state, "idle", "no immediate re-trigger after the driver said OK")
        self.em.update(61.0, "emergency")
        self.assertEqual(self.em.state, "countdown")
        self.em.update(62.0, None, attentive=True)
        self.em.update(64.5, None, attentive=True)
        self.assertEqual(self.em.state, "idle")
        self.em.update(70.0, "emergency")
        self.em.update(71.0, None, attentive=True)
        self.em.update(73.5, None, attentive=True)
        self.assertEqual(self.em.state, "idle")
        self.assertEqual(self.ch.sent, [])

    def test_no_redispatch_within_cooldown(self):
        self.store.add({"name": "Ravi", "ntfy_topic": "ravi"})
        self.em.update(0.0, "emergency")
        self.em.update(6.0, "emergency")
        self.wait_state("notified")
        self.assertTrue(self.em.all_clear())
        self.wait_state("idle")
        self.em.update(10.0, "emergency")
        self.assertEqual(self.em.state, "idle")

    def test_failures_are_reported_not_raised(self):
        self.store.add({"name": "Ravi", "ntfy_topic": "ravi"})
        res = dispatch([FakeChannel(fail=True)], self.store.all(), self.em._compose(test=True))
        self.assertFalse(res[0].ok)
        self.assertIn("boom", res[0].detail)

    def test_recorded_video_never_alerts_contacts(self):
        self.store.add({"name": "Ravi", "ntfy_topic": "ravi"})
        self.em.start_session(2, "Asha", live=False)
        self.em.update(0.0, "emergency")
        self.em.update(6.0, "emergency")
        self.assertEqual(self.em.state, "notified")
        self.assertIn("rehearsal", self.em.message)
        time.sleep(0.1)
        self.assertEqual(self.ch.sent, [])

    def test_no_contacts_message(self):
        self.em.update(0.0, "emergency")
        self.em.update(6.0, "emergency")
        self.wait_state("notified")
        self.assertIn("No emergency contacts", self.em.message)


class TestVehicle(unittest.TestCase):
    def test_default_adapter_claims_nothing(self):
        v = NoVehicleAdapter()
        self.assertFalse(any(c["available"] for c in v.capabilities().values()))
        self.assertFalse(any(r.performed for r in v.on_driver_unresponsive()))


class TestIncidentsReportsExports(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.logger = EventLogger(os.path.join(self.tmp.name, "t.db"))
        self.root = os.path.join(self.tmp.name, "inc")

    def tearDown(self):
        self.logger.close()
        self.tmp.cleanup()

    def make_session(self):
        sid = self.logger.start_session("Asha", "0", {})
        t0 = time.time() - 120
        for i in range(120):
            self.logger.add_metric(sid, t0 + i, {"face_present": 1, "ear": 0.3, "openness": 0.95,
                                                 "attention": 90 if i < 60 else 40, "fatigue_index": 10})
        eid = self.logger.open_event(sid, "PROLONGED_EYE_CLOSURE", "critical", t0 + 70, {"closure_s": 3.0})
        self.logger.close_event(eid, t0 + 72, 2.0, "critical", {"closure_s": 3.0}, "critical", 85.0, "critical")
        self.logger.end_session(sid, 2400, 20.0)
        return sid, eid, t0

    def test_snapshot_capture_and_cap(self):
        sid, eid, t0 = self.make_session()
        rec = IncidentRecorder(IncidentConfig(max_per_session=2), self.root, self.logger)
        rec.start_session()
        img = np.zeros((480, 640, 3), np.uint8)
        self.assertTrue(rec.capture(sid, eid, "started", "PROLONGED_EYE_CLOSURE", "critical", "Eyes closed",
                                    t0 + 70, img))
        self.assertTrue(rec.capture(sid, eid, "emergency", "PROLONGED_EYE_CLOSURE", "emergency", "Eyes closed",
                                    t0 + 71, img))
        self.assertFalse(rec.capture(sid, eid, "escalated", "PROLONGED_EYE_CLOSURE", "critical", "x", t0, img))
        rec.flush()
        snaps = self.logger.snapshots_for(sid)
        self.assertEqual(len(snaps), 2)
        self.assertIsNotNone(rec.resolve(snaps[0]["path"]))
        self.assertIsNone(rec.resolve("../../etc/passwd"))
        rec.delete_session(sid)
        self.assertIsNone(rec.resolve(snaps[0]["path"]))
        rec.stop()

    def test_pdf_report(self):
        try:
            import reportlab  # noqa: F401
            import matplotlib  # noqa: F401
        except ImportError:
            self.skipTest("reportlab/matplotlib not installed")
        from report import build_report
        sid, eid, t0 = self.make_session()
        rec = IncidentRecorder(IncidentConfig(), self.root, self.logger)
        rec.start_session()
        rec.capture(sid, eid, "started", "PROLONGED_EYE_CLOSURE", "critical", "Eyes closed", t0 + 70,
                    np.full((480, 640, 3), 90, np.uint8))
        rec.flush()
        pdf = build_report(self.logger, sid, Path(self.root))
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertGreater(len(pdf), 20000)
        rec.stop()

    def test_api_review_exports_and_contacts(self):
        from dashboard import create_app
        from engine import MonitoringEngine
        from tests.helpers import NoPhone
        sid, eid, t0 = self.make_session()
        cfg = AppConfig()
        cfg.storage.incidents_dir = self.root
        cfg.storage.contacts_file = os.path.join(self.tmp.name, "contacts.json")
        cfg.storage.profiles_file = os.path.join(self.tmp.name, "profiles.json")
        eng = MonitoringEngine(cfg, self.logger, face_detector_factory=lambda: None,
                               phone_detector_factory=lambda: NoPhone())
        eng.incidents.start_session()
        eng.incidents.capture(sid, eid, "started", "PROLONGED_EYE_CLOSURE", "critical", "Eyes closed", t0 + 70,
                              np.zeros((480, 640, 3), np.uint8))
        eng.incidents.flush()
        c = create_app(eng, cfg, settings_path=Path(self.tmp.name) / "s.json").test_client()

        r = c.get(f"/api/sessions/{sid}/review").get_json()
        self.assertEqual(r["analysis"]["incidents"], 1)
        self.assertEqual(len(r["snapshots"]), 1)
        img = c.get(r["snapshots"][0]["url"])
        self.assertEqual(img.headers["Content-Type"], "image/jpeg")
        img.close()

        j = json.loads(c.get(f"/api/export/session/{sid}.json").get_data())
        self.assertEqual(j["format"], "aperta-session/2")
        self.assertEqual(len(j["metrics"]), 120)
        self.assertIn("analysis", j)

        z = zipfile.ZipFile(io.BytesIO(c.get(f"/api/export/dataset.zip?session_id={sid}").get_data()))
        names = z.namelist()
        self.assertIn("README.md", names)
        self.assertIn(f"sessions/session_{sid}/metrics.csv", names)
        self.assertTrue(any(n.endswith(".jpg") for n in names))
        self.assertIn("openness", z.read(f"sessions/session_{sid}/metrics.csv").decode().splitlines()[0])

        self.assertEqual(c.post("/api/emergency/contacts", json={"name": "X"}).status_code, 400)
        r = c.post("/api/emergency/contacts", json={"name": "Ravi", "email": "ravi@example.com"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(c.get("/api/emergency/contacts").get_json()), 1)
        info = c.get("/api/emergency").get_json()
        self.assertFalse(info["vehicle"]["capabilities"]["hazard_lights"]["available"])
        self.assertEqual(c.post("/api/location", json={"lat": 999, "lon": 0}).status_code, 400)
        self.assertEqual(c.post("/api/location", json={"lat": 12.9, "lon": 77.6, "speed": 5}).status_code, 200)

        self.assertEqual(c.delete(f"/api/sessions/{sid}").status_code, 200)
        self.assertFalse(os.path.exists(os.path.join(self.root, f"session_{sid}")))
        eng.shutdown()


if __name__ == "__main__":
    unittest.main()
