"""
distraction.py - Head-pose "looking away" detection and mobile-phone detection.

Two independent detectors live here:

1. Head pose (no extra model needed). Six facial landmarks are matched to a
   generic 3-D face model with OpenCV's solvePnP, which gives the head's
   rotation relative to the camera. We report yaw (left/right turn) and pitch
   (up/down nod) in degrees and compare them to a *neutral baseline* captured
   during calibration, because the camera is rarely mounted exactly in front
   of the driver.

   Looking away from the camera is not always looking away from the road
   (e.g. checking a mirror), which is why the event needs a sustained
   deviation and the thresholds are configurable.

2. Phone detection with the MediaPipe Object Detector (EfficientDet-Lite0,
   COCO "cell phone" class). A phone visible in frame does NOT prove the driver
   is using it (a passenger may hold it), so PHONE_DETECTED is reported as its
   own event type and is never merged with the head-pose result.
"""
from __future__ import annotations

import logging
import math
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Deque, Optional, Tuple

import cv2
import numpy as np

from config import DistractionConfig, PhoneConfig

log = logging.getLogger(__name__)

# --------------------------------------------------------------- head pose
# Landmark ids used for pose: nose tip, chin, outer eye corners, mouth corners.
POSE_LANDMARKS = (1, 152, 33, 263, 61, 291)

# Generic 3-D face model in OpenCV camera axes (x right, y down, z away from
# the camera), arbitrary units. With this convention a face looking straight
# at the camera gives a rotation close to identity, i.e. yaw = pitch = 0.
MODEL_POINTS = np.array([
    (0.0, 0.0, 0.0),          # 1   nose tip
    (0.0, 330.0, 65.0),       # 152 chin
    (-225.0, -170.0, 135.0),  # 33  eye outer corner (image left)
    (225.0, -170.0, 135.0),   # 263 eye outer corner (image right)
    (-150.0, 150.0, 125.0),   # 61  mouth corner (image left)
    (150.0, 150.0, 125.0),    # 291 mouth corner (image right)
], dtype=np.float64)


@dataclass
class HeadPose:
    yaw: float
    pitch: float
    roll: float
    reprojection_error: float


def camera_matrix(width: int, height: int) -> np.ndarray:
    """Approximate pinhole intrinsics (focal length ~ image width). Good enough for angles."""
    f = float(width)
    return np.array([[f, 0, width / 2.0], [0, f, height / 2.0], [0, 0, 1]], dtype=np.float64)


def rotation_to_euler(R: np.ndarray) -> Tuple[float, float, float]:
    """Decompose R = Rz(roll) @ Ry(yaw) @ Rx(pitch); returns (yaw, pitch, roll) in degrees."""
    sy = math.hypot(R[0, 0], R[1, 0])
    if sy > 1e-6:
        pitch = math.atan2(R[2, 1], R[2, 2])
        yaw = math.atan2(-R[2, 0], sy)
        roll = math.atan2(R[1, 0], R[0, 0])
    else:  # gimbal lock - irrelevant for realistic head poses
        pitch = math.atan2(-R[1, 2], R[1, 1])
        yaw = math.atan2(-R[2, 0], sy)
        roll = 0.0
    return math.degrees(yaw), math.degrees(pitch), math.degrees(roll)


def euler_to_rotation(yaw: float, pitch: float, roll: float) -> np.ndarray:
    """Inverse of rotation_to_euler (degrees in). Used by tests and calibration tools."""
    y, p, r = map(math.radians, (yaw, pitch, roll))
    Rx = np.array([[1, 0, 0], [0, math.cos(p), -math.sin(p)], [0, math.sin(p), math.cos(p)]])
    Ry = np.array([[math.cos(y), 0, math.sin(y)], [0, 1, 0], [-math.sin(y), 0, math.cos(y)]])
    Rz = np.array([[math.cos(r), -math.sin(r), 0], [math.sin(r), math.cos(r), 0], [0, 0, 1]])
    return Rz @ Ry @ Rx


def estimate_head_pose(landmarks_px: np.ndarray, image_size: Tuple[int, int]) -> Optional[HeadPose]:
    """Estimate head orientation from pixel landmarks. Returns None if unreliable."""
    try:
        image_points = np.asarray(landmarks_px, dtype=np.float64)[list(POSE_LANDMARKS), :2]
    except (IndexError, TypeError):
        return None
    if not np.all(np.isfinite(image_points)):
        return None
    w, h = image_size
    K = camera_matrix(w, h)
    dist = np.zeros((4, 1))
    ok, rvec, tvec = cv2.solvePnP(MODEL_POINTS, image_points, K, dist, flags=cv2.SOLVEPNP_ITERATIVE)
    if not ok or tvec[2, 0] <= 0:      # the face must be in front of the camera
        return None
    projected, _ = cv2.projectPoints(MODEL_POINTS, rvec, tvec, K, dist)
    err = float(np.mean(np.linalg.norm(projected.reshape(-1, 2) - image_points, axis=1)))
    R, _ = cv2.Rodrigues(rvec)
    yaw, pitch, roll = rotation_to_euler(R)
    return HeadPose(yaw=yaw, pitch=pitch, roll=roll, reprojection_error=err)


@dataclass
class DistractionState:
    pose_reliable: bool = False
    yaw: float = 0.0              # smoothed, degrees, relative to baseline
    pitch: float = 0.0
    raw_yaw: float = 0.0          # smoothed absolute angles
    raw_pitch: float = 0.0
    deviating: bool = False
    deviation_duration: float = 0.0
    looking_away: bool = False
    direction: str = "forward"

    def to_dict(self) -> dict:
        return asdict(self)


class LookingAwayDetector:
    """Sustained head-turn detection with smoothing, debouncing and recovery."""

    def __init__(self, cfg: DistractionConfig):
        self.cfg = cfg
        self.baseline: Tuple[float, float] = (0.0, 0.0)
        self.reset()

    def reset(self) -> None:
        self._yaw: Optional[float] = None
        self._pitch: Optional[float] = None
        self._deviation_start: Optional[float] = None
        self._recover_start: Optional[float] = None
        self._active = False
        self.state = DistractionState()

    def set_baseline(self, yaw: float, pitch: float) -> None:
        self.baseline = (float(yaw), float(pitch))

    def update(self, t: float, pose: Optional[HeadPose]) -> DistractionState:
        c = self.cfg
        if pose is None or pose.reprojection_error > c.max_reprojection_error_px:
            # Unreliable or missing pose: hold the current decision, do not
            # start or clear anything on bad data.
            self.state = DistractionState(
                pose_reliable=False, yaw=self.state.yaw, pitch=self.state.pitch,
                raw_yaw=self.state.raw_yaw, raw_pitch=self.state.raw_pitch,
                deviating=self.state.deviating, looking_away=self._active,
                deviation_duration=self.state.deviation_duration, direction=self.state.direction)
            return self.state

        a = min(max(c.smoothing_alpha, 0.01), 1.0)
        self._yaw = pose.yaw if self._yaw is None else (1 - a) * self._yaw + a * pose.yaw
        self._pitch = pose.pitch if self._pitch is None else (1 - a) * self._pitch + a * pose.pitch
        dyaw = self._yaw - self.baseline[0]
        dpitch = self._pitch - self.baseline[1]

        outside = abs(dyaw) > c.yaw_threshold_deg or abs(dpitch) > c.pitch_threshold_deg
        inside = (abs(dyaw) < c.yaw_threshold_deg * c.recovery_ratio
                  and abs(dpitch) < c.pitch_threshold_deg * c.recovery_ratio)

        if outside:
            self._recover_start = None
            if self._deviation_start is None:
                self._deviation_start = t
            if t - self._deviation_start >= c.looking_away_s:
                self._active = True
        elif inside:
            if self._active:
                if self._recover_start is None:
                    self._recover_start = t
                if t - self._recover_start >= c.recovery_s:
                    self._active = False
                    self._recover_start = None
                    self._deviation_start = None
            else:
                self._deviation_start = None   # brief glance - filtered out
        # In the hysteresis band between `inside` and `outside` nothing changes.

        dev_dur = (t - self._deviation_start) if self._deviation_start is not None else 0.0
        self.state = DistractionState(
            pose_reliable=True,
            yaw=round(dyaw, 1), pitch=round(dpitch, 1),
            raw_yaw=round(self._yaw, 1), raw_pitch=round(self._pitch, 1),
            deviating=self._deviation_start is not None,
            deviation_duration=round(dev_dur, 2),
            looking_away=self._active,
            direction=describe_direction(dyaw, dpitch, c),
        )
        return self.state


def describe_direction(dyaw: float, dpitch: float, c: DistractionConfig) -> str:
    """Human-readable direction in *image* terms (the side of the picture the face turns to).

    With MODEL_POINTS' axes, positive yaw turns the nose toward the image's
    left side and positive pitch tilts the nose downward (verified in tests).
    """
    parts = []
    if abs(dpitch) > c.pitch_threshold_deg:
        parts.append("down" if dpitch > 0 else "up")
    if abs(dyaw) > c.yaw_threshold_deg:
        parts.append("image-left" if dyaw > 0 else "image-right")
    return "-".join(parts) if parts else "forward"


# ------------------------------------------------------------ phone detection
@dataclass
class PhoneDetection:
    score: float
    bbox: Tuple[int, int, int, int]       # x, y, w, h in pixels


class PhoneDetector:
    """MediaPipe ObjectDetector restricted to the COCO 'cell phone' class.

    Optional: if the model cannot be loaded, `available` is False and
    `unavailable_reason` explains why; the rest of the system keeps working.
    """

    LABEL = "cell phone"

    def __init__(self, cfg: PhoneConfig):
        self.cfg = cfg
        self.available = False
        self.unavailable_reason = ""
        self._detector = None
        if not cfg.enabled:
            self.unavailable_reason = "disabled in settings"
            return
        path = Path(cfg.model_path)
        if not path.is_file():
            self.unavailable_reason = f"model not found at {path} (run scripts/download_models.py)"
            log.warning("Phone detection unavailable: %s", self.unavailable_reason)
            return
        try:
            import mediapipe as mp
            from mediapipe.tasks.python import vision
            from mediapipe.tasks.python.core.base_options import BaseOptions
            self._mp = mp
            options = vision.ObjectDetectorOptions(
                base_options=BaseOptions(model_asset_path=str(path)),
                running_mode=vision.RunningMode.IMAGE,
                max_results=3,
                score_threshold=min(cfg.score_threshold, 0.99),
                category_allowlist=[self.LABEL],
            )
            self._detector = vision.ObjectDetector.create_from_options(options)
            self.available = True
            log.info("Phone detector loaded from %s", path)
        except Exception as exc:
            self.unavailable_reason = f"could not load model: {exc}"
            log.warning("Phone detection unavailable: %s", self.unavailable_reason)

    def detect(self, frame_bgr: np.ndarray) -> Optional[PhoneDetection]:
        if not self.available:
            return None
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        try:
            result = self._detector.detect(image)
        except Exception as exc:
            log.warning("Phone detection failed on a frame: %s", exc)
            return None
        best: Optional[PhoneDetection] = None
        for det in result.detections:
            for cat in det.categories:
                if cat.category_name == self.LABEL and cat.score >= self.cfg.score_threshold:
                    if best is None or cat.score > best.score:
                        b = det.bounding_box
                        best = PhoneDetection(float(cat.score),
                                              (int(b.origin_x), int(b.origin_y), int(b.width), int(b.height)))
        return best

    def close(self) -> None:
        if self._detector is not None:
            try:
                self._detector.close()
            except Exception:  # pragma: no cover
                pass


@dataclass
class PhoneState:
    available: bool = False
    unavailable_reason: str = ""
    last_score: float = 0.0
    hits_in_window: int = 0
    window_size: int = 0
    phone_detected: bool = False
    peak_score: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


class PhoneConfirmation:
    """Temporal confirmation: M positive results out of the last N detector runs."""

    def __init__(self, cfg: PhoneConfig):
        self.cfg = cfg
        self.reset()

    def reset(self) -> None:
        self._hits: Deque[bool] = deque(maxlen=max(1, self.cfg.window))
        self._active = False
        self._last_hit_t: Optional[float] = None
        self._last_score = 0.0
        self._peak = 0.0

    def update(self, t: float, ran: bool, detection: Optional[PhoneDetection]) -> Tuple[bool, float, int]:
        """Feed one frame. `ran` is False on frames where the detector was skipped."""
        if self._hits.maxlen != max(1, self.cfg.window):
            self._hits = deque(self._hits, maxlen=max(1, self.cfg.window))
        if ran:
            hit = detection is not None
            self._hits.append(hit)
            self._last_score = detection.score if hit else 0.0
            if hit:
                self._last_hit_t = t
        hits = sum(self._hits)
        if not self._active and hits >= self.cfg.min_hits:
            self._active = True
            self._peak = 0.0
        if self._active:
            self._peak = max(self._peak, self._last_score)
            if self._last_hit_t is None or t - self._last_hit_t >= self.cfg.clear_s:
                self._active = False
                self._hits.clear()
        return self._active, self._last_score, hits

    @property
    def peak_score(self) -> float:
        return self._peak


def draw_phone(frame: np.ndarray, det: PhoneDetection, confirmed: bool) -> None:
    x, y, w, h = det.bbox
    color = (0, 0, 255) if confirmed else (0, 200, 255)
    cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)
    cv2.putText(frame, f"phone {det.score:.2f}", (x, max(15, y - 6)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
