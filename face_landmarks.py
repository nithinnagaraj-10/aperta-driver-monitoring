"""
face_landmarks.py - Face landmark extraction and eye / mouth measurements.

Uses the MediaPipe *Tasks* API (``mediapipe.tasks.python.vision.FaceLandmarker``).
Note: recent MediaPipe releases (e.g. 0.10.32) no longer ship the legacy
``mp.solutions.face_mesh`` API that most online tutorials use, so this module
deliberately uses the Tasks API, which needs the ``face_landmarker.task``
model bundle (see scripts/download_models.py).

The landmark model returns 478 points (468 face mesh + 10 iris points) in
normalised [0, 1] image coordinates. We convert them to pixels and compute:

* Eye Aspect Ratio (EAR) - Soukupova & Cech, 2016:
      EAR = (|p2 - p6| + |p3 - p5|) / (2 * |p1 - p4|)
  roughly 0.25-0.35 for an open eye and close to 0 for a closed eye.
* Mouth Aspect Ratio (MAR) - inner-lip opening divided by mouth width,
  used for yawning.
* MediaPipe face blendshapes ``eyeBlinkLeft`` / ``eyeBlinkRight`` (0 = open,
  1 = closed). They come from a learned model and are less sensitive to eye
  shape than EAR, so adaptive.py fuses them with the geometric EAR.

"Left" and "right" refer to the *driver's* left/right eye, as in MediaPipe.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

import cv2
import numpy as np

log = logging.getLogger(__name__)

# 6-point eye landmark sets, ordered p1..p6 for the EAR formula.
# p1/p4 = horizontal corners, (p2,p6) and (p3,p5) = vertical pairs.
RIGHT_EYE_EAR = (33, 160, 158, 133, 153, 144)
LEFT_EYE_EAR = (362, 385, 387, 263, 373, 380)

# Mouth: corners and three inner-lip vertical pairs.
MOUTH_CORNERS = (61, 291)
MOUTH_VERTICAL_PAIRS = ((82, 87), (13, 14), (312, 317))

# Closed contours, used only for drawing.
RIGHT_EYE_CONTOUR = (33, 7, 163, 144, 145, 153, 154, 155, 133, 173, 157, 158, 159, 160, 161, 246)
LEFT_EYE_CONTOUR = (362, 382, 381, 380, 374, 373, 390, 249, 263, 466, 388, 387, 386, 385, 384, 398)
INNER_LIPS_CONTOUR = (78, 95, 88, 178, 87, 14, 317, 402, 318, 324, 308, 415, 310, 311, 312, 13, 82, 81, 80, 191)

MIN_LANDMARKS = 468
MIN_EYE_WIDTH_PX = 4.0


class ModelLoadError(RuntimeError):
    """A required model file is missing or could not be loaded."""


def _dist(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.linalg.norm(a - b))


def eye_aspect_ratio(pts: Sequence[Sequence[float]]) -> float:
    """EAR from six (x, y) points ordered p1..p6. Returns 0.0 for a degenerate eye."""
    p = np.asarray(pts, dtype=np.float64)
    if p.shape != (6, 2) or not np.all(np.isfinite(p)):
        raise ValueError("eye_aspect_ratio expects six finite (x, y) points")
    horizontal = _dist(p[0], p[3])
    if horizontal < 1e-6:
        return 0.0
    return (_dist(p[1], p[5]) + _dist(p[2], p[4])) / (2.0 * horizontal)


def mouth_aspect_ratio(corners: Sequence[Sequence[float]],
                       vertical_pairs: Sequence[Sequence[Sequence[float]]]) -> float:
    """Mean inner-lip opening / mouth width."""
    c = np.asarray(corners, dtype=np.float64)
    width = _dist(c[0], c[1])
    if width < 1e-6:
        return 0.0
    openings = [_dist(np.asarray(a, float), np.asarray(b, float)) for a, b in vertical_pairs]
    return float(np.mean(openings) / width)


@dataclass
class FaceMeasurement:
    landmarks_px: np.ndarray        # (N, 2) pixel coordinates
    left_ear: float
    right_ear: float
    mar: float
    image_size: tuple               # (width, height)
    left_eye_width: float = 0.0     # eye corner distance in pixels (measurement quality)
    right_eye_width: float = 0.0
    blink_left: Optional[float] = None    # MediaPipe eyeBlink blendshape, None if unavailable
    blink_right: Optional[float] = None
    jaw_open: Optional[float] = None

    @property
    def ear(self) -> float:
        """Average of both eyes; robust enough for a frontal camera."""
        return (self.left_ear + self.right_ear) / 2.0

    @property
    def face_width(self) -> float:
        """Outer-eye-corner distance in pixels: a proxy for face size / distance."""
        lm = self.landmarks_px
        return _dist(lm[RIGHT_EYE_EAR[0]], lm[LEFT_EYE_EAR[3]]) if len(lm) >= MIN_LANDMARKS else 0.0


def measure_face(landmarks_px: np.ndarray, image_size: tuple) -> Optional[FaceMeasurement]:
    """Compute EAR/MAR from pixel landmarks. Returns None if landmarks are unusable."""
    lm = np.asarray(landmarks_px, dtype=np.float64)
    if lm.ndim != 2 or lm.shape[0] < MIN_LANDMARKS or lm.shape[1] < 2:
        return None
    lm = lm[:, :2]
    if not np.all(np.isfinite(lm)):
        return None
    for eye in (RIGHT_EYE_EAR, LEFT_EYE_EAR):
        if _dist(lm[eye[0]], lm[eye[3]]) < MIN_EYE_WIDTH_PX:
            return None  # face too small / degenerate to measure eyes reliably
    right = eye_aspect_ratio(lm[list(RIGHT_EYE_EAR)])
    left = eye_aspect_ratio(lm[list(LEFT_EYE_EAR)])
    mar = mouth_aspect_ratio(lm[list(MOUTH_CORNERS)],
                             [(lm[a], lm[b]) for a, b in MOUTH_VERTICAL_PAIRS])
    return FaceMeasurement(landmarks_px=lm, left_ear=left, right_ear=right, mar=mar,
                           image_size=image_size,
                           left_eye_width=_dist(lm[LEFT_EYE_EAR[0]], lm[LEFT_EYE_EAR[3]]),
                           right_eye_width=_dist(lm[RIGHT_EYE_EAR[0]], lm[RIGHT_EYE_EAR[3]]))


def frame_luma(frame_bgr: np.ndarray) -> tuple:
    """(mean, std) brightness on a down-sampled grey image - cheap enough for every frame."""
    small = cv2.resize(frame_bgr, (80, 60), interpolation=cv2.INTER_AREA)
    grey = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    return float(grey.mean()), float(grey.std())


_CLAHE = None


def enhance_low_light(frame_bgr: np.ndarray, mean_luma: float) -> np.ndarray:
    """Contrast-limited adaptive histogram equalisation on the L channel, plus a
    gamma lift for very dark frames. Helps the landmark model at night/backlit."""
    global _CLAHE
    if _CLAHE is None:
        _CLAHE = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
    lab = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2LAB)
    lab[:, :, 0] = _CLAHE.apply(lab[:, :, 0])
    out = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)
    if mean_luma < 50:
        gamma = 0.6 if mean_luma < 30 else 0.75
        table = (np.linspace(0, 1, 256) ** gamma * 255).astype(np.uint8)
        out = cv2.LUT(out, table)
    return out


class FaceLandmarkDetector:
    """Thin wrapper around MediaPipe FaceLandmarker in VIDEO mode."""

    def __init__(self, model_path: str, min_detection_confidence: float = 0.5,
                 min_presence_confidence: float = 0.5, min_tracking_confidence: float = 0.5):
        path = Path(model_path)
        if not path.is_file():
            raise ModelLoadError(
                f"Face landmark model not found at {path}. Run: python scripts/download_models.py")
        try:
            import mediapipe as mp
            from mediapipe.tasks.python import vision
            from mediapipe.tasks.python.core.base_options import BaseOptions
        except ImportError as exc:  # pragma: no cover - depends on install
            raise ModelLoadError(f"MediaPipe is not installed: {exc}") from exc
        self._mp = mp
        try:
            options = vision.FaceLandmarkerOptions(
                base_options=BaseOptions(model_asset_path=str(path)),
                running_mode=vision.RunningMode.VIDEO,
                num_faces=1,
                output_face_blendshapes=True,
                min_face_detection_confidence=min_detection_confidence,
                min_face_presence_confidence=min_presence_confidence,
                min_tracking_confidence=min_tracking_confidence,
            )
            self._landmarker = vision.FaceLandmarker.create_from_options(options)
        except Exception as exc:  # MediaPipe raises RuntimeError/ValueError on bad files
            raise ModelLoadError(f"Could not load face landmark model {path}: {exc}") from exc
        self._last_ts = -1
        log.info("Face landmarker loaded from %s", path)

    def detect(self, frame_bgr: np.ndarray, timestamp_ms: int) -> Optional[FaceMeasurement]:
        """Return measurements for the most prominent face, or None if no usable face."""
        # VIDEO mode requires strictly increasing timestamps.
        ts = max(int(timestamp_ms), self._last_ts + 1)
        self._last_ts = ts
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        try:
            result = self._landmarker.detect_for_video(image, ts)
        except Exception as exc:
            log.warning("Face landmark inference failed: %s", exc)
            return None
        if not result.face_landmarks:
            return None
        h, w = frame_bgr.shape[:2]
        pts = np.array([(p.x * w, p.y * h) for p in result.face_landmarks[0]], dtype=np.float64)
        m = measure_face(pts, (w, h))
        if m is not None and getattr(result, "face_blendshapes", None):
            scores = {c.category_name: float(c.score) for c in result.face_blendshapes[0]}
            m.blink_left = scores.get("eyeBlinkLeft")
            m.blink_right = scores.get("eyeBlinkRight")
            m.jaw_open = scores.get("jawOpen")
        return m

    def close(self) -> None:
        try:
            self._landmarker.close()
        except Exception:  # pragma: no cover
            pass


# ----------------------------------------------------------------- drawing
def draw_face(frame: np.ndarray, m: FaceMeasurement, eyes_closed: bool = False) -> None:
    """Draw a light landmark cloud plus highlighted eye and mouth contours."""
    lm = m.landmarks_px.astype(np.int32)
    for x, y in lm[:468:3]:
        cv2.circle(frame, (int(x), int(y)), 1, (200, 200, 120), -1, cv2.LINE_AA)
    eye_color = (60, 60, 255) if eyes_closed else (120, 255, 120)
    for contour in (RIGHT_EYE_CONTOUR, LEFT_EYE_CONTOUR):
        cv2.polylines(frame, [lm[list(contour)].reshape(-1, 1, 2)], True, eye_color, 1, cv2.LINE_AA)
    cv2.polylines(frame, [lm[list(INNER_LIPS_CONTOUR)].reshape(-1, 1, 2)], True,
                  (255, 200, 80), 1, cv2.LINE_AA)
