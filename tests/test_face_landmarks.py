"""EAR / MAR maths and landmark validation, using synthetic coordinates."""
import math
import unittest

import numpy as np

from face_landmarks import (LEFT_EYE_EAR, RIGHT_EYE_EAR, eye_aspect_ratio, measure_face,
                            mouth_aspect_ratio)
from tests.helpers import make_landmarks, W, H


class TestEyeAspectRatio(unittest.TestCase):
    def test_known_open_eye(self):
        # width 6, both vertical distances 2 -> (2 + 2) / (2 * 6) = 1/3
        pts = [(0, 0), (2, -1), (4, -1), (6, 0), (4, 1), (2, 1)]
        self.assertAlmostEqual(eye_aspect_ratio(pts), 1 / 3, places=6)

    def test_closed_eye_is_zero(self):
        pts = [(0, 0), (2, 0), (4, 0), (6, 0), (4, 0), (2, 0)]
        self.assertEqual(eye_aspect_ratio(pts), 0.0)

    def test_scale_invariant(self):
        pts = np.array([(0, 0), (2, -1), (4, -1), (6, 0), (4, 1), (2, 1)], float)
        self.assertAlmostEqual(eye_aspect_ratio(pts * 37.5), eye_aspect_ratio(pts), places=9)

    def test_rotation_invariant(self):
        pts = np.array([(0, 0), (2, -1), (4, -1), (6, 0), (4, 1), (2, 1)], float)
        a = math.radians(25)
        R = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
        self.assertAlmostEqual(eye_aspect_ratio(pts @ R.T), 1 / 3, places=9)

    def test_degenerate_width_returns_zero(self):
        self.assertEqual(eye_aspect_ratio([(1, 1)] * 6), 0.0)

    def test_invalid_input_rejected(self):
        with self.assertRaises(ValueError):
            eye_aspect_ratio([(0, 0)] * 5)
        with self.assertRaises(ValueError):
            eye_aspect_ratio([(0, 0), (1, float("nan")), (2, 0), (3, 0), (2, 0), (1, 0)])


class TestMouthAspectRatio(unittest.TestCase):
    def test_known_value(self):
        corners = [(0, 0), (10, 0)]
        pairs = [((3, -2), (3, 2)), ((5, -3), (5, 3)), ((7, -2), (7, 2))]  # 4, 6, 4 -> mean 4.667
        self.assertAlmostEqual(mouth_aspect_ratio(corners, pairs), (14 / 3) / 10, places=6)

    def test_degenerate(self):
        self.assertEqual(mouth_aspect_ratio([(1, 1), (1, 1)], [((0, 0), (0, 1))]), 0.0)


class TestMeasureFace(unittest.TestCase):
    def test_synthetic_face_values(self):
        m = measure_face(make_landmarks(ear=0.28, mar=0.4), (W, H))
        self.assertIsNotNone(m)
        self.assertAlmostEqual(m.left_ear, 0.28, places=6)
        self.assertAlmostEqual(m.right_ear, 0.28, places=6)
        self.assertAlmostEqual(m.ear, 0.28, places=6)
        self.assertAlmostEqual(m.mar, 0.4, places=6)

    def test_too_few_landmarks(self):
        self.assertIsNone(measure_face(np.zeros((100, 2)), (W, H)))

    def test_nan_landmarks(self):
        lm = make_landmarks()
        lm[200] = (np.nan, 1)
        self.assertIsNone(measure_face(lm, (W, H)))

    def test_tiny_face_rejected(self):
        lm = make_landmarks()
        lm[list(RIGHT_EYE_EAR)] = lm[33]          # collapse the eye to a point
        self.assertIsNone(measure_face(lm, (W, H)))

    def test_eye_index_sets_are_distinct(self):
        self.assertEqual(len(set(RIGHT_EYE_EAR) | set(LEFT_EYE_EAR)), 12)


if __name__ == "__main__":
    unittest.main()
