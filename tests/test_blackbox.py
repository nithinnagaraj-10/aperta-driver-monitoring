"""Black-box clips (ring buffer around incidents) and the merged timeline."""
import os
import tempfile
import unittest

import numpy as np

from blackbox import build_timeline
from config import IncidentConfig
from incidents import IncidentRecorder
from logger import EventLogger


class TestClips(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lg = EventLogger(os.path.join(self.tmp.name, "t.db"))
        self.sid = self.lg.start_session("A", "0", {})
        self.rec = IncidentRecorder(IncidentConfig(clip_pre_s=4, clip_post_s=3, clip_fps=5, max_clips_per_session=2),
                                    os.path.join(self.tmp.name, "inc"), self.lg)
        self.rec.start_session()

    def tearDown(self):
        self.rec.stop()
        self.lg.close()
        self.tmp.cleanup()

    def feed(self, t0, t1, fps=20):
        t = t0
        while t < t1:
            self.rec.observe(1000 + t, np.full((480, 640, 3), int(t * 10) % 255, np.uint8))
            t += 1 / fps
        return t

    def test_clip_contains_before_and_after(self):
        self.feed(0, 10)
        self.assertTrue(self.rec.begin_clip(self.sid, 7, "started", "PROLONGED_EYE_CLOSURE", "critical", 1010.0))
        self.feed(10, 14)
        self.rec.flush()
        clips = self.lg.clips_for(self.sid)
        self.assertEqual(len(clips), 1)
        c = clips[0]
        self.assertGreaterEqual(c["frames"], 30)          # ~4 s before + 3 s after at 5 fps
        self.assertLessEqual(c["frames"], 38)
        self.assertLess(c["times"][0], -3.5)
        self.assertGreater(c["times"][-1], 2.5)
        p = self.rec.clip_frame(c["dir"], 0)
        self.assertIsNotNone(p)
        self.assertIsNone(self.rec.clip_frame("../../", 0))
        self.assertIsNone(self.rec.clip_frame(c["dir"], 999))

    def test_cap_and_session_end_flush(self):
        self.feed(0, 2)
        self.assertTrue(self.rec.begin_clip(self.sid, 1, "started", "LOOKING_AWAY", "warning", 1002.0))
        self.assertTrue(self.rec.begin_clip(self.sid, 2, "started", "LOOKING_AWAY", "warning", 1002.0))
        self.assertFalse(self.rec.begin_clip(self.sid, 3, "started", "LOOKING_AWAY", "warning", 1002.0))
        self.feed(2, 3)                                  # session ends before the 3 s after-part
        self.rec.finish_clips()
        self.rec.flush()
        self.assertEqual(len(self.lg.clips_for(self.sid)), 2)


class TestTimeline(unittest.TestCase):
    def test_order_and_links(self):
        s = {"started_at": 100.0, "ended_at": 200.0, "driver_label": "A", "status": "completed"}
        ev = [{"id": 1, "event_type": "PROLONGED_EYE_CLOSURE", "severity": "critical", "started_at": 120.0,
               "ended_at": 126.0, "duration_s": 6.0, "evidence": {"closure_s": 7}, "risk_level": "critical"}]
        snaps = [{"id": 5, "event_id": 1, "ts": 120.0, "kind": "started"},
                 {"id": 6, "event_id": 1, "ts": 122.5, "kind": "emergency"}]
        clips = [{"id": 9, "event_id": 1, "kind": "started"}]
        resp = [{"event_type": "PROLONGED_EYE_CLOSURE", "started_at": 120.0, "response_s": 4.0,
                 "outcome": "acknowledged", "level": "emergency", "ignored": 0}]
        rec = [{"kind": "emergency", "recovered_at": 250.0, "duration_s": 130, "resets": 0}]
        elog = [{"ts": 122.6, "stage": "countdown", "detail": "Prolonged eye closure"}]
        tl = build_timeline(s, ev, snaps, clips, resp, rec, elog)
        kinds = [x["kind"] for x in tl]
        self.assertEqual(kinds[0], "session")
        self.assertEqual([x["t"] for x in tl], sorted(x["t"] for x in tl))
        inc = next(x for x in tl if x["kind"] == "incident")
        self.assertEqual((inc["snapshot_id"], inc["clip_id"]), (5, 9))
        self.assertIn("EMERGENCY", next(x for x in tl if x["kind"] == "escalation")["title"])
        self.assertIn("pressed I'm alert", next(x for x in tl if x["kind"] == "response")["title"])
        self.assertTrue(any(x["kind"] == "recovered" for x in tl))


if __name__ == "__main__":
    unittest.main()
