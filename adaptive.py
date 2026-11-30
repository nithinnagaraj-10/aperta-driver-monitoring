"""
adaptive.py - Per-driver, per-eye adaptive eye-state model.

Why: a single fixed EAR threshold (e.g. "closed below 0.20") fails for many
people. Narrow or hooded eyes can sit at EAR 0.18 while wide open; wide eyes
can read 0.38; glasses, make-up, asymmetric eyes, head pitch and poor light
all shift the numbers. The original baseline only had a one-off 4-second
calibration of the *average* EAR.

What this model does instead:

1. Learns each eye separately. For every eye it keeps a rolling history
   (``history_s``, sampled at ``sample_hz``) of geometric EAR and, when the
   landmark model provides it, the learned ``eyeBlink`` blendshape.
2. Uses robust percentiles: eyes are open most of the time, so a high
   percentile of the history is that driver's *open level*; blinks give the
   *closed level*. Thresholds are then placed inside the driver's own
   open-closed range (``closed_fraction`` / ``open_fraction``), not at an
   absolute number.
3. Only learns from trustworthy frames - roughly forward head pose and a
   large enough eye in pixels - so looking at a mirror does not corrupt it.
4. Compensates head pitch: looking down lowers the upper eyelid and the
   camera sees a flatter eye; the openness is corrected for that.
5. Weights the eyes by how well the camera sees them (eye width in pixels):
   when the head is turned, the foreshortened far eye counts less.
6. Fuses geometry with the blendshape score, each normalised to the
   driver's own range, which makes it robust to eye shape *and* lighting.
7. Is bounded by an explicit calibration if one exists (``max_drift``), so
   slow drowsy drift cannot "teach" the model that half-closed is normal.
   Before enough data exists, it falls back to the classic absolute EAR
   thresholds from config, so detection works from the first frame.

The output is a normalised *openness* (1.0 = this driver's normal open eye,
0.0 = fully closed) plus the matching thresholds, which the drowsiness state
machine consumes unchanged.
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
from typing import Deque, Optional, Tuple

import numpy as np

from config import AdaptiveEyeConfig, DrowsinessConfig

# Fallback levels before the model has learned anything (EAR units).
DEFAULT_CLOSED_EAR = 0.05
DEFAULT_BLINK_OPEN = 0.05     # blendshape eyeBlink ~0 when open ...
DEFAULT_BLINK_CLOSED = 0.85   # ... and close to 1 when shut
MIN_RANGE = 0.04              # open-closed range below this is not trusted
MIN_EYE_WIDTH_FOR_LEARNING = 10.0
PROVISIONAL_SAMPLES = 5       # ~0.5 s: enough for a provisional open level ...
PLAUSIBLE_OPEN_EAR = (0.12, 0.45)   # ... clamped to the range real open eyes span


@dataclass
class EyeSignal:
    openness: float                 # fused, 0 = closed .. 1 = normal open (can exceed 1)
    left_openness: float
    right_openness: float
    closed_threshold: float         # in openness units
    open_threshold: float
    mode: str                       # "default" | "learning" | "adaptive" | "calibrated"
    confidence: float               # 0..1 how much the measurement can be trusted
    open_ear_left: float            # learned levels (EAR units) - shown in the UI / stored
    open_ear_right: float
    closed_ear_left: float
    closed_ear_right: float
    ear_threshold: float            # equivalent average EAR threshold, for display / evidence
    samples: int
    pitch_factor: float

    def to_dict(self) -> dict:
        return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in asdict(self).items()}


class _Levels:
    """Rolling robust open/closed levels for one scalar signal (higher = more open)."""

    def __init__(self, maxlen: int):
        self.values: Deque[float] = deque(maxlen=maxlen)
        self._cache: Optional[Tuple[float, float]] = None
        self._dirty = 0

    def add(self, v: float) -> None:
        self.values.append(v)
        self._dirty += 1

    def levels(self, open_pct: float, closed_pct: float) -> Tuple[float, float]:
        # Percentiles are recomputed every few samples - keeps it O(1) amortised per frame.
        if self._cache is None or self._dirty >= 5:
            arr = np.fromiter(self.values, dtype=np.float64)
            self._cache = (float(np.percentile(arr, open_pct)), float(np.percentile(arr, closed_pct)))
            self._dirty = 0
        return self._cache

    def __len__(self) -> int:
        return len(self.values)


class AdaptiveEyeModel:
    def __init__(self, cfg: AdaptiveEyeConfig, drowsy_cfg: DrowsinessConfig):
        self.cfg = cfg
        self.dcfg = drowsy_cfg
        self.calibrated: Optional[dict] = None
        self.prior: Optional[dict] = None       # levels remembered from earlier sessions (profiles.py)
        self.reset()

    def reset(self) -> None:
        n = max(10, int(self.cfg.history_s * self.cfg.sample_hz))
        self._ear = {"left": _Levels(n), "right": _Levels(n)}
        self._bs = {"left": _Levels(n), "right": _Levels(n)}
        self._last_sample_t: Optional[float] = None
        self.last: Optional[EyeSignal] = None

    # ----------------------------------------------------------- calibration
    def seed(self, open_left: float, open_right: float) -> None:
        """Explicit calibration: anchors the open levels and bounds later drift."""
        self.calibrated = {"left": float(open_left), "right": float(open_right)}

    def clear_seed(self) -> None:
        self.calibrated = None

    def set_prior(self, levels: Optional[dict]) -> None:
        """Soft prior from the driver's profile: used until this session has enough
        samples of its own (unlike a calibration it does not bound later learning,
        because glasses, lighting or camera position may differ today)."""
        ok = levels and all(levels.get(k, 0) > 0.05 for k in ("open_left", "open_right"))
        self.prior = dict(levels) if ok else None

    def learned_levels(self) -> Optional[dict]:
        """This session's levels, for saving into the driver profile."""
        if min(len(self._ear["left"]), len(self._ear["right"])) < self.cfg.min_samples:
            return None
        out = {}
        for eye in ("left", "right"):
            o, c_, _ = self._ear_levels(eye)
            out[f"open_{eye}"], out[f"closed_{eye}"] = round(o, 4), round(c_, 4)
        return out

    # ----------------------------------------------------------------- core
    def _fallback_open(self) -> float:
        """Open level that reproduces the absolute config threshold before learning."""
        cf = max(0.05, self.cfg.closed_fraction)
        return DEFAULT_CLOSED_EAR + (self.dcfg.ear_closed - DEFAULT_CLOSED_EAR) / cf

    def _ear_levels(self, eye: str) -> Tuple[float, float, str]:
        c = self.cfg
        hist = self._ear[eye]
        seed = self.calibrated[eye] if self.calibrated else None
        if len(hist) >= c.min_samples:
            open_l, closed_l = hist.levels(c.open_percentile, c.closed_percentile)
            mode = "adaptive"
            if seed:
                open_l = float(np.clip(open_l, seed * (1 - c.max_drift), seed * (1 + c.max_drift)))
                mode = "calibrated"
        elif seed:
            open_l, closed_l, mode = seed, DEFAULT_CLOSED_EAR, "calibrated"
        elif self.prior:
            open_l, closed_l, mode = self.prior[f"open_{eye}"], self.prior.get(f"closed_{eye}", DEFAULT_CLOSED_EAR), "profile"
        elif len(hist) >= PROVISIONAL_SAMPLES:
            # Not enough history for robust percentiles yet, but a narrow-eyed driver
            # must not read as "closed" for the first seconds: use the provisional max.
            open_l = float(np.clip(np.percentile(np.fromiter(hist.values, float), 90), *PLAUSIBLE_OPEN_EAR))
            closed_l, mode = DEFAULT_CLOSED_EAR, "learning"
        else:
            open_l, closed_l = self._fallback_open(), DEFAULT_CLOSED_EAR
            mode = "learning" if len(hist) else "default"
        # Without real blinks in the history the low percentile is just "open";
        # cap the closed level so the range stays meaningful.
        closed_l = min(closed_l, open_l * 0.4)      # -> threshold ~70 % of open, as a fixed calibration
        if open_l - closed_l < MIN_RANGE:
            closed_l = max(0.0, open_l - MIN_RANGE)
        return open_l, closed_l, mode

    def _bs_levels(self, eye: str) -> Tuple[float, float]:
        hist = self._bs[eye]
        if len(hist) >= self.cfg.min_samples:
            open_l, closed_l = hist.levels(self.cfg.open_percentile, self.cfg.closed_percentile)
        else:
            open_l, closed_l = 1 - DEFAULT_BLINK_OPEN, 1 - DEFAULT_BLINK_CLOSED
        closed_l = min(closed_l, 1 - DEFAULT_BLINK_CLOSED)
        if open_l - closed_l < 0.2:          # blendshape barely moves for this face: trust geometry
            return open_l, -1.0
        return open_l, closed_l

    def update(self, t: float, m, rel_yaw: Optional[float] = None,
               rel_pitch: Optional[float] = None, luma: Optional[float] = None) -> EyeSignal:
        """Feed one face measurement (face_landmarks.FaceMeasurement)."""
        c = self.cfg
        yaw = abs(rel_yaw) if rel_yaw is not None else 0.0
        pitch = rel_pitch if rel_pitch is not None else 0.0
        widths = {"left": m.left_eye_width, "right": m.right_eye_width}
        ears = {"left": m.left_ear, "right": m.right_ear}
        blinks = {"left": m.blink_left, "right": m.blink_right}

        # ---- learn (sampled, only from trustworthy frames) ----------------
        stable = (yaw <= c.stable_yaw_deg and abs(pitch) <= c.stable_pitch_deg)
        if stable and (self._last_sample_t is None or t - self._last_sample_t >= 1.0 / max(1.0, c.sample_hz)):
            self._last_sample_t = t
            for eye in ("left", "right"):
                if widths[eye] >= MIN_EYE_WIDTH_FOR_LEARNING:
                    self._ear[eye].add(ears[eye])
                    if blinks[eye] is not None:
                        self._bs[eye].add(1.0 - blinks[eye])

        # ---- pitch compensation: looking down flattens the eye ------------
        down = max(0.0, pitch)
        pitch_factor = 1.0 - min(c.pitch_compensation, c.pitch_compensation * down / 30.0)

        # ---- per-eye normalised openness ----------------------------------
        open_eye, levels, modes = {}, {}, []
        for eye in ("left", "right"):
            o_l, c_l, mode = self._ear_levels(eye)
            modes.append(mode)
            levels[eye] = (o_l, c_l)
            geo = (ears[eye] - c_l) / max(MIN_RANGE, (o_l - c_l) * pitch_factor)
            val = geo
            if blinks[eye] is not None and c.blendshape_weight > 0:
                bo, bc = self._bs_levels(eye)
                if bc >= 0:
                    bs = ((1.0 - blinks[eye]) - bc) / max(0.2, bo - bc)
                    w = min(1.0, c.blendshape_weight)
                    val = (1 - w) * geo + w * bs
            open_eye[eye] = float(np.clip(val, 0.0, 1.5))

        # ---- weight eyes by visibility (foreshortening when head is turned)
        wl, wr = max(widths["left"], 1.0) ** 2, max(widths["right"], 1.0) ** 2
        fused = (open_eye["left"] * wl + open_eye["right"] * wr) / (wl + wr)

        # ---- confidence ---------------------------------------------------
        conf = 1.0
        min_w = min(widths.values())
        if min_w < 15:
            conf *= max(0.2, min_w / 15.0)
        if yaw > 35:
            conf *= 0.6
        if luma is not None and luma < 40:
            conf *= 0.7
        mode = next((m for m in ("calibrated", "adaptive", "profile") if m in modes), modes[0])

        closed_thr, open_thr = c.closed_fraction, max(c.open_fraction, c.closed_fraction)
        avg_open = (levels["left"][0] + levels["right"][0]) / 2
        avg_closed = (levels["left"][1] + levels["right"][1]) / 2
        self.last = EyeSignal(
            openness=fused, left_openness=open_eye["left"], right_openness=open_eye["right"],
            closed_threshold=closed_thr, open_threshold=open_thr, mode=mode, confidence=round(conf, 2),
            open_ear_left=levels["left"][0], open_ear_right=levels["right"][0],
            closed_ear_left=levels["left"][1], closed_ear_right=levels["right"][1],
            ear_threshold=avg_closed + closed_thr * (avg_open - avg_closed) * pitch_factor,
            samples=min(len(self._ear["left"]), len(self._ear["right"])),
            pitch_factor=pitch_factor)
        return self.last


class MouthBaseline:
    """Learns the driver's resting mouth opening so that someone whose mouth is
    naturally slightly open (or who talks a lot) does not trigger false yawns.
    Personal yawn threshold = max(config threshold, resting 90th percentile + margin)."""

    def __init__(self, margin: float = 0.35, sample_dt: float = 0.5, min_samples: int = 40):
        self.margin, self.dt, self.min_samples = margin, sample_dt, min_samples
        self.reset()

    def reset(self) -> None:
        self._v: Deque[float] = deque(maxlen=600)
        self._last_t: Optional[float] = None
        self.prior: Optional[float] = None

    def add(self, t: float, mar: float, yawning: bool) -> None:
        if yawning or (self._last_t is not None and t - self._last_t < self.dt):
            return
        self._last_t = t
        self._v.append(mar)

    def rest_p90(self) -> Optional[float]:
        if len(self._v) >= self.min_samples:
            return float(np.percentile(np.fromiter(self._v, float), 90))
        return self.prior

    def threshold(self, base: float) -> float:
        rest = self.rest_p90()
        return base if rest is None else max(base, rest + self.margin)


class PoseBaselineLearner:
    """Learns the driver's 'forward' head pose when no calibration was done.

    Drivers look at the road most of the time, so the rolling median of the
    head angles is a good estimate of the forward pose for *this* camera
    placement. Brief mirror checks barely move a median.
    """

    def __init__(self, history_s: float = 60.0, sample_hz: float = 5.0, min_samples: int = 25):
        self.n = max(10, int(history_s * sample_hz))
        self.dt = 1.0 / sample_hz
        self.min_samples = min_samples
        self.reset()

    def reset(self) -> None:
        self._yaw: Deque[float] = deque(maxlen=self.n)
        self._pitch: Deque[float] = deque(maxlen=self.n)
        self._last_t: Optional[float] = None

    def add(self, t: float, yaw: float, pitch: float) -> None:
        if self._last_t is None or t - self._last_t >= self.dt:
            self._last_t = t
            self._yaw.append(yaw)
            self._pitch.append(pitch)

    @property
    def ready(self) -> bool:
        return len(self._yaw) >= self.min_samples

    def baseline(self) -> Tuple[float, float]:
        return float(np.median(self._yaw)), float(np.median(self._pitch))
