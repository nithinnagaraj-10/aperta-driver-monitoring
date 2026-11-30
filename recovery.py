"""
recovery.py - Genuine recovery detection after a fatigue or distraction episode.

One normal frame is not recovery. After an episode the driver enters a
*recovering* state and must show sustained normal behaviour before the live
risk returns to "safe":

    kind          triggered by                                    needs
    fatigue       eye closure, drowsiness / fatigue-trend alerts   `fatigue_s` of normal eyes
    emergency     any alert that reached the emergency level       `emergency_s`
    distraction   looking away, phone in view                      `distraction_s` facing the road

"Normal" = face visible, eyes not closed longer than a blink, no long blink,
head not turned away, no alert active (and for fatigue: the fatigue trend not
rising). A lapse resets the clock. Alarms are *not* prolonged by this - they
stop as soon as the condition clears; only the risk level and the on-screen
state wait for real recovery.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional

from config import RecoveryConfig

FATIGUE = {"PROLONGED_EYE_CLOSURE", "DROWSINESS_WARNING", "FATIGUE_PREDICTED"}
DISTRACTION = {"LOOKING_AWAY", "PHONE_DETECTED"}
RANK = {"distraction": 0, "fatigue": 1, "emergency": 2}


@dataclass
class RecoveryState:
    active: bool = False
    kind: str = ""
    progress_s: float = 0.0
    required_s: float = 0.0
    resets: int = 0
    last_reset_reason: str = ""
    recovered: int = 0                 # completed recoveries this session

    def to_dict(self) -> dict:
        d = asdict(self)
        d["progress_s"] = round(self.progress_s, 1)
        return d


class RecoveryMonitor:
    def __init__(self, cfg: RecoveryConfig, logger=None):
        self.cfg = cfg
        self.logger = logger
        self.reset()

    def reset(self, session_id: Optional[int] = None) -> None:
        self.session_id = session_id
        self.state = RecoveryState()
        self._started_wall = 0.0
        self._last_t: Optional[float] = None

    def _required(self, kind: str) -> float:
        return {"fatigue": self.cfg.fatigue_s, "emergency": self.cfg.emergency_s,
                "distraction": self.cfg.distraction_s}[kind]

    def update(self, t: float, wall: float, open_events: dict, face_present: bool, drowsy, dist,
               trend=None) -> RecoveryState:
        st = self.state
        dt = 0.0 if self._last_t is None else max(0.0, min(0.5, t - self._last_t))
        self._last_t = t
        # (re)enter recovery for every episode that is happening now
        for ev in open_events.values():
            etype = ev.event_type.value
            kind = ("emergency" if ev.peak_level == "emergency" else
                    "fatigue" if etype in FATIGUE else "distraction" if etype in DISTRACTION else "")
            if not kind or not ev.condition_active:
                continue
            if not st.active:
                st.active, st.kind, st.progress_s, st.required_s = True, kind, 0.0, self._required(kind)
                self._started_wall = wall
            elif RANK[kind] > RANK.get(st.kind, -1):
                st.kind, st.required_s = kind, self._required(kind)
        if not st.active:
            return st
        lapse = self._lapse(open_events, face_present, drowsy, dist, trend)
        if lapse:
            if st.progress_s > 0:
                st.resets += 1
            st.progress_s, st.last_reset_reason = 0.0, lapse
        else:
            st.progress_s += dt
            if st.progress_s >= st.required_s:
                self._complete(wall)
        return self.state

    def _lapse(self, open_events, face_present, drowsy, dist, trend) -> str:
        if any(ev.condition_active and ev.event_type.value != "CAMERA_UNAVAILABLE" for ev in open_events.values()):
            return "an alert is still active"
        if not face_present:
            return "face not visible"
        if drowsy is not None:
            if drowsy.eyes_closed and drowsy.closure_duration > self.cfg.max_blink_s:
                return "eyes closed"
            if self.state.kind != "distraction" and drowsy.long_blinks_in_window and drowsy.mean_blink_duration > 0.4:
                return "slow blinks"
        if dist is not None and (dist.looking_away or (dist.deviating and dist.deviation_duration > 1.0)):
            return "looking away"
        if self.state.kind != "distraction" and trend is not None and getattr(trend, "early_warning", False):
            return "fatigue trend still high"
        return ""

    def _complete(self, wall: float) -> None:
        st = self.state
        if self.logger is not None and self.session_id is not None:
            self.logger.add_recovery(self.session_id, st.kind, self._started_wall, wall, st.resets)
        self.state = RecoveryState(recovered=st.recovered + 1)

    def risk_points(self) -> float:
        """Residual risk while recovering: fades out as normal behaviour accumulates."""
        st = self.state
        if not st.active or st.required_s <= 0:
            return 0.0
        base = {"emergency": 40.0, "fatigue": 30.0, "distraction": 15.0}[st.kind]
        return round(base * (1.0 - min(1.0, st.progress_s / st.required_s)), 1)
