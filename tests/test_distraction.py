"""Head pose estimation, looking-away decisions and phone temporal confirmation."""
import unittest

import numpy as np

from config import DistractionConfig, PhoneConfig
from distraction import (HeadPose, LookingAwayDetector, PhoneConfirmation, PhoneDetection,
                         PhoneDetector, describe_direction, estimate_head_pose, euler_to_rotation,
                         rotation_to_euler)
from tests.helpers import make_landmarks, W, H


class TestHeadPoseEstimation(unittest.TestCase):
    def test_euler_round_trip(self):
        for angles in [(0, 0, 0), (30, 0, 0), (0, -20, 0), (-35, 15, 10), (50, -25, -5)]:
            got = rotation_to_euler(euler_to_rotation(*angles))
            np.testing.assert_allclose(got, angles, atol=1e-6)

    def test_recovers_known_pose_from_landmarks(self):
        for yaw, pitch in [(0, 0), (25, 0), (-40, 0), (0, 15), (0, -20), (30, 10)]:
            pose = estimate_head_pose(make_landmarks(yaw=yaw, pitch=pitch), (W, H))
            self.assertIsNotNone(pose)
            self.assertAlmostEqual(pose.yaw, yaw, delta=0.5)
            self.assertAlmostEqual(pose.pitch, pitch, delta=0.5)
            self.assertLess(pose.reprojection_error, 0.5)

    def test_sign_convention_matches_direction_labels(self):
        lm = make_landmarks(yaw=25)
        eye_mid_x = (lm[33, 0] + lm[263, 0]) / 2
        self.assertLess(lm[1, 0], eye_mid_x, "positive yaw moves the nose to the image left")
        c = DistractionConfig()
        self.assertEqual(describe_direction(40, 0, c), "image-left")
        self.assertEqual(describe_direction(-40, 0, c), "image-right")
        lm_down = make_landmarks(pitch=20)
        self.assertGreater(lm_down[1, 1] - lm_down[33, 1], make_landmarks()[1, 1] - make_landmarks()[33, 1])
        self.assertEqual(describe_direction(0, 25, c), "down")

    def test_invalid_landmarks(self):
        self.assertIsNone(estimate_head_pose(np.zeros((5, 2)), (W, H)))
        lm = make_landmarks()
        lm[1] = (np.nan, 0)
        self.assertIsNone(estimate_head_pose(lm, (W, H)))


def pose(yaw=0.0, pitch=0.0, err=1.0):
    return HeadPose(yaw, pitch, 0.0, err)


def run(det, t0, t1, p, fps=30):
    t, s = t0, det.state
    while t < t1 - 1e-9:
        s = det.update(t, p)
        t += 1 / fps
    return s, t


class TestLookingAway(unittest.TestCase):
    def setUp(self):
        self.cfg = DistractionConfig(smoothing_alpha=1.0, looking_away_s=2.0, recovery_s=0.7)
        self.d = LookingAwayDetector(self.cfg)

    def test_forward_is_fine(self):
        s, _ = run(self.d, 0, 5, pose(5, 3))
        self.assertFalse(s.looking_away)

    def test_brief_glance_filtered(self):
        _, t = run(self.d, 0, 1, pose())
        s, t = run(self.d, t, t + 1.5, pose(45))
        self.assertFalse(s.looking_away)
        self.assertTrue(s.deviating)
        s, t = run(self.d, t, t + 0.5, pose())
        s, t = run(self.d, t, t + 1.5, pose(45))          # timer restarted after the glance
        self.assertFalse(s.looking_away)

    def test_sustained_turn_and_recovery(self):
        _, t = run(self.d, 0, 1, pose())
        s, t = run(self.d, t, t + 2.1, pose(45))
        self.assertTrue(s.looking_away)
        self.assertEqual(s.direction, "image-left")
        s, t = run(self.d, t, t + 0.5, pose())
        self.assertTrue(s.looking_away, "needs recovery_s of forward pose")
        s, t = run(self.d, t, t + 0.3, pose())
        self.assertFalse(s.looking_away)

    def test_pitch_triggers(self):
        s, _ = run(self.d, 0, 2.5, pose(0, -30))
        self.assertTrue(s.looking_away)
        self.assertEqual(s.direction, "up")

    def test_baseline_offsets(self):
        self.d.set_baseline(35, 0)                        # camera mounted to the side
        s, _ = run(self.d, 0, 3, pose(35, 0))
        self.assertFalse(s.looking_away)
        self.assertEqual(s.yaw, 0.0)

    def test_unreliable_pose_holds_state(self):
        _, t = run(self.d, 0, 2.5, pose(45))
        self.assertTrue(self.d.state.looking_away)
        s, t = run(self.d, t, t + 3, None)
        self.assertTrue(s.looking_away)
        self.assertFalse(s.pose_reliable)
        s, t = run(self.d, t, t + 3, pose(0, 0, err=999))  # bad fit is ignored too
        self.assertTrue(s.looking_away)

    def test_hysteresis_band(self):
        _, t = run(self.d, 0, 2.5, pose(45))
        s, _ = run(self.d, t, t + 3, pose(27))            # inside threshold but outside 80 %
        self.assertTrue(s.looking_away)

    def test_smoothing_filters_single_spike(self):
        d = LookingAwayDetector(DistractionConfig(smoothing_alpha=0.3))
        run(d, 0, 1, pose())
        s = d.update(1.0, pose(80))
        self.assertLess(abs(s.yaw), 30)


class TestPhoneConfirmation(unittest.TestCase):
    def setUp(self):
        self.cfg = PhoneConfig(window=8, min_hits=4, clear_s=2.0)
        self.c = PhoneConfirmation(self.cfg)
        self.hit = PhoneDetection(0.7, (0, 0, 10, 10))

    def test_needs_m_of_n(self):
        t = 0.0
        for i in range(3):
            active, _, _ = self.c.update(t, True, self.hit); t += 0.1
        self.assertFalse(active)
        active, score, hits = self.c.update(t, True, self.hit)
        self.assertTrue(active)
        self.assertEqual(hits, 4)
        self.assertAlmostEqual(score, 0.7)

    def test_sporadic_false_positives_ignored(self):
        t = 0.0
        for i in range(40):
            active, _, _ = self.c.update(t, True, self.hit if i % 4 == 0 else None)
            self.assertFalse(active)
            t += 0.1

    def test_skipped_frames_do_not_count(self):
        t = 0.0
        for _ in range(20):
            active, _, _ = self.c.update(t, False, None); t += 0.03
        self.assertFalse(active)

    def test_clears_after_clear_s(self):
        t = 0.0
        for _ in range(5):
            self.c.update(t, True, self.hit); t += 0.1
        active, _, _ = self.c.update(t + 1.0, True, None)
        self.assertTrue(active)
        active, _, _ = self.c.update(t + 2.5, True, None)
        self.assertFalse(active)
        self.assertGreaterEqual(self.c.peak_score, 0.7)

    def test_detector_optional_when_model_missing(self):
        det = PhoneDetector(PhoneConfig(model_path="/nonexistent/model.tflite"))
        self.assertFalse(det.available)
        self.assertIn("not found", det.unavailable_reason)
        self.assertIsNone(det.detect(np.zeros((10, 10, 3), np.uint8)))

    def test_detector_disabled(self):
        det = PhoneDetector(PhoneConfig(enabled=False))
        self.assertFalse(det.available)
        self.assertEqual(det.unavailable_reason, "disabled in settings")


if __name__ == "__main__":
    unittest.main()
