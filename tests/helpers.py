"""Shared test helpers: synthetic landmarks and test doubles.

The synthetic face now lives in sim.py (the Testing & Simulation Lab uses it
too); these names are kept for the existing tests. The real application
always uses the MediaPipe models outside the Lab.
"""
from __future__ import annotations

import numpy as np

from sim import H, W, NoPhone, ScriptedFace, make_landmarks, make_measurement  # noqa: F401

ScriptedFaceDetector = ScriptedFace


def blank_frame():
    return np.zeros((H, W, 3), np.uint8)
