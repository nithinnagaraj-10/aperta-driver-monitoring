"""
responses.py - Driver response intelligence: how the driver reacts to alerts.

For every alert that actually sounds, one record follows its life:

    sounding ──► acknowledged   (pressed "I'm alert" / Space)          ┐
            └──► self-corrected (opened eyes, looked back at the road) ├─► response time
            └──► ignored        (no response within `ignore_after_s`,  ┘   (even if it comes later)
                                 or it escalated to a higher level first)
    after it ends ──► improved / not improved   (mean safety score over the next
                                                  `follow_s` vs. before the alert)
                 └──► relapsed  (the same problem returned within `relapse_s`)

The session statistics (median response time, % ignored, % improved...) feed
the escalation policy (alerts escalate faster for a driver who keeps
ignoring them) and the review / analytics screens.
"""
from __future__ import annotations

import statistics
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Deque, Dict, List, Optional, Tuple

from config import ResponseConfig

SKIP = {"CAMERA_UNAVAILABLE"}          # not a driver behaviour


@dataclass
class AlertResponse:
    key: int                            # ActiveEvent.local_id
    event_type: str
    level: str
    started_t: float
    started_wall: float
    db_event_id: Optional[int] = None
    safety_before: Optional[float] = None
    peak_level: str = ""
    escalated: bool = False
    outcome: str = "pending"            # pending | acknowledged | self_corrected | unresolved
    ignored: bool = False
    response_s: Optional[float] = None
    ended_t: Optional[float] = None
    safety_after: Optional[float] = None
    improved: Optional[bool] = None
    relapsed: bool = False
    _after: List[float] = field(default_factory=list, repr=False)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("_after", None)
        return d


class ResponseTracker:
    def __init__(self, cfg: ResponseConfig, logger=None):
        self.cfg = cfg
        self.logger = logger
        self.reset()

    def reset(self, session_id: Optional[int] = None) -> None:
        self.session_id = session_id
        self.open: Dict[int, AlertResponse] = {}
        self.following: List[AlertResponse] = []      # ended, measuring the after-effect
        self.done: List[AlertResponse] = []
        self._safety: Deque[Tuple[float, float]] = deque(maxlen=600)
        self._last_end_by_type: Dict[str, float] = {}

    # ----------------------------------------------------------------- input
    def acknowledge(self, t: float, via: str = "button") -> None:
        for r in self.open.values():
            if r.response_s is None:
                r.response_s = round(t - r.started_t, 2)
                r.outcome = "acknowledged_voice" if via == "voice" else "acknowledged"

    def update(self, t: float, open_events: dict, safety: Optional[float]) -> List[AlertResponse]:
        """`open_events`: AlertManager.open_events. Returns records finished this call."""
        if safety is not None:
            self._safety.append((t, safety))
        seen = set()
        for ev in open_events.values():
            etype = ev.event_type.value
            if etype in SKIP:
                continue
            seen.add(ev.local_id)
            r = self.open.get(ev.local_id)
            if r is None:
                if not (ev.alarm_sounding and ev.condition_active):
                    continue
                r = AlertResponse(ev.local_id, etype, ev.level, t, ev.start_wall, ev.db_id,
                                  self._mean_safety(t - 10, t), ev.level)
                last_end = self._last_end_by_type.get(etype)
                r.relapsed = last_end is not None and t - last_end <= self.cfg.relapse_s
                self.open[ev.local_id] = r
            r.db_event_id = ev.db_id
            if ev.level != r.peak_level and _rank(ev.level) > _rank(r.peak_level):
                r.peak_level, r.escalated = ev.level, True
                if r.response_s is None:
                    r.ignored = True          # it got worse before the driver did anything
            if r.response_s is None and t - r.started_t >= self.cfg.ignore_after_s:
                r.ignored = True
            if not ev.condition_active and r.response_s is None:
                r.response_s = round(t - r.started_t, 2)
                r.outcome = "self_corrected"
            if not ev.condition_active and r.ended_t is None:
                r.ended_t = t
        # events that disappeared (merge gap passed / session closed)
        for key in [k for k in self.open if k not in seen]:
            r = self.open.pop(key)
            if r.ended_t is None:
                r.ended_t = t
            if r.response_s is None:
                r.response_s = round(r.ended_t - r.started_t, 2)
                r.outcome = "self_corrected"
            self._last_end_by_type[r.event_type] = r.ended_t
            self.following.append(r)
        return self._finish_following(t)

    def _finish_following(self, t: float, force: bool = False) -> List[AlertResponse]:
        finished = []
        for r in list(self.following):
            if force or t - r.ended_t >= self.cfg.follow_s:
                r.safety_after = self._mean_safety(r.ended_t, r.ended_t + self.cfg.follow_s)
                if r.safety_after is not None and r.safety_before is not None:
                    r.improved = r.safety_after >= max(r.safety_before - 5, 0) and r.safety_after >= 60
                elif r.safety_after is not None:
                    r.improved = r.safety_after >= 60
                self.following.remove(r)
                self.done.append(r)
                finished.append(r)
                if self.logger is not None and self.session_id is not None:
                    self.logger.add_response(self.session_id, r.to_dict())
        return finished

    def close(self, t: float) -> List[AlertResponse]:
        """Session end: finish everything with whatever data exists."""
        for r in self.open.values():
            if r.ended_t is None:
                r.ended_t = t
            if r.response_s is None:
                r.outcome = "unresolved"
            self.following.append(r)
        self.open = {}
        return self._finish_following(t, force=True)

    # ----------------------------------------------------------------- stats
    def _mean_safety(self, t0: float, t1: float) -> Optional[float]:
        vals = [v for t, v in self._safety if t0 <= t <= t1]
        return round(statistics.fmean(vals), 1) if vals else None

    def recent_ignored(self, t: float, window_s: float = 600.0) -> int:
        recs = self.done + self.following + list(self.open.values())
        return sum(1 for r in recs if r.ignored and t - r.started_t <= window_s)

    def stats(self) -> dict:
        return summarize([r.to_dict() for r in self.done + self.following + list(self.open.values())])


def _rank(level: str) -> int:
    from alerts import LEVEL_RANK
    return LEVEL_RANK.get(level, -1)


def summarize(records: List[dict]) -> dict:
    """Statistics over response records (live tracker or rows from the database)."""
    n = len(records)
    times = [r["response_s"] for r in records if r.get("response_s") is not None]
    judged = [r for r in records if r.get("improved") is not None]
    out = {
        "alerts": n,
        "median_response_s": round(statistics.median(times), 1) if times else None,
        "acknowledged": sum(1 for r in records if (r.get("outcome") or "").startswith("acknowledged")),
        "by_voice": sum(1 for r in records if r.get("outcome") == "acknowledged_voice"),
        "self_corrected": sum(1 for r in records if r.get("outcome") == "self_corrected"),
        "ignored": sum(1 for r in records if r.get("ignored")),
        "escalated": sum(1 for r in records if r.get("escalated")),
        "relapsed": sum(1 for r in records if r.get("relapsed")),
        "improved_pct": round(100.0 * sum(1 for r in judged if r["improved"]) / len(judged)) if judged else None,
    }
    # Responsiveness 0-100: fast responses, few ignored alerts, few relapses.
    if n:
        speed = 1.0 if out["median_response_s"] is None else max(0.0, 1.0 - (out["median_response_s"] - 1.0) / 9.0)
        score = 100 * (0.5 * min(1.0, speed) + 0.3 * (1 - out["ignored"] / n) + 0.2 * (1 - out["relapsed"] / n))
        out["responsiveness"] = round(max(0.0, min(100.0, score)))
    else:
        out["responsiveness"] = None
    return out
