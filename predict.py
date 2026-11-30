"""
predict.py - Predictive drowsiness: detects a *rising* fatigue trend before the
driver actually falls asleep.

Method (transparent trend analysis, not a trained model - no labelled
fatigue dataset exists for this project, so we do not pretend to have one):

1. Personal baseline. During the first `baseline_s` of attentive driving we
   record the driver's normal blink duration, blink rate, PERCLOS, yawn rate
   and head-nod rate. A saved driver profile can supply this directly.
2. Fatigue trend score (0-100), once per second, from how far the last
   minute has drifted from that baseline. Each indicator is known from the
   fatigue literature to change before sleep onset:
       longer blinks        (blink duration rises well before microsleeps)
       higher PERCLOS        (more time with eyes closed)
       more long blinks / yawns
       blink-rate change     (both strong rises and drops occur with fatigue)
       head nods             (brief downward drops of the head)
3. Trend. Least-squares slope of that score over the last `trend_window_s`
   gives points per minute; with the current score it projects the minutes
   until the "drowsy" level (`drowsy_score`). A confidence (0-1) combines how
   much data there is and how well a line fits (R^2).
4. Early warning. A rising, confident trend above `warn_score` raises the
   FATIGUE_PREDICTED advisory *before* PERCLOS / long-blink thresholds fire.

Everything is computed once per second on a few hundred floats.
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Deque, Dict, List, Optional, Tuple

import numpy as np

from config import PredictionConfig


@dataclass
class FatigueTrend:
    ready: bool = False                 # baseline learned
    baseline_progress: float = 0.0      # 0..1 while learning
    score: float = 0.0                  # 0-100 deviation from personal baseline
    slope_per_min: float = 0.0          # score points per minute
    state: str = "learning"             # learning | stable | rising | falling
    minutes_to_drowsy: Optional[float] = None
    confidence: float = 0.0
    early_warning: bool = False
    factors: Dict[str, float] = field(default_factory=dict)   # contribution of each indicator (points)
    history: List[Tuple[float, float]] = field(default_factory=list)   # (t, score) for charts, <= 5 min
    # What-if: where the score goes if nothing changes (linear trend, widening
    # uncertainty band). A projection, never a detection. [minutes, mid, low, high]
    projection: List[Tuple[float, float, float, float]] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["history"] = [[round(t, 1), round(s, 1)] for t, s in self.history]
        d["projection"] = [[m, round(a, 1), round(lo, 1), round(hi, 1)] for m, a, lo, hi in self.projection]
        return d


def project(score: float, slope: float, resid: float, confidence: float, span_s: float,
            horizon_min: int = 10) -> List[Tuple[float, float, float, float]]:
    """Extrapolate the fitted trend. The band starts at the fit's residual spread
    and widens the further ahead (and the less data / the poorer the fit) we look."""
    span_min = max(span_s / 60.0, 0.5)
    out = []
    for m in range(0, horizon_min + 1):
        mid = float(np.clip(score + slope * m, 0, 100))
        spread = (resid + 2.0) * (1.0 + m / span_min) * (1.5 - 0.5 * confidence)
        out.append((float(m), mid, float(np.clip(mid - spread, 0, 100)), float(np.clip(mid + spread, 0, 100))))
    return out


class NodDetector:
    """Counts head nods: the head drops forward (pitch down) by more than
    `nod_deg` relative to the forward pose and comes back within 2.5 s."""

    def __init__(self, nod_deg: float = 12.0):
        self.nod_deg = nod_deg
        self.reset()

    def reset(self) -> None:
        self._start: Optional[float] = None
        self.nods: Deque[float] = deque(maxlen=200)

    def update(self, t: float, rel_pitch: Optional[float]) -> None:
        if rel_pitch is None:
            self._start = None
            return
        if rel_pitch > self.nod_deg:
            if self._start is None:
                self._start = t
        elif self._start is not None:
            if 0.25 <= t - self._start <= 2.5:       # quick drop-and-recover; long = looking down
                self.nods.append(t)
            self._start = None

    def count_since(self, t0: float) -> int:
        return sum(1 for x in self.nods if x >= t0)


class FatiguePredictor:
    def __init__(self, cfg: PredictionConfig):
        self.cfg = cfg
        self.nods = NodDetector(cfg.nod_deg)
        self.reset()

    def reset(self) -> None:
        self._base_samples: List[dict] = []
        self.baseline: Optional[dict] = None
        self._scores: Deque[Tuple[float, float]] = deque(maxlen=1800)
        self._last_t: Optional[float] = None
        self._warn_since: Optional[float] = None
        self.nods.reset()
        self.state = FatigueTrend()

    def set_baseline(self, baseline: Optional[dict]) -> None:
        """Use a stored personal baseline (driver profile) instead of learning one."""
        if baseline and baseline.get("blink_dur", 0) > 0:
            self.baseline = dict(baseline)

    # ----------------------------------------------------------------- input
    def observe_frame(self, t: float, rel_pitch: Optional[float]) -> None:
        self.nods.update(t, rel_pitch)

    def update(self, t: float, drowsy, face_present: bool) -> FatigueTrend:
        """Call every frame; the work happens at most once per `sample_s`."""
        if self._last_t is not None and t - self._last_t < self.cfg.sample_s:
            return self.state
        self._last_t = t
        c = self.cfg
        if not face_present or drowsy.window_coverage < 0.5:
            return self.state                       # not enough observation to judge
        feat = {
            "blink_dur": float(drowsy.mean_blink_duration or 0.0),
            "blink_rate": float(drowsy.blinks_per_min or 0.0),
            "perclos": float(drowsy.perclos or 0.0),
            "long_blinks": float(drowsy.long_blinks_in_window),
            "yawns": float(drowsy.yawns_in_window),
            "nods": float(self.nods.count_since(t - 60.0)),
        }
        if self.baseline is None:
            # Only learn from calm minutes: an already-drowsy start must not become "normal".
            if feat["perclos"] < 0.12 and feat["long_blinks"] < 2 and feat["blink_dur"] > 0:
                self._base_samples.append(feat)
            n_needed = max(1, int(c.baseline_s / c.sample_s))
            self.state.baseline_progress = round(min(1.0, len(self._base_samples) / n_needed), 2)
            if len(self._base_samples) >= n_needed:
                self.baseline = {k: float(np.median([s[k] for s in self._base_samples])) for k in feat}
            else:
                self.state.state = "learning"
                return self.state

        factors = self._factors(feat)
        score = min(100.0, sum(factors.values()))
        self._scores.append((t, score))
        self.state = self._trend(t, score, factors)
        return self.state

    # --------------------------------------------------------------- scoring
    def _factors(self, f: dict) -> Dict[str, float]:
        b = self.baseline
        base_dur = max(0.08, b["blink_dur"])
        base_rate = max(4.0, b["blink_rate"])
        out = {
            # blink 50 % longer than this driver's normal -> 15 pts, doubles -> 30
            "blink_duration": 30.0 * float(np.clip((f["blink_dur"] / base_dur - 1.0), 0, 1)) if f["blink_dur"] else 0.0,
            # absolute PERCLOS above the driver's own level; 15 percentage points -> 30
            "eye_closure": 30.0 * float(np.clip((f["perclos"] - b["perclos"]) / 0.15, 0, 1)),
            "long_blinks": 15.0 * float(np.clip((f["long_blinks"] - b["long_blinks"]) / 3.0, 0, 1)),
            "yawning": 10.0 * float(np.clip((f["yawns"] - b["yawns"]) / 2.0, 0, 1)),
            "blink_rate": 5.0 * float(np.clip(abs(f["blink_rate"] / base_rate - 1.0) / 0.6, 0, 1)),
            "head_nods": 10.0 * float(np.clip((f["nods"] - b["nods"]) / 2.0, 0, 1)),
        }
        return {k: round(v, 1) for k, v in out.items()}

    def _trend(self, t: float, score: float, factors: Dict[str, float]) -> FatigueTrend:
        c = self.cfg
        pts = [(x, s) for x, s in self._scores if x >= t - c.trend_window_s]
        slope, r2, resid = 0.0, 0.0, 0.0
        if len(pts) >= 10:
            x = np.array([p[0] for p in pts]) / 60.0
            y = np.array([p[1] for p in pts])
            if np.ptp(x) > 0:
                slope, intercept = np.polyfit(x, y, 1)
                pred = slope * x + intercept
                resid = float(np.std(y - pred))
                ss_tot = float(np.sum((y - y.mean()) ** 2))
                r2 = 1.0 - float(np.sum((y - pred) ** 2)) / ss_tot if ss_tot > 1e-9 else 0.0
        span = (pts[-1][0] - pts[0][0]) if len(pts) > 1 else 0.0
        confidence = float(np.clip(span / c.trend_window_s, 0, 1) * np.clip(max(r2, 0.0) * 1.5, 0, 1))
        smoothed = float(np.mean([s for _, s in pts[-15:]])) if pts else score
        if slope >= c.rising_slope:
            state = "rising"
        elif slope <= -c.rising_slope:
            state = "falling"
        else:
            state = "stable"
        minutes = None
        if state == "rising" and smoothed < c.drowsy_score:
            minutes = round((c.drowsy_score - smoothed) / slope, 1)
        elif smoothed >= c.drowsy_score:
            minutes = 0.0
        early = (smoothed >= c.warn_score and confidence >= c.min_confidence
                 and (state == "rising" or smoothed >= c.drowsy_score))
        # Debounce: the advisory needs the condition for `confirm_s` and is
        # released only when the score is clearly lower again (hysteresis).
        if early:
            if self._warn_since is None:
                self._warn_since = t
            early = t - self._warn_since >= c.confirm_s
        elif self.state.early_warning and smoothed >= c.warn_score * 0.8:
            early = True
        else:
            self._warn_since = None
        hist = [(x - t, s) for x, s in self._scores if x >= t - 300]
        if len(hist) > 150:
            hist = hist[:: max(1, len(hist) // 150)]
        return FatigueTrend(ready=True, baseline_progress=1.0, score=round(smoothed, 1),
                            slope_per_min=round(float(slope), 2), state=state, minutes_to_drowsy=minutes,
                            confidence=round(confidence, 2), early_warning=early, factors=factors, history=hist,
                            projection=project(smoothed, float(slope), resid, confidence, span) if len(pts) >= 10 else [])
