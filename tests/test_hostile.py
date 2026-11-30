"""Hostile tests: every API route is attacked with malformed, oversized,
wrong-typed and malicious input. The server must never answer 500, never
hang, never leak a traceback, and never write outside its data folders.

Run: python -m pytest tests/test_hostile.py -q
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from config import AppConfig
from dashboard import create_app
from engine import MonitoringEngine
from logger import EventLogger
from tests.helpers import NoPhone, ScriptedFaceDetector
from tests.test_integration import script, write_video

# Values chosen to break naive parsing: wrong types, huge, unicode, injection, NaN/inf.
NASTY_VALUES = [
    None, True, False, 0, -1, 2 ** 63, -(2 ** 63), 1e308, -1e308, float("nan"), float("inf"),
    "", " ", "0", "-1", "abc", "NaN", "Infinity", "1e999", "null", "true",
    "x" * 100_000, "\u0000", "\ud800" if False else "\u202e", "😀" * 50, "名前",
    "../../../../etc/passwd", "..\\..\\windows\\win.ini", "C:\\Windows\\System32\\cmd.exe",
    "'; DROP TABLE sessions; --", "<script>alert(1)</script>", "{{7*7}}", "%s%s%s%n",
    [], [1, 2], {}, {"a": {"b": {"c": None}}},
]
NASTY_BODIES = [
    b"", b"{", b"null", b"[]", b"\"str\"", b"123", b"\xff\xfe\x00garbage",
    b"{" * 5000 + b"}" * 5000,                     # deep nesting
    json.dumps({"x": "y" * 2_000_000}).encode(),   # 2 MB string
]


class HostileBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.video = str(t / "drive.avi")
        write_video(self.video, 3)
        cfg = AppConfig()
        cfg.camera.realtime_video = True
        cfg.camera.reconnect_interval_s = 0.05
        cfg.storage.incidents_dir = str(t / "incidents")
        cfg.storage.contacts_file = str(t / "contacts.json")
        cfg.storage.profiles_file = str(t / "profiles.json")
        cfg.emergency.ntfy_server = "http://127.0.0.1:9"   # unreachable: never notify real people
        cfg.emergency.webhook_url = ""
        self.cfg = cfg
        self.logger = EventLogger(str(t / "t.db"))
        self.eng = MonitoringEngine(cfg, self.logger,
                                    face_detector_factory=lambda: ScriptedFaceDetector(script),
                                    phone_detector_factory=lambda: NoPhone())
        self.settings_path = t / "settings.json"
        app = create_app(self.eng, cfg, settings_path=self.settings_path, upload_dir=t / "uploads")
        app.testing = False                     # real error handling: 500s are returned, not raised
        self.app = app
        self.c = app.test_client()

    def tearDown(self):
        self.eng.shutdown()
        self.logger.close()
        # Windows may hold the SQLite file for a moment after close; retry the cleanup
        for _ in range(20):
            try:
                self.tmp.cleanup()
                break
            except PermissionError:
                time.sleep(0.25)

    def assertSane(self, r, where):
        self.assertLess(r.status_code, 500, f"{where} -> {r.status_code}: {r.get_data()[:300]!r}")
        body = r.get_data(as_text=True) if r.mimetype and ("json" in r.mimetype or "text" in r.mimetype) else ""
        self.assertNotIn("Traceback", body, where)

    def routes(self):
        skip = {"/video_feed", "/api/stream", "/static/<path:name>"}  # infinite streams / static
        out = []
        for rule in self.app.url_map.iter_rules():
            if rule.rule in skip or rule.endpoint == "static":
                continue
            for m in rule.methods - {"HEAD", "OPTIONS"}:
                out.append((m, rule))
        return out

    @staticmethod
    def fill(rule, value):
        path = rule.rule
        for arg in rule.arguments:
            path = path.replace(f"<int:{arg}>", str(value)).replace(f"<{arg}>", str(value))
        return path


class TestEveryRouteSurvivesGarbage(HostileBase):
    def test_every_route_with_nasty_json_bodies(self):
        for method, rule in self.routes():
            if "privacy/delete-all" in rule.rule:
                continue  # covered separately: it legitimately wipes data
            path = self.fill(rule, 1)
            for body in NASTY_BODIES:
                r = self.c.open(path, method=method, data=body, content_type="application/json")
                self.assertSane(r, f"{method} {path} body={body[:30]!r}")
            for v in NASTY_VALUES:
                payload = {k: v for k in ("source", "driver", "name", "phone", "email", "ntfy_topic",
                                          "telegram_chat_id", "lat", "lon", "accuracy", "speed",
                                          "heading", "scenario", "relation", "message")}
                try:
                    data = json.dumps(payload, allow_nan=True)
                except (TypeError, ValueError):
                    continue
                r = self.c.open(path, method=method, data=data, content_type="application/json")
                self.assertSane(r, f"{method} {path} value={str(v)[:30]!r}")
                if method == "POST" and rule.rule == "/api/session/start":
                    self.c.post("/api/session/stop")
                if method == "POST" and "emergency/sos" in rule.rule:
                    self.c.post("/api/emergency/cancel")

    def test_every_route_with_nasty_path_and_query_params(self):
        weird_ids = ["0", "-1", "999999999999999999999", "abc", "%00", "..%2F..%2Fetc", "1.5", "😀"]
        weird_q = ["session_id=abc", "session_id=-5", "session_id=99999999999999999999", "limit=-1",
                   "limit=abc", "limit=100000000", "session_id=1&session_id=2", "inline=%00",
                   "lat=abc&lon=def", "lat=91&lon=181", "radius=-1", "radius=1e9"]
        for method, rule in self.routes():
            if "privacy/delete-all" in rule.rule:
                continue
            ids = weird_ids if rule.arguments else ["-"]
            for i in ids:
                path = self.fill(rule, i)
                for q in weird_q:
                    r = self.c.open(f"{path}?{q}", method=method)
                    self.assertSane(r, f"{method} {path}?{q}")

    def test_wrong_content_types(self):
        for method, rule in self.routes():
            if method == "GET" or "privacy/delete-all" in rule.rule:
                continue
            path = self.fill(rule, 1)
            for ct, data in [("text/plain", "hello"), ("application/x-www-form-urlencoded", "a=b&c"),
                             ("multipart/form-data; boundary=zzz", "--zzz\r\nbroken"),
                             ("application/json; charset=latin-1", '{"a":"\xe9"}'), (None, None)]:
                r = self.c.open(path, method=method, data=data, content_type=ct)
                self.assertSane(r, f"{method} {path} ct={ct}")


class TestTargetedAttacks(HostileBase):
    def test_session_start_cannot_open_arbitrary_files_or_devices(self):
        for src in ["C:\\Windows\\win.ini", "/etc/passwd", "../../README.md", "\\\\server\\share\\x.mp4",
                    "http://example.com/x.mp4", "rtsp://10.0.0.1/stream", "99", "-1", "1e3", "0x10"]:
            r = self.c.post("/api/session/start", json={"source": src, "driver": "x"})
            self.assertSane(r, f"start {src}")
            self.c.post("/api/session/stop")

    def test_upload_attacks(self):
        cases = [
            ("evil.exe", b"MZ" + b"\0" * 100),
            ("../../escape.mp4", b"\0" * 100),
            ("..\\..\\escape.mp4", b"\0" * 100),
            ("noext", b"\0" * 10),
            ("fake.mp4", b"this is not a video at all"),
            ("empty.mp4", b""),
            ("CON.mp4", b"\0" * 10),
            ("a" * 300 + ".mp4", b"\0" * 10),
            ("😀.mp4", b"\0" * 10),
        ]
        for name, data in cases:
            r = self.c.post("/api/upload", data={"file": (io.BytesIO(data), name)},
                            content_type="multipart/form-data")
            self.assertSane(r, f"upload {name}")
        r = self.c.post("/api/upload", data={}, content_type="multipart/form-data")
        self.assertSane(r, "upload no file")
        # nothing may have escaped the upload folder
        root = Path(self.tmp.name)
        for p in root.parent.glob("escape.mp4"):
            self.fail(f"upload escaped to {p}")
        self.assertFalse((root / "escape.mp4").exists())

    def test_fake_video_then_start_session(self):
        r = self.c.post("/api/upload", data={"file": (io.BytesIO(b"not a video" * 50), "fake.mp4")},
                        content_type="multipart/form-data")
        self.assertSane(r, "upload fake")
        j = r.get_json() or {}
        if j.get("ok") and j.get("source"):
            r = self.c.post("/api/session/start", json={"source": j["source"]})
            self.assertSane(r, "start fake upload")
            self.c.post("/api/session/stop")

    def test_settings_put_garbage_never_corrupts_settings(self):
        good = self.c.get("/api/settings").get_json()
        self.assertIsInstance(good, dict)

        def leaves(d, prefix=()):
            for k, v in d.items():
                if isinstance(v, dict):
                    yield from leaves(v, prefix + (k,))
                else:
                    yield prefix + (k,), v

        for keypath, _ in list(leaves(good))[:200]:
            for v in NASTY_VALUES:
                payload = cur = {}
                for k in keypath[:-1]:
                    cur[k] = {}
                    cur = cur[k]
                cur[keypath[-1]] = v
                try:
                    data = json.dumps(payload, allow_nan=True)
                except (TypeError, ValueError):
                    continue
                r = self.c.put("/api/settings", data=data, content_type="application/json")
                self.assertSane(r, f"settings {'.'.join(map(str, keypath))}={str(v)[:20]!r}")
        after = self.c.get("/api/settings")
        self.assertEqual(after.status_code, 200)
        # the stored file (if any) must still be valid JSON with finite numbers
        if self.settings_path.exists():
            txt = self.settings_path.read_text(encoding="utf-8")
            self.assertNotIn("NaN", txt)
            self.assertNotIn("Infinity", txt)
            json.loads(txt)
        # and the app must still be able to run a session
        r = self.c.post("/api/session/start", json={"source": self.video})
        self.assertSane(r, "start after settings abuse")
        self.c.post("/api/session/stop")

    def test_contacts_abuse(self):
        for v in NASTY_VALUES:
            for field in ("name", "phone", "email", "ntfy_topic", "telegram_chat_id", "relation"):
                body = {"name": "Ok", "ntfy_topic": "ok-topic", field: v}
                try:
                    data = json.dumps(body, allow_nan=True)
                except (TypeError, ValueError):
                    continue
                r = self.c.post("/api/emergency/contacts", data=data, content_type="application/json")
                self.assertSane(r, f"contact {field}={str(v)[:20]!r}")
        lst = self.c.get("/api/emergency/contacts").get_json()
        contacts = lst.get("contacts", lst) if isinstance(lst, dict) else lst
        self.assertLessEqual(len(contacts), 10, "contact limit not enforced")
        for c in contacts:
            for k, v in c.items():
                self.assertIsInstance(v, str)
                self.assertLessEqual(len(v), 120)
        # header injection attempt in ntfy topic / email must be rejected
        for bad in [{"name": "x", "ntfy_topic": "a\r\nX-Evil: 1"},
                    {"name": "x", "email": "a@b.com\r\nBcc: victim@x.com"},
                    {"name": "x", "phone": "+91 98765\n43210"},
                    {"name": "x", "telegram_chat_id": "123\n456"}]:
            r = self.c.post("/api/emergency/contacts", json=bad)
            self.assertEqual(r.status_code, 400, f"accepted {bad}")

    def test_update_and_delete_unknown_contact(self):
        for cid in ["nope", "../../x", "0" * 500, "%00"]:
            self.assertSane(self.c.put(f"/api/emergency/contacts/{cid}", json={"name": "a", "ntfy_topic": "b"}), cid)
            self.assertSane(self.c.delete(f"/api/emergency/contacts/{cid}"), cid)

    def test_profile_delete_traversal(self):
        for key in ["..", "..%2F..%2Fsettings", "%2e%2e", "con", "a" * 1000]:
            self.assertSane(self.c.delete(f"/api/profiles/{key}"), key)

    def test_emergency_state_machine_spam(self):
        seq = ["sos", "cancel", "all-clear", "test", "sos", "sos", "all-clear", "cancel", "cancel", "test"]
        for _ in range(5):
            for s in seq:
                self.assertSane(self.c.post(f"/api/emergency/{s}", json={}), s)
        self.assertEqual(self.c.get("/api/emergency").status_code, 200)

    def test_session_lifecycle_spam(self):
        for i in range(15):
            self.assertSane(self.c.post("/api/session/start", json={"source": self.video, "driver": f"d{i}"}), "start")
            self.assertSane(self.c.post("/api/session/start", json={"source": self.video}), "double start")
            self.assertSane(self.c.post("/api/calibrate"), "calibrate")
            self.assertSane(self.c.post("/api/alarm/ack"), "ack")
            self.assertSane(self.c.post("/api/session/stop"), "stop")
            self.assertSane(self.c.post("/api/session/stop"), "double stop")
        self.assertEqual(self.c.get("/api/status").status_code, 200)

    def test_reports_for_every_session_shape(self):
        # empty session, short session, deleted session, nonexistent session
        self.c.post("/api/session/start", json={"source": self.video})
        time.sleep(0.3)
        self.c.post("/api/session/stop")
        sessions = self.c.get("/api/sessions").get_json()
        ids = [s["id"] for s in (sessions.get("sessions", sessions) if isinstance(sessions, dict) else sessions)]
        for sid in ids + [0, 424242]:
            for u in [f"/api/sessions/{sid}", f"/api/sessions/{sid}/review", f"/api/sessions/{sid}/report.pdf",
                      f"/api/sessions/{sid}/report.pdf?inline=1", f"/api/export/session/{sid}.json",
                      f"/api/sessions/{sid}/blackbox", f"/api/export/dataset.zip?session_id={sid}",
                      f"/api/export/metrics.csv?session_id={sid}", f"/api/export/events.csv?session_id={sid}",
                      f"/api/export/incidents.csv?session_id={sid}"]:
                self.assertSane(self.c.get(u), u)
        for sid in ids:
            self.assertSane(self.c.delete(f"/api/sessions/{sid}"), "delete")
            self.assertSane(self.c.get(f"/api/sessions/{sid}/report.pdf"), "report after delete")


class TestConcurrency(HostileBase):
    def test_parallel_hammering(self):
        errors = []
        stop = time.time() + 8

        def worker(n):
            c = self.app.test_client()
            urls = ["/api/status", "/api/health", "/api/sessions", "/api/emergency", "/api/analytics",
                    "/api/privacy", "/api/settings", "/api/events?limit=50", "/api/profiles"]
            i = 0
            while time.time() < stop:
                try:
                    if n == 0 and i % 7 == 0:
                        r = c.post("/api/session/start", json={"source": self.video, "driver": "x"})
                    elif n == 1 and i % 7 == 3:
                        r = c.post("/api/session/stop")
                    elif n == 2 and i % 5 == 0:
                        r = c.post("/api/location", json={"lat": 12.9, "lon": 77.6, "accuracy": 5})
                    elif n == 3 and i % 9 == 0:
                        r = c.put("/api/settings", json={})
                    else:
                        r = c.get(urls[i % len(urls)])
                    if r.status_code >= 500:
                        errors.append((n, r.request.path if hasattr(r, "request") else "?", r.status_code,
                                       r.get_data(as_text=True)[:200]))
                except Exception as exc:  # noqa: BLE001
                    errors.append((n, "exception", repr(exc)))
                i += 1

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertFalse(any(t.is_alive() for t in threads), "deadlock: worker threads still alive")
        self.c.post("/api/session/stop")
        self.assertEqual(errors, [], f"{len(errors)} failures, first: {errors[:3]}")


if __name__ == "__main__":
    unittest.main()


class TestBrowserAttacks(HostileBase):
    """A malicious web page open in the same browser must not control Aperta."""

    def test_cross_site_post_is_blocked(self):
        evil = {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"}
        for path in ["/api/session/start", "/api/emergency/sos", "/api/privacy/delete-all",
                     "/api/emergency/test", "/api/upload"]:
            r = self.c.post(path, data="x", content_type="text/plain", headers=evil)
            self.assertEqual(r.status_code, 403, path)
        self.assertFalse(self.eng.running, "a cross-site request started the camera")
        r = self.c.post("/api/emergency/sos", headers={"Origin": "null"})
        self.assertEqual(r.status_code, 403)

    def test_dns_rebinding_host_is_blocked(self):
        r = self.c.get("/api/sessions", headers={"Host": "attacker.example:8000"})
        self.assertEqual(r.status_code, 403)

    def test_cross_site_embedding_of_data_is_blocked(self):
        r = self.c.get("/video_feed", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"})
        self.assertEqual(r.status_code, 403)

    def test_same_origin_dashboard_still_works(self):
        ok = {"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"}
        r = self.c.post("/api/session/start", json={"source": self.video}, headers=ok)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(self.c.post("/api/session/stop", headers=ok).status_code, 200)
        nav = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}
        self.assertEqual(self.c.get("/", headers=nav).status_code, 200)


class TestEmergencyDeliveryWorstCase(unittest.TestCase):
    def test_slow_channel_does_not_delay_the_others(self):
        from notifiers import Channel, Message, Result, dispatch

        class Slow(Channel):
            name = "slow"
            def configured(self): return True
            def target_for(self, c): return "x"
            def send(self, c, m):
                time.sleep(3)
                raise RuntimeError("timed out")

        class Fast(Channel):
            name = "fast"
            def __init__(self): self.at = None
            def configured(self): return True
            def target_for(self, c): return "y"
            def send(self, c, m):
                self.at = time.monotonic()
                return Result("fast", "y", True, "ok")

        class Broken(Channel):
            name = "broken"
            def configured(self): raise OSError("config exploded")

        fast = Fast()
        t0 = time.monotonic()
        res = dispatch([Slow(), Broken(), fast], [{"name": "a"}, {"name": "b"}], Message("t", "b"))
        self.assertLess(fast.at - t0, 1.0, "fast channel waited for the slow one")
        self.assertEqual([r.channel for r in res], ["slow", "slow", "fast", "fast"])
        self.assertEqual(sum(r.ok for r in res), 2)

    def test_dispatch_crash_does_not_freeze_the_emergency_screen(self):
        from config import EmergencyConfig
        from emergency import ContactsStore, EmergencyManager
        with tempfile.TemporaryDirectory() as d:
            store = ContactsStore(Path(d) / "c.json")
            store.add({"name": "Ravi", "ntfy_topic": "ravi-x"})

            def exploding_factory():
                raise RuntimeError("channel factory exploded")
            em = EmergencyManager(EmergencyConfig(countdown_s=1), store, channels_factory=exploding_factory)
            em.start_session(1, "Asha")
            em.manual_sos()
            end = time.time() + 5
            while em.state != em.NOTIFIED and time.time() < end:
                time.sleep(0.05)
            self.assertEqual(em.state, em.NOTIFIED)
            self.assertIn("0 of 1", em.message)
