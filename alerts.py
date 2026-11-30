"""
alerts.py - Turns per-frame conditions into events, alarms, cooldowns and recovery.

Detectors say *what is true right now* (e.g. "eyes have been closed for 1.6 s").
The AlertManager decides *what to do about it*:

* One event per episode - a condition that stays true for 10 s produces one
  event (with a duration), never one row per frame.
* Merge gap - if a condition drops out briefly (< merge_gap_s) and comes back,
  it continues the same event instead of creating a duplicate.
* Cooldown - the audible alarm for a *warning* will not re-sound within
  cooldown_s of the previous alarm of that type (the event is still logged).
  Critical alarms (eyes closed) are never silenced by the cooldown.
* Alert levels - every open event maps to one of five escalating levels,
  each with its own sound pattern, tempo and loudness in the browser:
      advisory  - early fatigue signs: soft chime, spoken suggestion
      warning   - distraction / fatigue: repeating two-tone
      critical  - eyes closed, sustained distraction: fast high-pitch pulses
      emergency - eyes closed >= emergency_closure_s, or a critical alarm
                  left unanswered for unresponsive_after_s: siren sweep;
                  starts the emergency workflow (emergency.py)
      system    - camera unavailable: low double tone
  Within a level the intensity ramps up over ramp_s so the first second is
  noticeable without being startling, and gets louder if ignored.
* Escalation - an event that stays active for escalate_after_s becomes
  "critical" and re-arms the alarm.
* Acknowledge - the operator can mute the alarm for ack_silence_s; the
  event keeps being tracked and logged.
* Recovery - the alarm stops as soon as the condition is no longer true.

Audible output normally happens in the browser (Web Audio). `AudioAlarm`
optionally beeps on the computer running Python as well.
"""
from __future__ import annotations

import itertools
import logging
import platform
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional

from config import AlertConfig

log = logging.getLogger(__name__)


class EventType(str, Enum):
    PROLONGED_EYE_CLOSURE = "PROLONGED_EYE_CLOSURE"
    DROWSINESS_WARNING = "DROWSINESS_WARNING"
    FATIGUE_PREDICTED = "FATIGUE_PREDICTED"
    LOOKING_AWAY = "LOOKING_AWAY"
    PHONE_DETECTED = "PHONE_DETECTED"
    FACE_NOT_VISIBLE = "FACE_NOT_VISIBLE"
    CAMERA_UNAVAILABLE = "CAMERA_UNAVAILABLE"


# Highest priority first - decides the "current alert reason" shown on screen.
PRIORITY = [
    EventType.PROLONGED_EYE_CLOSURE,
    EventType.LOOKING_AWAY,
    EventType.PHONE_DETECTED,
    EventType.DROWSINESS_WARNING,
    EventType.FACE_NOT_VISIBLE,
    EventType.FATIGUE_PREDICTED,
    EventType.CAMERA_UNAVAILABLE,
]

BASE_SEVERITY = {
    EventType.PROLONGED_EYE_CLOSURE: "critical",
    EventType.LOOKING_AWAY: "warning",
    EventType.PHONE_DETECTED: "warning",
    EventType.DROWSINESS_WARNING: "warning",
    EventType.FATIGUE_PREDICTED: "warning",
    EventType.FACE_NOT_VISIBLE: "warning",
    EventType.CAMERA_UNAVAILABLE: "system",
}

MESSAGES = {
    EventType.PROLONGED_EYE_CLOSURE: "Eyes closed too long - wake up!",
    EventType.DROWSINESS_WARNING: "Signs of fatigue - consider taking a break",
    EventType.FATIGUE_PREDICTED: "Fatigue is building up - plan a break soon",
    EventType.LOOKING_AWAY: "Eyes on the road - head turned away",
    EventType.PHONE_DETECTED: "Phone detected in view",
    EventType.FACE_NOT_VISIBLE: "Driver's face not visible",
    EventType.CAMERA_UNAVAILABLE: "Camera unavailable - monitoring paused",
}

LEVELS = ("advisory", "system", "warning", "critical", "emergency")   # ascending urgency
LEVEL_RANK = {lvl: i for i, lvl in enumerate(LEVELS)}

LEVEL_MESSAGES = {
    "advisory": "Early signs of fatigue",
    "warning": "Attention needed",
    "critical": "Danger - respond now",
    "emergency": "Driver unresponsive",
    "system": "Monitoring degraded",
}

_ids = itertools.count(1)


@dataclass
class ActiveEvent:
    event_type: EventType
    start_t: float
    start_wall: float
    last_active_t: float
    severity: str
    evidence: Dict[str, float] = field(default_factory=dict)
    local_id: int = field(default_factory=lambda: next(_ids))
    db_id: Optional[int] = None
    condition_active: bool = True
    inactive_since: Optional[float] = None
    alarm_sounding: bool = False
    level: str = ""
    peak_level: str = ""
    sound_t: float = 0.0                     # when the current audible phase started
    next_sound_t: Optional[float] = None     # advisories: when they may chime again

    @property
    def duration(self) -> float:
        return max(0.0, self.last_active_t - self.start_t)

    def to_dict(self, now: float) -> dict:
        end = now if self.condition_active else self.last_active_t
        return {
            "id": self.local_id,
            "db_id": self.db_id,
            "event_type": self.event_type.value,
            "severity": self.severity,
            "message": MESSAGES[self.event_type],
            "started_at": self.start_wall,
            "duration_s": round(max(0.0, end - self.start_t), 2),
            "condition_active": self.condition_active,
            "alarm": self.alarm_sounding,
            "level": self.level,
            "peak_level": self.peak_level,
            "evidence": self.evidence,
        }


@dataclass
class Transition:
    kind: str                 # "started" | "escalated" | "emergency" | "ended"
    event: ActiveEvent
    end_wall: Optional[float] = None


def merge_evidence(target: Dict[str, float], new: Dict[str, float]) -> None:
    """Keep the peak of numeric evidence (e.g. longest closure, highest confidence)."""
    for k, v in new.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool) and isinstance(target.get(k), (int, float)):
            target[k] = max(target[k], v)
        else:
            target[k] = v


class AlertManager:
    def __init__(self, cfg: AlertConfig):
        self.cfg = cfg
        self.reset()

    def reset(self) -> None:
        self.open_events: Dict[EventType, ActiveEvent] = {}
        self._last_alarm_t: Dict[EventType, float] = {}
        self._muted_until: float = float("-inf")
        self._last_ack_t: float = float("-inf")
        self._ack_level: Optional[str] = None
        self._top_level: Optional[str] = None
        self._top_since: float = 0.0
        self.fast = False                       # adaptive escalation (driver keeps ignoring alerts)
        self.fast_reason = ""

    def set_fast_escalation(self, on: bool, reason: str = "") -> None:
        self.fast = bool(on and self.cfg.adaptive_escalation)
        self.fast_reason = reason if self.fast else ""

    @property
    def escalate_after(self) -> float:
        return max(2.0, self.cfg.escalate_after_s * (0.5 if self.fast else 1.0))

    @property
    def unresponsive_after(self) -> float:
        return max(5.0, self.cfg.unresponsive_after_s * (0.6 if self.fast else 1.0))

    # ------------------------------------------------------------- update
    def update(self, now: float, wall: float, conditions: Dict[EventType, Dict[str, float]]) -> List[Transition]:
        """`conditions` maps each currently-true event type to its evidence."""
        transitions: List[Transition] = []
        for etype in PRIORITY:
            active = etype in conditions
            ev = self.open_events.get(etype)
            if active:
                evidence = dict(conditions[etype])
                if ev is None:
                    ev = ActiveEvent(etype, now, wall, now, BASE_SEVERITY[etype], evidence)
                    self.open_events[etype] = ev
                    transitions.append(Transition("started", ev))
                    self._maybe_sound(ev, now)
                else:
                    merge_evidence(ev.evidence, evidence)
                    ev.last_active_t = now
                    if not ev.condition_active:          # came back within the merge gap
                        ev.condition_active = True
                        ev.inactive_since = None
                        self._maybe_sound(ev, now)
                    if (ev.severity == "warning" and now - ev.start_t >= self.escalate_after
                            and etype not in (EventType.DROWSINESS_WARNING, EventType.FATIGUE_PREDICTED)):
                        ev.severity = "critical"
                        transitions.append(Transition("escalated", ev))
                        self._maybe_sound(ev, now, force=True)
                self._update_level(ev, now, transitions)
                self._advisory_rhythm(ev, now)
            elif ev is not None:
                if ev.condition_active:
                    ev.condition_active = False
                    ev.inactive_since = now
                    ev.alarm_sounding = False             # recovery: stop the noise immediately
                since = ev.inactive_since if ev.inactive_since is not None else now
                if now - since >= self.cfg.merge_gap_s:
                    del self.open_events[etype]
                    end_wall = ev.start_wall + ev.duration
                    transitions.append(Transition("ended", ev, end_wall))
        return transitions

    def close_all(self, now: float) -> List[Transition]:
        """Finish every open event (session stop / shutdown)."""
        out = []
        for etype in list(self.open_events):
            ev = self.open_events.pop(etype)
            if ev.condition_active:
                ev.last_active_t = now
            ev.alarm_sounding = False
            out.append(Transition("ended", ev, ev.start_wall + ev.duration))
        return out

    def _event_level(self, ev: ActiveEvent, now: float) -> str:
        c = self.cfg
        if ev.event_type == EventType.CAMERA_UNAVAILABLE:
            return "system"
        if ev.event_type == EventType.FATIGUE_PREDICTED:
            return "advisory"
        if ev.event_type == EventType.DROWSINESS_WARNING:
            fatigue = ev.evidence.get("fatigue_index", 0)
            return "warning" if isinstance(fatigue, (int, float)) and fatigue >= c.fatigue_escalate_index else "advisory"
        if ev.severity != "critical":
            return "warning"
        closure = ev.evidence.get("closure_s", 0)
        if (ev.event_type == EventType.PROLONGED_EYE_CLOSURE and isinstance(closure, (int, float))
                and closure >= c.emergency_closure_s):
            return "emergency"
        # A critical alarm nobody responds to (no recovery, no acknowledge) -> emergency.
        if now - max(ev.start_t, self._last_ack_t) >= self.unresponsive_after:
            return "emergency"
        return "critical"

    def _update_level(self, ev: ActiveEvent, now: float, transitions: List[Transition]) -> None:
        lvl = self._event_level(ev, now)
        if lvl != ev.level:
            rose = LEVEL_RANK[lvl] > LEVEL_RANK.get(ev.level, -1) and ev.level != ""
            ev.level = lvl
            if rose and ev.condition_active:     # e.g. a silent advisory turned into a warning
                ev.alarm_sounding, ev.sound_t = True, now
            if LEVEL_RANK[lvl] > LEVEL_RANK.get(ev.peak_level, -1):
                ev.peak_level = lvl
                if lvl == "emergency":
                    transitions.append(Transition("emergency", ev))
                    ev.alarm_sounding = True

    def _advisory_rhythm(self, ev: ActiveEvent, now: float) -> None:
        """Alert-fatigue control: an advisory chimes once, then stays on screen only,
        and may chime again after advisory_repeat_s. Higher levels are unaffected."""
        if ev.level != "advisory":
            ev.next_sound_t = None
            return
        if ev.alarm_sounding and now - ev.sound_t >= self.cfg.advisory_sound_s:
            ev.alarm_sounding = False
            ev.next_sound_t = now + self.cfg.advisory_repeat_s
        elif not ev.alarm_sounding and ev.next_sound_t is not None and now >= ev.next_sound_t:
            ev.alarm_sounding, ev.sound_t, ev.next_sound_t = True, now, None

    def _maybe_sound(self, ev: ActiveEvent, now: float, force: bool = False) -> None:
        last = self._last_alarm_t.get(ev.event_type)
        if ev.severity == "critical":
            force = True                     # never let a cooldown silence eyes-closed alarms
        if force or last is None or now - last >= self.cfg.cooldown_s:
            ev.alarm_sounding = True
            ev.sound_t = now
            self._last_alarm_t[ev.event_type] = now

    # --------------------------------------------------------- operator
    def acknowledge(self, now: float) -> None:
        """The driver responded: mute non-emergency alarms and reset the unresponsive timer."""
        self._muted_until = now + self.cfg.ack_silence_s
        self._last_ack_t = now
        self._ack_level = self.top_level(now) or "critical"

    def muted(self, now: float) -> bool:
        return now < self._muted_until

    # ----------------------------------------------------------- status
    def current(self, now: float) -> Optional[ActiveEvent]:
        for etype in PRIORITY:
            ev = self.open_events.get(etype)
            if ev is not None and ev.condition_active:
                return ev
        return None

    def alarm_level(self, now: float) -> Optional[str]:
        """Most urgent alert level that should currently sound, or None.

        Acknowledge mutes the level the driver responded to (and anything below
        it); an escalation *after* the acknowledgement breaks through the mute."""
        levels = [ev.level for ev in self.open_events.values() if ev.alarm_sounding and ev.condition_active]
        if not levels:
            return None
        top = max(levels, key=lambda lv: LEVEL_RANK[lv])
        if self.muted(now) and LEVEL_RANK[top] <= LEVEL_RANK.get(self._ack_level or "critical", 3):
            return None
        return top

    def top_level(self, now: float) -> Optional[str]:
        """Most urgent level among active conditions, sounding or not (drives the UI)."""
        levels = [ev.level for ev in self.open_events.values() if ev.condition_active]
        return max(levels, key=lambda lv: LEVEL_RANK[lv]) if levels else None

    def intensity(self, now: float) -> float:
        """0.35 -> 1.0 ramp while the same alarm level keeps sounding."""
        lvl = self.alarm_level(now)
        if lvl != self._top_level:
            self._top_level, self._top_since = lvl, now
        if lvl is None:
            return 0.0
        if lvl == "emergency":
            return 1.0
        ramp = max(0.1, self.cfg.ramp_s)
        return round(min(1.0, 0.35 + 0.65 * (now - self._top_since) / ramp), 2)

    def snapshot(self, now: float) -> dict:
        cur = self.current(now)
        return {
            "alarm_level": self.alarm_level(now),
            "level": self.top_level(now),
            "intensity": self.intensity(now),
            "fast_escalation": self.fast,
            "fast_reason": self.fast_reason,
            "muted": self.muted(now),
            "muted_for_s": round(max(0.0, self._muted_until - now), 1) if self.muted(now) else 0.0,
            "current": cur.to_dict(now) if cur else None,
            "active": [self.open_events[e].to_dict(now) for e in PRIORITY if e in self.open_events],
        }


class AudioAlarm:
    """Optional beeping on the machine running Python (background thread).

    Uses only tools that ship with the OS: `afplay` on macOS, `winsound` on
    Windows, `paplay`/`aplay` or the terminal bell on Linux.
    """

    def __init__(self):
        self._level: Optional[str] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._system = platform.system()

    def set_level(self, level: Optional[str]) -> None:
        self._level = level
        if level and (self._thread is None or not self._thread.is_alive()):
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="audio-alarm", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set() and self._level:
            try:
                self._beep(self._level)
            except Exception as exc:  # audio must never crash the monitor
                log.warning("Audio alarm failed: %s", exc)
                return
            self._stop.wait({"emergency": 0.05, "critical": 0.15, "warning": 0.6,
                             "system": 2.0, "advisory": 5.0}.get(self._level or "", 1.0))

    def _beep(self, level: str) -> None:
        if self._system == "Windows":
            import winsound  # type: ignore
            freq = {"emergency": 2200, "critical": 1800, "warning": 1000, "system": 500, "advisory": 700}
            winsound.Beep(freq.get(level, 1000), 250)
        elif self._system == "Darwin" and shutil.which("afplay"):
            sound = ("/System/Library/Sounds/Sosumi.aiff" if level in ("critical", "emergency")
                     else "/System/Library/Sounds/Ping.aiff")
            subprocess.run(["afplay", sound], check=False, timeout=3)
        else:
            print("\a", end="", flush=True)
            self._stop.wait(0.25)

    def stop(self) -> None:
        self._level = None
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
