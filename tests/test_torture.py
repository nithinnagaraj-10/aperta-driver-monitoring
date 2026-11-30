"""Torture tests: broken and extreme videos through the REAL MediaPipe models,
and corrupted data files on disk. The app must never crash, hang, or lose
the ability to run the next session.

Run: python -m pytest tests/test_torture.py -q
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import time
import unittest
from pathlib import Path

import cv2
import numpy as np


from config import AppConfig
from engine import MonitoringEngine
from logger import EventLogger

ROOT = Path(__file__).resolve().parent.parent
HAVE_MODELS = (ROOT / "models" / "face_landmarker.task").is_file() and (ROOT / "models" / "efficientdet_lite0.tflite").is_file()


class CrashCatcher(logging.Handler):
    def __init__(self):
        super().__init__(logging.ERROR)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def write(path, frames, fps=15, color=True, fourcc="MJPG"):
    h, w = frames[0].shape[:2]
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*fourcc), fps, (w, h), isColor=color)
    assert vw.isOpened(), f"cannot write {path}"
    for f in frames:
        vw.write(f)
    vw.release()
    return path


def solid(v, n=20, w=320, h=240):
    return [np.full((h, w, 3), v, np.uint8) for _ in range(n)]


def noise(n=20, w=320, h=240, seed=1):
    rng = np.random.default_rng(seed)
    return [rng.integers(0, 256, (h, w, 3), np.uint8) for _ in range(n)]


def strobe(n=30, w=320, h=240):
    return [np.full((h, w, 3), 255 if i % 2 else 0, np.uint8) for i in range(n)]


def cartoon_face(n=40, w=640, h=480):
    """A crude drawn face moving and 'blinking' - enough to make detectors work hard."""
    out = []
    for i in range(n):
        f = np.full((h, w, 3), 180, np.uint8)
        cx = w // 2 + int(80 * np.sin(i / 5))
        cv2.ellipse(f, (cx, h // 2), (110, 150), 0, 0, 360, (150, 170, 210), -1)
        eye_h = 2 if (i // 6) % 2 else 14
        for dx in (-45, 45):
            cv2.ellipse(f, (cx + dx, h // 2 - 40), (22, eye_h), 0, 0, 360, (40, 40, 40), -1)
        cv2.ellipse(f, (cx, h // 2 + 60), (40, 8 + (i % 20)), 0, 0, 360, (60, 40, 120), -1)
        out.append(f)
    return out


class TortureBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.catcher = CrashCatcher()
        logging.getLogger().addHandler(self.catcher)

    def tearDown(self):
        logging.getLogger().removeHandler(self.catcher)
        for _ in range(20):
            try:
                self.tmp.cleanup()
                break
            except PermissionError:
                time.sleep(0.25)

    def cfg(self):
        c = AppConfig()
        c.camera.realtime_video = False
        c.camera.reconnect_interval_s = 0.05
        c.storage.incidents_dir = str(self.t / "incidents")
        c.storage.contacts_file = str(self.t / "contacts.json")
        c.storage.profiles_file = str(self.t / "profiles.json")
        c.emergency.ntfy_server = "http://127.0.0.1:9"     # never reach a real person
        c.emergency.webhook_url = ""
        return c

    def crashes(self):
        return [r for r in self.catcher.records if "crash" in r.getMessage().lower() or r.exc_info]

    def run_to_end(self, eng, source, timeout=90):
        eng.start_session(str(source), "Torture")
        end = time.time() + timeout
        while eng.running and time.time() < end:
            time.sleep(0.05)
        still = eng.running
        eng.stop_session()
        self.assertFalse(still, f"session on {source} did not finish within {timeout}s (hang?)")


@unittest.skipUnless(HAVE_MODELS, "real models not downloaded (python scripts/download_models.py)")
class TestRealModelsOnHostileVideo(TortureBase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory()
        d = Path(cls.tmpdir.name)
        cls.videos = {
            "black": write(d / "black.avi", solid(0)),
            "white": write(d / "white.avi", solid(255)),
            "noise": write(d / "noise.avi", noise()),
            "strobe": write(d / "strobe.avi", strobe()),
            "tiny_2x2": write(d / "tiny.avi", solid(128, n=10, w=2, h=2)),
            "odd_17x13": write(d / "odd.avi", noise(n=10, w=17, h=13)),
            "one_frame": write(d / "one.avi", solid(100, n=1)),
            "huge_4k": write(d / "huge.avi", noise(n=3, w=3840, h=2160)),
            "tall_portrait": write(d / "tall.avi", noise(n=10, w=240, h=1600)),
            "grayscale": write(d / "gray.avi", [f[:, :, 0].copy() for f in noise(n=10)], color=False),
            "cartoon_face": write(d / "face.avi", cartoon_face()),
            "fps_1": write(d / "fps1.avi", cartoon_face(n=8), fps=1),
            "fps_120": write(d / "fps120.avi", cartoon_face(n=60), fps=120),
        }
        good = d / "face.avi"
        raw = good.read_bytes()
        cls.broken = {
            "zero_bytes": d / "zero.avi",
            "random_bytes": d / "random.mp4",
            "text_file": d / "text.avi",
            "truncated": d / "trunc.avi",
            "header_only": d / "header.avi",
        }
        cls.broken["zero_bytes"].write_bytes(b"")
        cls.broken["random_bytes"].write_bytes(os.urandom(50_000))
        cls.broken["text_file"].write_text("definitely not a video\n" * 100)
        cls.broken["truncated"].write_bytes(raw[: len(raw) // 2])
        cls.broken["header_only"].write_bytes(raw[:300])

    @classmethod
    def tearDownClass(cls):
        cls.tmpdir.cleanup()

    def setUp(self):
        super().setUp()
        self.logger = EventLogger(str(self.t / "t.db"))
        self.eng = MonitoringEngine(self.cfg(), self.logger)     # real face + phone models

    def tearDown(self):
        self.eng.shutdown()
        self.logger.close()
        super().tearDown()

    def test_models_really_loaded(self):
        s = self.eng.get_status()
        self.assertTrue(s["models"], s)
        self.assertIsNotNone(self.eng.face_detector, "face model did not load - torture tests would be meaningless")

    def test_extreme_videos_never_crash_the_pipeline(self):
        for name, path in self.videos.items():
            with self.subTest(video=name):
                before = len(self.crashes())
                self.run_to_end(self.eng, path)
                new = self.crashes()[before:]
                self.assertEqual(new, [], f"{name}: {[r.getMessage() for r in new]}")
                sess = self.logger.get_session(self.eng.session_id)
                self.assertNotIn("error", str(sess.get("notes") or ""), f"{name}: {sess}")

    def test_broken_files_are_rejected_cleanly(self):
        from camera import CameraUnavailableError
        for name, path in self.broken.items():
            with self.subTest(file=name):
                before = len(self.crashes())
                try:
                    self.run_to_end(self.eng, path, timeout=30)
                except CameraUnavailableError:
                    pass       # the right answer for an unreadable file
                self.assertEqual(self.crashes()[before:], [], name)
                self.assertFalse(self.eng.running)
        # and the engine still works afterwards
        self.run_to_end(self.eng, self.videos["cartoon_face"])

    def test_reports_from_real_sessions(self):
        import report  # noqa: F401  - PDF dependencies must import
        self.run_to_end(self.eng, self.videos["cartoon_face"])
        sid = self.eng.session_id
        from dashboard import create_app
        app = create_app(self.eng, self.eng.cfg, settings_path=self.t / "s.json", upload_dir=self.t / "u")
        c = app.test_client()
        r = c.get(f"/api/sessions/{sid}/report.pdf")
        self.assertEqual(r.status_code, 200, r.get_data()[:200])
        self.assertTrue(r.data.startswith(b"%PDF"))
        r = c.get(f"/api/export/dataset.zip?session_id={sid}")
        self.assertEqual(r.status_code, 200)


class TestCorruptedFilesOnDisk(TortureBase):
    GARBAGE = [b"", b"\x00\xff\xfe" * 1000, b"{", b"[]", b"null", b"42", b'"text"',
               b'{"contacts": "nope"}', b'{"contacts": [1, "x", null, {"name": 5}]}',
               b'{"drowsiness": {"ear_threshold": "NaN"}}', b'{"drowsiness": []}',
               json.dumps({"x": "y" * 3_000_000}).encode()]

    def test_corrupt_settings_file(self):
        for g in self.GARBAGE:
            p = self.t / "settings.json"
            p.write_bytes(g)
            cfg = AppConfig.load(p)          # must not raise
            self.assertIsInstance(cfg, AppConfig)

    def test_corrupt_contacts_file(self):
        from emergency import ContactsStore
        for g in self.GARBAGE:
            p = self.t / "contacts.json"
            p.write_bytes(g)
            store = ContactsStore(p)
            for c in store.all():
                self.assertIsInstance(c, dict)
            store.add({"name": "Recover", "ntfy_topic": "recover-topic"})   # still usable

    def test_corrupt_profiles_file(self):
        for g in self.GARBAGE + [b'{"driver": {"ear_open": "x", "yaw0": null}}', b'{"driver": "str"}']:
            (self.t / "profiles.json").write_bytes(g)
            logger = EventLogger(str(self.t / f"p{abs(hash(g))}.db"))
            try:
                eng = MonitoringEngine(self.cfg(), logger, face_detector_factory=None, phone_detector_factory=None)
                eng.shutdown()
            finally:
                logger.close()
            self.assertEqual(self.crashes(), [], g[:40])

    def test_corrupt_database_file(self):
        db = self.t / "bad.db"
        for g in [b"\x00" * 4096, os.urandom(8192), b"SQLite format 3\x00" + os.urandom(4000), b"hello"]:
            db.write_bytes(g)
            for extra in ("-wal", "-shm"):
                Path(str(db) + extra).unlink(missing_ok=True)
            logger = EventLogger(str(db))      # must not raise
            try:
                logger.list_sessions(10)
                logger.recent_events(None, 10)
                eng = MonitoringEngine(self.cfg(), logger, face_detector_factory=None, phone_detector_factory=None)
                self.assertIsInstance(eng.get_status(), dict)
                eng.shutdown()
            finally:
                logger.close()

    def test_database_file_is_a_directory(self):
        d = self.t / "dir.db"
        d.mkdir()
        logger = EventLogger(str(d))
        try:
            self.assertFalse(logger.healthy)
            logger.list_sessions(5)
        finally:
            logger.close()


if __name__ == "__main__":
    unittest.main()


class TestSettingsAreAtomic(unittest.TestCase):
    def test_half_bad_update_changes_nothing(self):
        cfg = AppConfig()
        before = cfg.to_dict()
        name = next(iter(before["drowsiness"]))
        with self.assertRaises(ValueError):
            cfg.update_from_dict({"drowsiness": {name: before["drowsiness"][name]},
                                  "alerts": {"no_such_setting": 1}}, editable_only=True)
        self.assertEqual(cfg.to_dict(), before)

    def test_method_names_are_not_sections(self):
        cfg = AppConfig()
        for bad in ("to_dict", "__class__", "update_from_dict", "EDITABLE_SECTIONS"):
            with self.assertRaises(ValueError):
                cfg.update_from_dict({bad: {}})
