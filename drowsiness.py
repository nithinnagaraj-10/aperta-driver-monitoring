"""
drowsiness.py - Eye-closure, blink, PERCLOS and yawn analysis over time.

Everything here is driven by *timestamps*, never by frame counts, so the
behaviour is the same at 10 FPS and at 30 FPS.

Per-update input: the time `t` (seconds), an eye signal and the mouth aspect
ratio (MAR), or None when no reliable face is available. The eye signal is
either the raw eye aspect ratio (EAR) with the configured thresholds, or - in
the live system - the adaptive, per-driver normalised eye *openness* from
adaptive.py together with its own thresholds (passed as `thresholds`).

Indicators produced (all heuristics - a camera cannot diagnose sleepiness):

* eyes_closed / closure_duration  - current closure, with hysteresis so EAR
  noise near the threshold does not cause flicker.
* PROLONGED_EYE_CLOSURE           - eyes continuously closed >= prolonged_closure_s.
* blink statistics                - normal blinks (< blink_max_s) and long
                                    blinks (blink_max_s .. prolonged_closure_s).
* PERCLOS                         - % of time eyes were closed in a rolling window.
* yawns                           - MAR above threshold for >= yawn_min_s.
* DROWSINESS_WARNING              - any rolling indicator above its threshold;
                                    clears only after warning_recovery_s below.
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
from typing import Deque, Optional, Tuple

from config import DrowsinessConfig

MAX_SAMPLE_DT = 0.5   # a gap longer than this (frame drop) is not counted as observed time


@dataclass
class DrowsinessState:
    face_present: bool = False
    eyes_closed: bool = False
    closure_duration: float = 0.0
    prolonged_closure: bool = False
    blink_count: int = 0                 # whole session
    long_blink_count: int = 0            # whole session
    yawn_count: int = 0                  # whole session
    blinks_per_min: float = 0.0          # rolling window
    mean_blink_duration: float = 0.0     # rolling window, seconds
    long_blinks_in_window: int = 0
    yawns_in_window: int = 0
    perclos: float = 0.0                 # 0..1, rolling window
    window_coverage: float = 0.0         # 0..1, how much of the window has data
    yawning: bool = False
    drowsiness_warning: bool = False
    warning_reasons: tuple = ()
    fatigue_index: float = 0.0           # 0..100 heuristic, NOT a medical measure
    ear_closed_threshold: float = 0.0
    ear_open_threshold: float = 0.0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["warning_reasons"] = list(self.warning_reasons)
        return d


class DrowsinessDetector:
    def __init__(self, cfg: DrowsinessConfig, face_lost_grace_s: float = 1.0):
        self.cfg = cfg
        self.face_lost_grace_s = face_lost_grace_s
        self.baseline_ear: Optional[float] = None
        self.reset()

    # ------------------------------------------------------------ settings
    def reset(self) -> None:
        self._last_t: Optional[float] = None
        self._eyes_closed = False
        self._closure_start: Optional[float] = None
        self._prolonged_active = False
        self._samples: Deque[Tuple[float, float, bool]] = deque()   # (t, dt, closed)
        self._blinks: Deque[Tuple[float, float]] = deque()           # (t_end, duration)
        self._yawns: Deque[float] = deque()                          # yawn start times
        self._yawn_candidate_start: Optional[float] = None
        self._yawning = False
        self._face_missing_since: Optional[float] = None
        self._warning_active = False
        self._warning_clear_since: Optional[float] = None
        self._first_t: Optional[float] = None
        self._override: Optional[Tuple[float, float]] = None
        self.mar_threshold: Optional[float] = None      # personal yawn threshold (adaptive.MouthBaseline)
        self.blink_count = 0
        self.long_blink_count = 0
        self.yawn_count = 0
        self.state = DrowsinessState()

    def set_baseline(self, open_ear: Optional[float]) -> None:
        """Use a calibrated open-eye EAR for this driver (None = use absolute thresholds)."""
        self.baseline_ear = open_ear if open_ear and open_ear > 0.05 else None

    @property
    def thresholds(self) -> Tuple[float, float]:
        c = self.cfg
        if self._override is not None:
            return self._override
        if self.baseline_ear:
            return (self.baseline_ear * c.calibrated_closed_ratio,
                    self.baseline_ear * c.calibrated_open_ratio)
        return c.ear_closed, max(c.ear_open, c.ear_closed)

    # -------------------------------------------------------------- update
    def update(self, t: float, ear: Optional[float], mar: Optional[float] = None,
               thresholds: Optional[Tuple[float, float]] = None) -> DrowsinessState:
        c = self.cfg
        if self._first_t is None:
            self._first_t = t
        if thresholds is not None:
            self._override = (float(thresholds[0]), max(float(thresholds[1]), float(thresholds[0])))
        closed_thr, open_thr = self.thresholds

        if ear is None:
            # No reliable face: keep the closure state through a short dropout,
            # but abandon it (without counting a blink) after the grace period.
            if self._face_missing_since is None:
                self._face_missing_since = t
            if t - self._face_missing_since >= self.face_lost_grace_s:
                self._abort_closure()
                self._yawn_candidate_start = None
                self._yawning = False
            self._last_t = t
            return self._build_state(t, face_present=False)

        self._face_missing_since = None

        # --- time-weighted sample for PERCLOS ---------------------------
        if self._last_t is not None:
            dt = t - self._last_t
            if 0 < dt <= MAX_SAMPLE_DT:
                self._samples.append((t, dt, self._eyes_closed))
        self._last_t = t

        # --- eye state with hysteresis ----------------------------------
        if not self._eyes_closed and ear < closed_thr:
            self._eyes_closed = True
            self._closure_start = t
        elif self._eyes_closed and ear > open_thr:
            self._finish_closure(t)

        if self._eyes_closed and self._closure_start is not None:
            if t - self._closure_start >= c.prolonged_closure_s:
                self._prolonged_active = True

        # --- yawning -------------------------------------------------------
        if mar is not None:
            mar_yawn = self.mar_threshold or c.mar_yawn
            if mar >= mar_yawn:
                if self._yawn_candidate_start is None:
                    self._yawn_candidate_start = t
                if not self._yawning and t - self._yawn_candidate_start >= c.yawn_min_s:
                    self._yawning = True
                    self._yawns.append(self._yawn_candidate_start)
                    self.yawn_count += 1
            elif mar < mar_yawn * 0.8:         # hysteresis
                self._yawn_candidate_start = None
                self._yawning = False

        return self._build_state(t, face_present=True)

    # ------------------------------------------------------------ helpers
    def _finish_closure(self, t: float) -> None:
        start = self._closure_start if self._closure_start is not None else t
        duration = t - start
        self._eyes_closed = False
        self._closure_start = None
        self._prolonged_active = False
        if duration < self.cfg.blink_max_s:
            self.blink_count += 1
            self._blinks.append((t, duration))
        elif duration < self.cfg.prolonged_closure_s:
            self.long_blink_count += 1
            self.blink_count += 1
            self._blinks.append((t, duration))
        # closures >= prolonged are reported as PROLONGED_EYE_CLOSURE, not blinks

    def _abort_closure(self) -> None:
        self._eyes_closed = False
        self._closure_start = None
        self._prolonged_active = False

    def _trim(self, t: float) -> None:
        horizon = t - self.cfg.window_s
        while self._samples and self._samples[0][0] < horizon:
            self._samples.popleft()
        while self._blinks and self._blinks[0][0] < horizon:
            self._blinks.popleft()
        while self._yawns and self._yawns[0] < horizon:
            self._yawns.popleft()

    def _build_state(self, t: float, face_present: bool) -> DrowsinessState:
        c = self.cfg
        self._trim(t)
        observed = sum(dt for _, dt, _ in self._samples)
        closed = sum(dt for _, dt, cl in self._samples if cl)
        coverage = min(1.0, observed / c.window_s) if c.window_s > 0 else 0.0
        perclos = closed / observed if observed > 0 else 0.0

        first = self._first_t if self._first_t is not None else t   # 0.0 is a valid start time
        span = min(c.window_s, max(t - first, 1e-6))
        blinks_per_min = len(self._blinks) * 60.0 / span if span >= 5.0 else 0.0
        durations = [d for _, d in self._blinks]
        mean_blink = sum(durations) / len(durations) if durations else 0.0
        long_blinks = sum(1 for d in durations if d >= c.blink_max_s)
        yawns = len(self._yawns)

        reasons = []
        enough_data = coverage >= c.min_window_coverage
        if enough_data and perclos >= c.perclos_threshold:
            reasons.append("high_perclos")
        if long_blinks >= c.long_blinks_threshold:
            reasons.append("frequent_long_blinks")
        if yawns >= c.yawns_threshold:
            reasons.append("frequent_yawning")

        if reasons:
            self._warning_active = True
            self._warning_clear_since = None
        elif self._warning_active:
            if self._warning_clear_since is None:
                self._warning_clear_since = t
            if t - self._warning_clear_since >= c.warning_recovery_s:
                self._warning_active = False
                self._warning_clear_since = None

        def ratio(v, thr):
            return min(1.0, v / thr) if thr > 0 else 0.0

        fatigue = 100.0 * (0.5 * (ratio(perclos, c.perclos_threshold) if enough_data else 0.0)
                           + 0.25 * ratio(long_blinks, c.long_blinks_threshold)
                           + 0.25 * ratio(yawns, c.yawns_threshold))

        closed_thr, open_thr = self.thresholds
        closure = (t - self._closure_start) if (self._eyes_closed and self._closure_start is not None) else 0.0
        self.state = DrowsinessState(
            face_present=face_present,
            eyes_closed=self._eyes_closed,
            closure_duration=round(closure, 3),
            prolonged_closure=self._prolonged_active,
            blink_count=self.blink_count,
            long_blink_count=self.long_blink_count,
            yawn_count=self.yawn_count,
            blinks_per_min=round(blinks_per_min, 1),
            mean_blink_duration=round(mean_blink, 3),
            long_blinks_in_window=long_blinks,
            yawns_in_window=yawns,
            perclos=round(perclos, 4),
            window_coverage=round(coverage, 3),
            yawning=self._yawning,
            drowsiness_warning=self._warning_active,
            warning_reasons=tuple(reasons),
            fatigue_index=round(fatigue, 1),
            ear_closed_threshold=round(closed_thr, 4),
            ear_open_threshold=round(open_thr, 4),
        )
        return self.state
