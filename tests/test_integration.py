"""End-to-end tests: camera -> engine -> alerts -> SQLite -> web API.

Face measurements come from a scripted test double so that the decision
pipeline can be checked against known ground truth. The real application
never uses these doubles.
"""
import csv
import io
import os
import tempfile
import time
import unittest

import cv2
import numpy as np

from camera import Camera, CameraUnavailableError, FPSCounter, is_valid_frame, parse_source
from config import AppConfig
from dashboard import create_app
from engine import MonitoringEngine
from logger import EventLogger
from scripts.evaluate import Episode, match_events
from tests.helpers import NoPhone, ScriptedFaceDetector

FPS = 20


def write_video(path, seconds, fps=FPS):
    w = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), fps, (640, 480))
    for i in range(int(seconds * fps)):
        f = np.full((480, 640, 3), 40, np.uint8)
        cv2.putText(f, str(i), (20, 60), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
        w.write(f)
    w.release()


def script(t):
    """Ground truth: eyes closed 3.0-5.5 s, head turned 7-10 s, face gone 10-14 s."""
    if 3.0 <= t < 5.5:
        return {"ear": 0.08}
    if 7.0 <= t < 10.0:
        return {"ear": 0.30, "yaw": 50}
    if t >= 10.0:
        return None
    return {"ear": 0.30}


class TestCamera(unittest.TestCase):
    def test_parse_source(self):
        self.assertEqual(parse_source("0"), 0)
        self.assertEqual(parse_source(" 2 "), 2)
        self.assertEqual(parse_source("clip.mp4"), "clip.mp4")

    def test_invalid_frames(self):
        self.assertFalse(is_valid_frame(None))
        self.assertFalse(is_valid_frame(np.zeros((10, 10), np.uint8)))
        self.assertFalse(is_valid_frame(np.zeros((0, 10, 3), np.uint8)))
        self.assertFalse(is_valid_frame(np.zeros((10, 10, 3), np.float32)))
        self.assertTrue(is_valid_frame(np.zeros((10, 10, 3), np.uint8)))

    def test_missing_file_raises(self):
        with self.assertRaises(CameraUnavailableError):
            Camera("/definitely/not/here.mp4").open()

    def test_video_file_reads_to_end_and_releases(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "v.avi")
            write_video(p, 1.0)
            cam = Camera(p, realtime_video=False).open()
            n = 0
            while True:
                ok, frame = cam.read()
                if not ok:
                    break
                n += 1
            self.assertTrue(cam.ended)
            self.assertFalse(cam.lost)
            self.assertEqual(n, FPS)
            self.assertAlmostEqual(cam.media_time_s, 1.0, places=2)
            cam.release()
            self.assertFalse(cam.is_open)

    def test_fps_counter(self):
        c = FPSCounter(alpha=1.0)
        c.tick(0.0)
        self.assertAlmostEqual(c.tick(0.05), 20.0)


class FlakyCamera:
    """Delivers a few frames, then stops (simulates unplugging a USB webcam)."""
    is_file = False
    max_failed_reads = 5

    def __init__(self, good_frames=10):
        self.left = good_frames
        self.fails = 0
        self.lost = self.ended = False
        self.reopen_calls = 0
        self.released = False

    def open(self):
        return self

    def read(self):
        time.sleep(0.005)
        if self.left > 0:
            self.left -= 1
            return True, np.zeros((480, 640, 3), np.uint8)
        self.fails += 1
        if self.fails >= self.max_failed_reads:
            self.lost = True
        return False, None

    def reopen(self):
        self.reopen_calls += 1
        return False

    def release(self):
        self.released = True

    @property
    def media_time_s(self):
        return 0.0


class EngineTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.video = os.path.join(self.tmp.name, "drive.avi")
        write_video(self.video, 14)
        self.cfg = AppConfig()
        self.cfg.camera.realtime_video = False
        self.cfg.camera.reconnect_interval_s = 0.05
        self.cfg.storage.incidents_dir = os.path.join(self.tmp.name, "incidents")
        self.cfg.storage.contacts_file = os.path.join(self.tmp.name, "contacts.json")
        self.cfg.storage.profiles_file = os.path.join(self.tmp.name, "profiles.json")
        self.logger = EventLogger(os.path.join(self.tmp.name, "t.db"))

    def tearDown(self):
        self.logger.close()
        self.tmp.cleanup()

    def engine(self, face=True, camera_factory=None):
        return MonitoringEngine(
            self.cfg, self.logger,
            face_detector_factory=(lambda: ScriptedFaceDetector(script)) if face else None,
            phone_detector_factory=lambda: NoPhone(),
            camera_factory=camera_factory)


class TestEnginePipeline(EngineTestBase):
    def test_scripted_drive_produces_expected_events(self):
        eng = self.engine()
        info = eng.start_session(self.video, "Tester", background=False)
        sid = info["session_id"]
        events = {e["event_type"]: e for e in self.logger.recent_events(sid)}
        self.assertEqual(set(events), {"PROLONGED_EYE_CLOSURE", "LOOKING_AWAY", "FACE_NOT_VISIBLE"})

        pec = events["PROLONGED_EYE_CLOSURE"]
        self.assertAlmostEqual(pec["duration_s"], 1.0, delta=0.15)      # alarm from 4.5 s to 5.5 s
        self.assertGreaterEqual(pec["evidence"]["closure_s"], 2.3)
        self.assertEqual(pec["severity"], "critical")

        away = events["LOOKING_AWAY"]
        self.assertGreater(away["evidence"]["abs_yaw_deg"], 30)
        self.assertEqual(away["evidence"]["direction"], "image-left")

        face = events["FACE_NOT_VISIBLE"]
        self.assertGreaterEqual(face["evidence"]["missing_s"], 3.0)

        s = self.logger.get_session(sid)
        self.assertEqual(s["status"], "completed")
        self.assertEqual(s["frames_processed"], 14 * FPS)
        self.assertGreaterEqual(len(self.logger.metrics_for(sid)), 13)   # ~1 sample per second
        self.assertEqual(eng.camera_status, "ended")

    def test_no_face_model_means_no_detection_events(self):
        def failing():
            from face_landmarks import ModelLoadError
            raise ModelLoadError("model missing (test)")
        eng = MonitoringEngine(self.cfg, self.logger, face_detector_factory=failing,
                               phone_detector_factory=lambda: NoPhone())
        info = eng.start_session(self.video, "NoModel", background=False)
        self.assertEqual(self.logger.recent_events(info["session_id"]), [])
        st = eng.get_status()
        self.assertFalse(st["models"]["face"]["available"])
        self.assertIn("model missing", st["models"]["face"]["reason"])
        self.assertIsNone(st["attention"])

    def test_calibration_sets_baseline(self):
        calib_script = lambda t: {"ear": 0.36, "yaw": 20, "pitch": -5}
        eng = MonitoringEngine(self.cfg, self.logger,
                               face_detector_factory=lambda: ScriptedFaceDetector(calib_script),
                               phone_detector_factory=lambda: NoPhone())
        def on_frame(img, status):           # press "Calibrate" on the first frame
            if eng.frames == 1:
                eng.request_calibration()
        eng.start_session(self.video, "Cal", background=False, on_frame=on_frame)
        b = eng.baseline
        self.assertIsNotNone(b, eng.calibration.message)
        self.assertAlmostEqual(b["open_ear"], 0.36, places=3)
        self.assertAlmostEqual(b["yaw"], 20, delta=0.5)
        # the adaptive eye model is anchored to the calibrated per-eye levels ...
        self.assertEqual(eng.eyes.calibrated, {"left": 0.36, "right": 0.36})
        # ... and with no blinks seen yet the effective threshold is 70 % of the open eye
        self.assertAlmostEqual(eng.eye_signal.ear_threshold, 0.36 * 0.7, places=3)
        # head held at the calibrated 20 degrees is "forward": no LOOKING_AWAY
        self.assertNotIn("LOOKING_AWAY", [e["event_type"] for e in self.logger.recent_events()])

    def test_camera_loss_logged_and_released(self):
        cam = FlakyCamera()
        eng = self.engine(camera_factory=lambda src: cam)
        eng.start_session("0", "Unplug")
        deadline = time.time() + 5
        while time.time() < deadline and not eng.alerts.open_events:
            time.sleep(0.05)
        time.sleep(0.3)
        st = eng.get_status()
        self.assertEqual(st["camera"]["status"], "lost")
        self.assertEqual(st["alerts"]["current"]["event_type"], "CAMERA_UNAVAILABLE")
        sid = eng.stop_session()
        self.assertTrue(cam.released)
        self.assertGreaterEqual(cam.reopen_calls, 1)
        types = [e["event_type"] for e in self.logger.recent_events(sid)]
        self.assertIn("CAMERA_UNAVAILABLE", types)
        self.assertIsNotNone(self.logger.recent_events(sid)[0]["ended_at"])


class TestWebAPI(EngineTestBase):
    def setUp(self):
        super().setUp()
        self.cfg.camera.realtime_video = True       # keep the session alive long enough
        self.eng = self.engine()
        from pathlib import Path
        app = create_app(self.eng, self.cfg, settings_path=Path(self.tmp.name) / "settings.json",
                         upload_dir=Path(self.tmp.name) / "uploads")
        app.testing = True
        self.c = app.test_client()

    def tearDown(self):
        self.eng.shutdown()
        super().tearDown()

    def test_health_and_settings(self):
        r = self.c.get("/api/health").get_json()
        self.assertTrue(r["ok"])
        s = self.c.get("/api/settings").get_json()
        self.assertIn("drowsiness", s)
        self.assertNotIn("server", s)
        r = self.c.put("/api/settings", json={"drowsiness": {"prolonged_closure_s": 2.0}})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.cfg.drowsiness.prolonged_closure_s, 2.0)
        self.assertEqual(self.c.put("/api/settings", json={"server": {"port": 1}}).status_code, 400)
        self.assertEqual(self.c.put("/api/settings", json={"drowsiness": {"bogus": 1}}).status_code, 400)

    def test_bad_source_reports_error(self):
        r = self.c.post("/api/session/start", json={"source": "/no/such/video.mp4"})
        self.assertEqual(r.status_code, 409)
        self.assertIn("Could not open", r.get_json()["error"])
        self.assertEqual(self.c.post("/api/session/stop").status_code, 409)

    def test_session_flow_and_exports(self):
        r = self.c.post("/api/session/start", json={"source": self.video, "driver": "API"})
        self.assertEqual(r.status_code, 200, r.get_json())
        sid = r.get_json()["session_id"]
        self.assertEqual(self.c.post("/api/session/start", json={"source": self.video}).status_code, 409)
        time.sleep(0.6)
        st = self.c.get("/api/status").get_json()
        self.assertTrue(st["running"])
        self.assertGreater(st["frames"], 0)
        self.assertEqual(self.c.post("/api/calibrate").status_code, 200)
        self.assertEqual(self.c.post("/api/alarm/ack").status_code, 200)
        self.assertEqual(self.c.delete(f"/api/sessions/{sid}").status_code, 409)   # still running
        self.assertEqual(self.c.post("/api/session/stop").status_code, 200)

        detail = self.c.get(f"/api/sessions/{sid}").get_json()
        self.assertEqual(detail["session"]["driver_label"], "API")
        self.assertIn("timeline", detail)
        csv_text = self.c.get(f"/api/export/events.csv?session_id={sid}").get_data(as_text=True)
        self.assertTrue(csv_text.startswith("event_id,session_id"))
        m = self.c.get(f"/api/export/metrics.csv?session_id={sid}")
        self.assertEqual(m.headers["Content-Type"].split(";")[0], "text/csv")
        self.assertEqual(self.c.get("/api/export/metrics.csv").status_code, 400)
        self.assertEqual(self.c.delete(f"/api/sessions/{sid}").status_code, 200)
        self.assertEqual(self.c.get(f"/api/sessions/{sid}").status_code, 404)

    def test_upload_validation(self):
        r = self.c.post("/api/upload", data={"video": (io.BytesIO(b"x"), "evil.exe")},
                        content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)
        r = self.c.post("/api/upload", data={"video": (io.BytesIO(b"fake"), "clip.mp4")},
                        content_type="multipart/form-data")
        body = r.get_json()
        self.assertTrue(body["ok"])
        self.assertNotIn("clip", os.path.basename(body["source"]))   # server-generated name
        self.assertTrue(body["source"].startswith(self.tmp.name))

    def test_pages_served(self):
        for path in ("/", "/static/app.js", "/static/styles.css"):
            r = self.c.get(path)
            self.assertEqual(r.status_code, 200, path)
            r.close()
        self.assertEqual(self.c.get("/static/../config.py").status_code, 404)


class TestEvaluationMetrics(unittest.TestCase):
    def test_matching(self):
        truth = [Episode("PROLONGED_EYE_CLOSURE", 10, 13), Episode("PROLONGED_EYE_CLOSURE", 30, 32),
                 Episode("LOOKING_AWAY", 50, 55)]
        pred = [Episode("PROLONGED_EYE_CLOSURE", 11.5, 13), Episode("PROLONGED_EYE_CLOSURE", 70, 72),
                Episode("LOOKING_AWAY", 52, 55)]
        r = match_events(pred, truth, tolerance=1.0, duration_s=3600)
        pec = r["PROLONGED_EYE_CLOSURE"]
        self.assertEqual((pec["tp"], pec["fp"], pec["fn"]), (1, 1, 1))
        self.assertEqual(pec["precision"], 0.5)
        self.assertEqual(pec["recall"], 0.5)
        self.assertEqual(pec["mean_latency_s"], 1.5)
        self.assertEqual(pec["false_alarms_per_hour"], 1.0)
        self.assertEqual(r["ALL"]["tp"], 2)
        self.assertEqual(r["LOOKING_AWAY"]["f1"], 1.0)

    def test_one_truth_matches_once(self):
        truth = [Episode("LOOKING_AWAY", 0, 10)]
        pred = [Episode("LOOKING_AWAY", 2, 3), Episode("LOOKING_AWAY", 5, 6)]
        r = match_events(pred, truth)
        self.assertEqual((r["ALL"]["tp"], r["ALL"]["fp"]), (1, 1))

    def test_empty(self):
        r = match_events([], [])
        self.assertIsNone(r["ALL"]["precision"])


if __name__ == "__main__":
    unittest.main()
