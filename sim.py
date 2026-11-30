"""
sim.py - Testing & Simulation Lab.

Runs scripted driving scenarios through the REAL monitoring pipeline (adaptive
eyes, drowsiness, prediction, alerts, recovery, responses, emergency
workflow, black box). Only three things are simulated, and the dashboard
always labels the session "SIMULATION":

    SyntheticCamera   draws frames (no webcam) and advances a simulated clock,
                      optionally faster than real time
    ScriptedFace      returns face measurements built from known geometry
                      (eye openness, head angles, mouth) instead of MediaPipe
    ScriptedPhone     reports a phone in view during scripted phases

Scenarios can also script the driver's *actions* (e.g. pressing "I'm alert"),
and declare the events they expect. After a run, `evaluate()` compares
expected with recorded events - a quick regression check for the decision
logic. Lab sessions are stored with `simulated = 1`, never alert real
contacts and never update driver profiles.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

import cv2
import numpy as np

from distraction import MODEL_POINTS, POSE_LANDMARKS, PhoneDetection, camera_matrix, euler_to_rotation
from face_landmarks import measure_face

W, H = 640, 480
OPEN_EAR, CLOSED_EAR = 0.29, 0.05


# ------------------------------------------------------------ synthetic face
def make_landmarks(ear: float = 0.30, mar: float = 0.05, yaw: float = 0.0, pitch: float = 0.0,
                   roll: float = 0.0, eye_width: float = 30.0) -> np.ndarray:
    """478 synthetic landmarks whose EAR, MAR and head pose are known exactly."""
    lm = np.zeros((478, 2), dtype=np.float64)
    R = euler_to_rotation(yaw, pitch, roll)
    rvec, _ = cv2.Rodrigues(R)
    pts, _ = cv2.projectPoints(MODEL_POINTS, rvec, np.array([[0.0], [0.0], [2500.0]]),
                               camera_matrix(W, H), np.zeros((4, 1)))
    lm[list(POSE_LANDMARKS)] = pts.reshape(-1, 2)
    half = ear * eye_width / 2.0
    p1 = lm[33]                                   # right eye (image left)
    lm[133] = p1 + (eye_width, 0)
    lm[160] = p1 + (eye_width / 3, -half)
    lm[158] = p1 + (2 * eye_width / 3, -half)
    lm[144] = p1 + (eye_width / 3, half)
    lm[153] = p1 + (2 * eye_width / 3, half)
    q4 = lm[263]                                  # left eye (image right)
    q1 = q4 - (eye_width, 0)
    lm[362] = q1
    lm[385] = q1 + (eye_width / 3, -half)
    lm[387] = q1 + (2 * eye_width / 3, -half)
    lm[380] = q1 + (eye_width / 3, half)
    lm[373] = q1 + (2 * eye_width / 3, half)
    c1, c2 = lm[61], lm[291]                      # mouth
    width = float(np.linalg.norm(c2 - c1))
    mid = (c1 + c2) / 2
    for (a, b), dx in zip(((82, 87), (13, 14), (312, 317)), (-0.2, 0.0, 0.2)):
        x = mid + (dx * width, 0)
        lm[a] = x - (0, mar * width / 2)
        lm[b] = x + (0, mar * width / 2)
    return lm


def make_measurement(**kw):
    return measure_face(make_landmarks(**kw), (W, H))


class ScriptedFace:
    """Face 'detector' driven by a script: f(t_seconds) -> make_landmarks kwargs, or None (no face)."""

    def __init__(self, script: Callable[[float], Optional[dict]]):
        self.script = script

    def detect(self, frame, timestamp_ms):
        spec = self.script(timestamp_ms / 1000.0)
        return None if spec is None else make_measurement(**spec)

    def close(self):
        pass


class NoPhone:
    available = False
    unavailable_reason = "simulation"

    def detect(self, frame):
        return None

    def close(self):
        pass


class ScriptedPhone:
    available = True
    unavailable_reason = ""

    def __init__(self, clock: Callable[[], float], phases: List[Tuple[float, float]]):
        self.clock, self.phases = clock, phases

    def detect(self, frame):
        t = self.clock()
        if any(a <= t < b for a, b in self.phases):
            return PhoneDetection(0.82, (420, 260, 90, 150))
        return None

    def close(self):
        pass


# ---------------------------------------------------------------- scenarios
@dataclass
class Phase:
    seconds: float
    label: str
    blink_period: float = 4.0
    blink_s: Tuple[float, float] = (0.15, 0.15)   # blink duration at start / end of the phase (ramps)
    eyes_closed: bool = False
    yaw: float = 0.0
    pitch: float = 0.0
    yawn_every: float = 0.0                       # seconds between yawns (0 = none)
    face: bool = True
    phone: bool = False


@dataclass
class Scenario:
    key: str
    title: str
    tests: str
    phases: List[Phase]
    expect: Dict[str, bool]                       # event type -> must (True) / must not (False) occur
    actions: List[Tuple[float, str]] = field(default_factory=list)   # (time, "ack")
    speed: float = 1.0
    expect_emergency: Optional[bool] = None

    @property
    def duration(self) -> float:
        return sum(p.seconds for p in self.phases)

    def phase_at(self, t: float) -> Tuple[Phase, float, int]:
        acc = 0.0
        for i, p in enumerate(self.phases):
            if t < acc + p.seconds:
                return p, t - acc, i
            acc += p.seconds
        return self.phases[-1], self.phases[-1].seconds, len(self.phases) - 1

    def face_spec(self, t: float) -> Optional[dict]:
        p, lt, _ = self.phase_at(t)
        if not p.face:
            return None
        if p.eyes_closed:
            ear = CLOSED_EAR
        else:
            frac = lt / max(p.seconds, 1e-6)
            blink = p.blink_s[0] + (p.blink_s[1] - p.blink_s[0]) * frac
            ear = CLOSED_EAR if p.blink_period and (t % p.blink_period) < blink else OPEN_EAR
        mar = 0.05
        if p.yawn_every and (lt % p.yawn_every) < 2.2:
            mar = 0.85
        return {"ear": ear, "yaw": p.yaw + 1.5 * np.sin(t / 3.0), "pitch": p.pitch, "mar": mar}

    def phone_phases(self) -> List[Tuple[float, float]]:
        out, acc = [], 0.0
        for p in self.phases:
            if p.phone:
                out.append((acc, acc + p.seconds))
            acc += p.seconds
        return out

    def summary(self) -> dict:
        acc, phases = 0.0, []
        for p in self.phases:
            phases.append({"start": acc, "end": acc + p.seconds, "label": p.label})
            acc += p.seconds
        return {"key": self.key, "title": self.title, "tests": self.tests, "duration_s": self.duration,
                "speed": self.speed, "phases": phases, "expect": self.expect,
                "actions": [{"t": t, "action": a} for t, a in self.actions]}


SCENARIOS: Dict[str, Scenario] = {s.key: s for s in [
    Scenario("alert", "Alert driver", "No false alarms during normal driving with natural blinks and small head movements.",
             [Phase(60, "Normal driving")],
             expect={"PROLONGED_EYE_CLOSURE": False, "LOOKING_AWAY": False, "DROWSINESS_WARNING": False,
                     "FATIGUE_PREDICTED": False}),
    Scenario("distracted", "Distracted driver", "Brief mirror glances are ignored; a long look away and a phone are flagged.",
             [Phase(12, "Normal"), Phase(1.2, "Mirror glance", yaw=40), Phase(8, "Normal"),
              Phase(7, "Looking away", yaw=45), Phase(8, "Normal"), Phase(10, "Phone in view", phone=True),
              Phase(10, "Normal")],
             expect={"LOOKING_AWAY": True, "PHONE_DETECTED": True, "PROLONGED_EYE_CLOSURE": False}),
    Scenario("drowsy", "Gradual drowsiness", "Blinks slowly lengthen and yawns appear: the fatigue trend should warn "
             "before the classic drowsiness thresholds (runs at 4x).",
             [Phase(150, "Normal (learning baseline)"),
              Phase(240, "Fatigue building", blink_s=(0.15, 0.45), yawn_every=60),
              Phase(60, "Drowsy", blink_period=3.0, blink_s=(0.6, 0.8), yawn_every=25)],
             expect={"FATIGUE_PREDICTED": True, "DROWSINESS_WARNING": True}, speed=4.0),
    Scenario("microsleep", "Microsleep → emergency", "Eyes close for 7 s: critical alarm, then the emergency countdown "
             "(rehearsal - nobody is contacted). The scripted driver does not respond.",
             [Phase(15, "Normal"), Phase(7, "Eyes closed", eyes_closed=True), Phase(25, "Awake again")],
             expect={"PROLONGED_EYE_CLOSURE": True}, expect_emergency=True),
    Scenario("responsive", "Responsive driver", "Eyes close for 3 s and the driver presses \"I'm alert\" after 2 s; "
             "recovery then needs a minute of normal driving.",
             [Phase(15, "Normal"), Phase(3, "Eyes closed", eyes_closed=True), Phase(70, "Recovering")],
             expect={"PROLONGED_EYE_CLOSURE": True}, actions=[(17.6, "ack")], expect_emergency=False),
    Scenario("ignoring", "Ignoring warnings", "Repeated long distractions without response: alerts escalate, then "
             "escalate faster for this driver.",
             [Phase(10, "Normal"), Phase(14, "Looking away", yaw=45), Phase(6, "Normal"),
              Phase(14, "Looking away", yaw=-45), Phase(6, "Normal"), Phase(10, "Looking away", yaw=45),
              Phase(10, "Normal")],
             expect={"LOOKING_AWAY": True}),
    Scenario("camera_view", "Face leaves the view", "The driver leaves the camera view for 6 s, then returns.",
             [Phase(12, "Normal"), Phase(6, "Out of view", face=False), Phase(12, "Normal")],
             expect={"FACE_NOT_VISIBLE": True, "PROLONGED_EYE_CLOSURE": False}),
]}


class SyntheticCamera:
    """Drop-in for camera.Camera. Behaves like a video file (deterministic media
    clock, ends at the scenario end), so the emergency workflow runs as a
    rehearsal and never notifies anyone."""

    is_file = True
    max_failed_reads = 30

    def __init__(self, scenario: Scenario, fps: float = 15.0, speed: float = 1.0):
        self.scenario, self.fps, self.speed = scenario, fps, max(0.25, speed)
        self.frame_index = 0
        self.ended = self.lost = False
        self._next = 0.0

    @property
    def media_time_s(self) -> float:
        return self.frame_index / self.fps

    def open(self):
        self._next = time.monotonic()
        return self

    def reopen(self):
        return True

    def read(self):
        if self.media_time_s >= self.scenario.duration:
            self.ended = True
            return False, None
        wait = self._next - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._next = max(self._next + 1.0 / (self.fps * self.speed), time.monotonic() - 0.5)
        self.frame_index += 1
        return True, self._draw()

    def _draw(self) -> np.ndarray:
        t = self.media_time_s
        phase, lt, i = self.scenario.phase_at(t)
        img = np.full((H, W, 3), (46, 38, 32), np.uint8)
        cv2.rectangle(img, (0, H - 60), (W, H), (30, 24, 20), -1)
        if phase.face:
            cx = int(W / 2 - 3 * phase.yaw)
            cv2.ellipse(img, (cx, 220), (110, 140), 0, 0, 360, (112, 128, 150), -1)
        cv2.putText(img, "SIMULATION", (W - 190, H - 22), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (90, 200, 250), 2, cv2.LINE_AA)
        cv2.putText(img, f"{self.scenario.title}  |  {phase.label}", (16, H - 34), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                    (230, 230, 230), 1, cv2.LINE_AA)
        cv2.putText(img, f"t = {t:5.1f} s of {self.scenario.duration:.0f} s   ({self.speed:g}x)", (16, H - 12),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, (170, 170, 170), 1, cv2.LINE_AA)
        return img

    def release(self):
        pass


def evaluate(scenario: Scenario, events: List[dict], emergency_log: List[dict]) -> List[dict]:
    """Expected vs. observed for a finished lab run."""
    seen = {e["event_type"] for e in events}
    checks = []
    for etype, must in scenario.expect.items():
        ok = (etype in seen) == must
        checks.append({"check": f"{etype.replace('_', ' ').lower()} {'detected' if must else 'not raised'}",
                       "passed": ok, "observed": "detected" if etype in seen else "not raised"})
    if scenario.expect_emergency is not None:
        started = any(g["stage"] == "countdown" for g in emergency_log)
        checks.append({"check": "emergency countdown " + ("started" if scenario.expect_emergency else "not started"),
                       "passed": started == scenario.expect_emergency,
                       "observed": "started" if started else "not started"})
        if scenario.expect_emergency:
            sent = any(g["stage"] in ("notify", "sos") for g in emergency_log)
            checks.append({"check": "no real alert sent (rehearsal)", "passed": not sent,
                           "observed": "sent" if sent else "nothing sent"})
    return checks
