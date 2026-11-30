"""
engine.py - The processing pipeline that ties every module together.

    camera.py ─frame─► lighting check (+ CLAHE in low light)
                         └─► face_landmarks.py ─landmarks/EAR/blink─┐
                                  └─► distraction (head pose) ──────┤
                                  adaptive.py (per-driver eye model)◄┘─► drowsiness.py ─┐
               └──every Nth frame──► distraction (phone detector) ──────────────────────┤
                                                                                         ▼
     incidents.py (snapshots) ◄─ logger.py (SQLite) ◄── events ── alerts.py (levels) ── risk.py
                                                                  └─► emergency.py ─► notifiers / vehicle
     dashboard.py (web API) ◄── status JSON + annotated JPEG

`process_frame()` is a pure "one frame in, decisions out" step that is used
by the live loop, by the headless OpenCV mode in main.py and by the offline
evaluation script, so all three behave identically.

The live loop runs in a background thread so the web server stays responsive.
"""
from __future__ import annotations

import copy
import logging
import statistics
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

import cv2
import numpy as np

from adaptive import AdaptiveEyeModel, MouthBaseline, PoseBaselineLearner
from alerts import AlertManager, AudioAlarm, EventType, LEVEL_MESSAGES, MESSAGES, Transition
from camera import Camera, CameraUnavailableError, FPSCounter
from config import AppConfig
from distraction import (LookingAwayDetector, PhoneConfirmation, PhoneDetector, draw_phone,
                         estimate_head_pose)
from drowsiness import DrowsinessDetector
from emergency import ContactsStore, EmergencyManager
from face_landmarks import FaceLandmarkDetector, ModelLoadError, draw_face, enhance_low_light, frame_luma
from incidents import IncidentRecorder
from perf import PerfMonitor
from predict import FatiguePredictor
from profiles import ProfileStore
from recovery import RecoveryMonitor
from responses import ResponseTracker
from rest import RestAdvisor
from logger import EventLogger
from risk import LABELS, analyse_session, incident_risk, live_risk, risk_factors

log = logging.getLogger(__name__)

CALIBRATION_MIN_SAMPLES = 15


@dataclass
class Calibration:
    active: bool = False
    started_t: float = 0.0
    duration_s: float = 4.0
    ears: List[float] = field(default_factory=list)
    left: List[float] = field(default_factory=list)
    right: List[float] = field(default_factory=list)
    yaws: List[float] = field(default_factory=list)
    pitches: List[float] = field(default_factory=list)
    result: Optional[dict] = None
    message: str = ""


@dataclass
class FrameResult:
    annotated: np.ndarray
    transitions: List[Transition]
    status: dict


def cfg_enabled(section) -> bool:
    return bool(getattr(section, "enabled", True))


def placeholder_frame(text: str, sub: str = "", size=(640, 480)) -> np.ndarray:
    w, h = size
    img = np.full((h, w, 3), (24, 20, 18), np.uint8)
    for y in range(0, h, 24):
        cv2.line(img, (0, y), (w, y), (32, 28, 26), 1)
    cv2.putText(img, text, (30, h // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (200, 200, 200), 2, cv2.LINE_AA)
    if sub:
        cv2.putText(img, sub, (30, h // 2 + 32), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (150, 150, 150), 1, cv2.LINE_AA)
    return img


class MonitoringEngine:
    def __init__(self, cfg: AppConfig, logger: Optional[EventLogger] = None,
                 face_detector_factory: Optional[Callable[[], object]] = None,
                 phone_detector_factory: Optional[Callable[[], object]] = None,
                 camera_factory: Optional[Callable[[str], Camera]] = None,
                 contacts: Optional[ContactsStore] = None,
                 emergency: Optional[EmergencyManager] = None):
        self.cfg = cfg
        self.logger = logger
        self._face_factory = face_detector_factory or self._default_face_factory
        self._phone_factory = phone_detector_factory or (lambda: PhoneDetector(self.cfg.phone))
        self._camera_factory = camera_factory or self._default_camera_factory

        self.drowsiness = DrowsinessDetector(cfg.drowsiness, cfg.face.face_lost_grace_s)
        self.looking = LookingAwayDetector(cfg.distraction)
        self.phone_confirm = PhoneConfirmation(cfg.phone)
        self.alerts = AlertManager(cfg.alerts)
        self.audio = AudioAlarm()
        self.eyes = AdaptiveEyeModel(cfg.adaptive, cfg.drowsiness)
        self.pose_learner = PoseBaselineLearner()
        self.predictor = FatiguePredictor(cfg.prediction)
        self.mouth = MouthBaseline()
        self.profiles = ProfileStore(cfg.storage.profiles_file)
        self.profile: Optional[dict] = None
        self.responses = ResponseTracker(cfg.responses, logger)
        self.recovery = RecoveryMonitor(cfg.recovery, logger)
        self.rest = RestAdvisor()
        self.perf = PerfMonitor(cfg.camera.target_fps)
        self.incidents = IncidentRecorder(cfg.incidents, cfg.storage.incidents_dir, logger)
        self.contacts = contacts or ContactsStore(cfg.storage.contacts_file)
        self.emergency = emergency or EmergencyManager(cfg.emergency, self.contacts, logger)
        self.last_finished_session: Optional[int] = None
        self.simulated = False
        self.simulation: Optional[dict] = None
        self._sim_saved = None
        self._kept_baseline = None
        self._start_lock = threading.Lock()

        self.face_detector = None
        self.face_model_error = ""
        self.phone_detector = None
        self.load_models()

        self._lock = threading.RLock()
        self._cond = threading.Condition()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._jpeg: bytes = self._encode(placeholder_frame("No active session", "Press Start to begin monitoring"))
        self._jpeg_t = 0.0
        self._session_active = False
        self.version = 0                 # bumps whenever status changes (for server-sent events)
        self.event_version = 0           # bumps whenever an event starts/ends
        self._reset_session_state()
        self._status: dict = self._build_status(0.0)

    # ------------------------------------------------------------ factories
    def _default_face_factory(self):
        f = self.cfg.face
        return FaceLandmarkDetector(f.model_path, f.min_detection_confidence,
                                    f.min_presence_confidence, f.min_tracking_confidence)

    def _default_camera_factory(self, source: str) -> Camera:
        c = self.cfg.camera
        return Camera(source, c.width, c.height, c.max_failed_reads, c.realtime_video)

    def load_models(self) -> None:
        """(Re)load the models. Missing models are reported, never faked."""
        if self.face_detector is not None and hasattr(self.face_detector, "close"):
            self.face_detector.close()
        try:
            self.face_detector = self._face_factory()
            self.face_model_error = ""
        except ModelLoadError as exc:
            self.face_detector = None
            self.face_model_error = str(exc)
            log.error("%s", exc)
        if self.phone_detector is not None and hasattr(self.phone_detector, "close"):
            self.phone_detector.close()
        self.phone_detector = self._phone_factory()
        if hasattr(self, "_cond"):           # already initialised -> refresh the dashboard
            self._publish_status()

    # ------------------------------------------------------- session state
    def _reset_session_state(self) -> None:
        self.session_id: Optional[int] = None
        self.driver_label = ""
        self.source = ""
        self.camera: Optional[Camera] = None
        self.camera_status = "stopped"
        self.camera_message = ""
        self.started_wall = 0.0
        self._t0: Optional[float] = None
        self.frames = 0
        self.fps = FPSCounter()
        self._fps_samples: List[float] = []
        self._last_face_t: Optional[float] = None
        self._face_missing_since: Optional[float] = None
        self._last_measure = None
        self._last_phone_det = None
        self._phone_ran_frames = 0
        self._last_metric_t = -1e9
        self._last_reconnect = 0.0
        self.calibration = Calibration(duration_s=4.0)
        self.baseline: Optional[dict] = None
        self.last_t = 0.0
        self.luma = (0.0, 0.0)
        self.enhanced = False
        self.eye_signal = None
        self.pose_source = "default"
        self.risk = {"score": 0.0, "level": "idle", "safety_score": None, "factors": []}
        self.eyes.reset()
        self.pose_learner.reset()
        self.predictor.reset()
        self.mouth.reset()
        self.eyes.set_prior(None)
        self._live = None
        self._on_frame = None
        self.drowsiness.reset()
        self.looking.reset()
        self.phone_confirm.reset()
        self.alerts.reset()

    @property
    def running(self) -> bool:
        return self._session_active

    def start_session(self, source: Optional[str] = None, driver_label: str = "",
                      background: bool = True,
                      on_frame: Optional[Callable[[np.ndarray, dict], None]] = None,
                      camera=None, simulated: bool = False) -> dict:
        """Open the source and start monitoring.

        background=True  -> run in a worker thread (web dashboard).
        background=False -> run in the calling thread until stopped (OpenCV window
                            mode; macOS requires GUI calls on the main thread).
        `on_frame(annotated, status)` is called for every processed frame.
        """
        if not self._start_lock.acquire(blocking=False):
            raise RuntimeError("A session is already starting")
        try:
            info = self._prepare_session(source, driver_label, on_frame, camera, simulated)
            if background:
                t = threading.Thread(target=self._loop, name="monitor-loop", daemon=True)
                t.start()
                self._thread = t        # publish only a started thread, so stop_session can always join it
        finally:
            self._start_lock.release()
        if not background:
            self._loop()
        return info

    def _prepare_session(self, source, driver_label, on_frame, camera=None, simulated=False) -> dict:
        if self.running:
            raise RuntimeError("A session is already running")
        source = str(source if source not in (None, "") else self.cfg.camera.source)
        camera = camera or self._camera_factory(source)
        camera.open()                                   # raises CameraUnavailableError
        baseline = self.baseline                        # keep calibration across sessions
        self._reset_session_state()
        self._kept_baseline = baseline if simulated else None   # a Lab run must not use or lose it
        if baseline and not simulated:
            self._apply_baseline(baseline)
        self.simulated = simulated
        if not simulated:                               # lab runs never touch real driver profiles
            self._apply_profile(driver_label.strip()[:60] or "Driver")
        self.camera = camera
        self.source = source
        self.driver_label = driver_label.strip()[:60] or "Driver"
        self.camera_status = "ok"
        self.started_wall = time.time()
        if self.logger:
            self.session_id = self.logger.start_session(self.driver_label, source, self.cfg.to_dict(), baseline,
                                                        simulated=simulated)
        self._stop.clear()
        self._on_frame = on_frame
        self._session_active = True
        self.incidents.start_session()
        self.responses.reset(self.session_id)
        self.recovery.reset(self.session_id)
        self.rest.reset()
        self.perf.reset()
        self.emergency.start_session(self.session_id, self.driver_label, live=not camera.is_file)
        log.info("Session %s started (source=%s)", self.session_id, source)
        return {"session_id": self.session_id, "source": source}

    def start_simulation(self, key: str, speed: Optional[float] = None, background: bool = True,
                         fps: float = 15.0) -> dict:
        """Run a Lab scenario through the real pipeline (synthetic camera + scripted face)."""
        from sim import SCENARIOS, NoPhone, ScriptedFace, ScriptedPhone, SyntheticCamera
        sc = SCENARIOS.get(key)
        if sc is None:
            raise KeyError(key)
        if self.running:
            raise RuntimeError("A session is already running")
        speed = float(speed or sc.speed)
        cam = SyntheticCamera(sc, fps=fps, speed=speed)
        self._sim_saved = (self.face_detector, self.phone_detector, self.face_model_error)
        self.face_detector, self.face_model_error = ScriptedFace(sc.face_spec), ""
        phones = sc.phone_phases()
        self.phone_detector = ScriptedPhone(lambda: cam.media_time_s, phones) if phones else NoPhone()
        self.simulation = {"key": key, "title": sc.title, "speed": speed, "duration_s": sc.duration}
        actions = sorted(sc.actions)

        def scripted_driver(img, status):
            while actions and cam.media_time_s >= actions[0][0]:
                _, action = actions.pop(0)
                if action == "ack":
                    self.acknowledge("button")
        try:
            return self.start_session(f"lab:{key}", f"Lab: {sc.title}", background=background,
                                      on_frame=scripted_driver, camera=cam, simulated=True)
        except Exception:
            self.face_detector, self.phone_detector, self.face_model_error = self._sim_saved
            self._sim_saved, self.simulation = None, None
            raise

    def request_stop(self) -> None:
        self._stop.set()

    def stop_session(self) -> Optional[int]:
        # Wait for a session that is still starting, so a start and a stop arriving
        # together (double clicks, two tabs) cannot interleave.
        got_lock = self._start_lock.acquire(timeout=15)
        try:
            sid = self.session_id
            self._stop.set()
            t = self._thread
            if t is not None and t is not threading.current_thread():
                t.join(timeout=10)
            if self._thread is t:
                self._thread = None
            return sid
        finally:
            if got_lock:
                self._start_lock.release()

    def shutdown(self) -> None:
        self.stop_session()
        self.audio.stop()
        self.incidents.stop()
        if self.face_detector is not None and hasattr(self.face_detector, "close"):
            self.face_detector.close()
        if self.phone_detector is not None and hasattr(self.phone_detector, "close"):
            self.phone_detector.close()

    # --------------------------------------------------------- operator
    def acknowledge(self, via: str = "button") -> None:
        """Driver pressed "I'm alert" / "I'm OK" (or said it): mutes alarms and cancels an emergency countdown."""
        self.alerts.acknowledge(self.last_t)
        self.responses.acknowledge(self.last_t, via)
        self.emergency.cancel("driver (voice)" if via == "voice" else "driver")
        self._publish_status()

    def request_calibration(self, duration_s: float = 4.0) -> None:
        if not self.running:
            raise RuntimeError("Start a session before calibrating")
        if self.face_detector is None:
            raise RuntimeError("Calibration needs the face landmark model")
        self.calibration = Calibration(active=True, started_t=self.last_t, duration_s=duration_s)

    def clear_calibration(self) -> None:
        self.baseline = None
        self.drowsiness.set_baseline(None)
        self.looking.set_baseline(0.0, 0.0)
        self.eyes.clear_seed()
        self.pose_source = "default"
        self.calibration = Calibration()

    def _apply_profile(self, name: str) -> None:
        """Start from what was learned about this driver in earlier sessions."""
        p = self.profiles.get(name)
        self.profile = p
        if not p:
            return
        self.eyes.set_prior(p.get("eyes"))
        if p.get("pose") and self.baseline is None:
            self.looking.set_baseline(p["pose"].get("yaw", 0.0), p["pose"].get("pitch", 0.0))
            self.pose_source = "profile"
        if p.get("mouth") and p["mouth"].get("rest_p90"):
            self.mouth.prior = p["mouth"]["rest_p90"]
        self.predictor.set_baseline(p.get("blink"))
        log.info("Applied driver profile '%s' (%s sessions)", p.get("name"), p.get("sessions"))

    def _save_profile(self) -> None:
        pose = None
        if self.baseline:
            pose = {"yaw": self.baseline["yaw"], "pitch": self.baseline["pitch"]}
        elif self.pose_learner.ready:
            y, pch = self.pose_learner.baseline()
            pose = {"yaw": round(y, 2), "pitch": round(pch, 2)}
        mouth = None
        if len(self.mouth._v) >= self.mouth.min_samples:
            mouth = {"rest_p90": round(self.mouth.rest_p90(), 4)}
        try:
            self.profile = self.profiles.update(self.driver_label, eyes=self.eyes.learned_levels(), pose=pose,
                                                mouth=mouth, blink=self.predictor.baseline,
                                                calibrated=self.baseline is not None) or self.profile
        except OSError as exc:
            log.warning("Could not save driver profile: %s", exc)

    def _apply_baseline(self, b: dict) -> None:
        self.baseline = b
        self.drowsiness.set_baseline(b.get("open_ear"))
        self.looking.set_baseline(b.get("yaw", 0.0), b.get("pitch", 0.0))
        self.pose_source = "calibrated"
        if b.get("open_ear_left") and b.get("open_ear_right"):
            self.eyes.seed(b["open_ear_left"], b["open_ear_right"])
        elif b.get("open_ear"):
            self.eyes.seed(b["open_ear"], b["open_ear"])

    # ------------------------------------------------------------- loop
    def _loop(self) -> None:
        status = "completed"
        notes = ""
        cam = self.camera
        try:
            while not self._stop.is_set():
                r0 = time.perf_counter()
                ok, frame = cam.read()
                self.perf.stage("read", time.perf_counter() - r0)
                if not ok and not cam.ended:
                    self.perf.failed_reads += 1
                now_mono = time.monotonic()
                if cam.is_file:
                    t = cam.media_time_s
                    wall = self.started_wall + t
                else:
                    t = now_mono
                    wall = time.time()
                if ok:
                    if self.camera_status != "ok":
                        log.info("Camera recovered")
                    self.camera_status, self.camera_message = "ok", ""
                    result = self.process_frame(frame, t, wall)
                    self._publish(result.annotated)
                    if self._on_frame is not None:
                        self._on_frame(result.annotated, result.status)
                    continue
                if cam.ended:
                    self.camera_status, self.camera_message = "ended", "End of video file"
                    notes = "video source ended"
                    break
                if cam.lost:
                    self._handle_camera_lost(cam, t, wall)
                else:
                    time.sleep(0.01)
        except Exception as exc:  # keep the server alive whatever happens
            log.exception("Monitoring loop crashed")
            status, notes = "interrupted", f"error: {exc}"
            self.camera_message = str(exc)
        finally:
            self._finalize(status, notes)

    def _handle_camera_lost(self, cam: Camera, t: float, wall: float) -> None:
        self.camera_status = "lost"
        self.camera_message = "Camera stopped delivering frames - retrying"
        # When the camera is gone, time still passes: use the wall clock.
        t = time.monotonic() if not cam.is_file else t
        self.last_t = t
        trans = self.alerts.update(t, wall, {EventType.CAMERA_UNAVAILABLE: {"failed_reads": cam.max_failed_reads}})
        self._log_transitions(trans)
        self.audio.set_level(self.alerts.alarm_level(t) if self.cfg.alerts.server_audio else None)
        ph = placeholder_frame("Camera unavailable", "Trying to reconnect...")
        self._publish(ph, t)
        if self._on_frame is not None:
            self._on_frame(ph, self.get_status())
        if time.monotonic() - self._last_reconnect >= self.cfg.camera.reconnect_interval_s:
            self._last_reconnect = time.monotonic()
            self.perf.reconnects += 1
            cam.reopen()
        self._stop.wait(0.2)

    def _finalize(self, status: str, notes: str) -> None:
        t = self.last_t
        self._log_transitions(self.alerts.close_all(t))
        self.responses.close(t)
        self.audio.set_level(None)
        if self.camera is not None:
            self.camera.release()
        self.incidents.finish_clips()
        self.incidents.flush()
        if self.frames > 0 and self.face_detector is not None and not self.simulated:
            self._save_profile()
        if self.logger and self.session_id is not None:
            avg = statistics.fmean(self._fps_samples) if self._fps_samples else 0.0
            self.logger.end_session(self.session_id, self.frames, avg, status, notes)
            try:
                summary = self.logger.session_summary(self.session_id)
                if summary:
                    a = analyse_session(summary, self.logger.recent_events(self.session_id, 100000),
                                        self.logger.metrics_for(self.session_id, max_points=None))
                    self.logger.set_session_risk(self.session_id, a["score"], a["level"])
            except Exception:                  # analysis must never break shutdown
                log.exception("Session analysis failed")
            self.last_finished_session = self.session_id
            if self.cfg.privacy.retention_days:
                from privacy import apply_retention
                threading.Thread(target=apply_retention, args=(self, self.cfg.privacy.retention_days),
                                 name="retention", daemon=True).start()
        if self.camera_status not in ("ended",):
            self.camera_status = "stopped"
        log.info("Session %s finished (%s)", self.session_id, status)
        last = self._status
        self._jpeg = self._encode(placeholder_frame(
            "Session finished" if status == "completed" else "Session interrupted",
            notes or "Start a new session from the dashboard"))
        self._session_active = False
        if self._sim_saved is not None:                  # put the real models back after a Lab run
            self.face_detector, self.phone_detector, self.face_model_error = self._sim_saved
            self._sim_saved = None
            self.baseline = self._kept_baseline
        self._publish_status(final=True, prev=last)

    # ------------------------------------------------------ per frame
    def process_frame(self, frame: np.ndarray, t: float, wall: Optional[float] = None) -> FrameResult:
        cfg = self.cfg
        wall = time.time() if wall is None else wall
        if self._t0 is None:
            self._t0 = t
        self.last_t = t
        self.frames += 1
        fps = self.fps.tick()
        if fps > 0:
            self._fps_samples.append(fps)
            if len(self._fps_samples) > 5000:
                self._fps_samples = self._fps_samples[-2500:]
        h, w = frame.shape[:2]
        p0 = mark = time.perf_counter()

        def lap(name):
            nonlocal mark
            now_ = time.perf_counter()
            self.perf.stage(name, now_ - mark)
            mark = now_

        # 1. lighting + face landmarks ----------------------------------------
        self.luma = frame_luma(frame)
        det_frame = frame
        self.enhanced = False
        if cfg.adaptive.low_light_enhance and (self.luma[0] < cfg.adaptive.low_light_luma or self.luma[1] < 22):
            det_frame = enhance_low_light(frame, self.luma[0])
            self.enhanced = True
        measure = None
        if self.face_detector is not None:
            measure = self.face_detector.detect(det_frame, int(t * 1000))
        self._last_measure = measure
        if measure is not None:
            self._last_face_t = t
            self._face_missing_since = None
        elif self._face_missing_since is None:
            self._face_missing_since = t
        missing_s = (t - self._face_missing_since) if self._face_missing_since is not None else 0.0

        lap("face")

        # 2. head pose / looking away (needed first: eye openness is pose-compensated)
        pose = estimate_head_pose(measure.landmarks_px, (w, h)) if measure is not None else None
        if measure is None and missing_s >= cfg.face.face_lost_grace_s:
            self.looking.reset()
        if (pose is not None and pose.reprojection_error <= cfg.distraction.max_reprojection_error_px
                and cfg.adaptive.auto_pose_baseline and self.baseline is None):
            # Not calibrated: learn this camera's "forward" pose from the rolling median.
            self.pose_learner.add(t, pose.yaw, pose.pitch)
            if self.pose_learner.ready:
                self.looking.set_baseline(*self.pose_learner.baseline())
                self.pose_source = "learned"
        dist = self.looking.update(t, pose)
        lap("pose")

        # 3. adaptive eye state + drowsiness ----------------------------------
        if measure is not None:
            self.mouth.add(t, measure.mar, self.drowsiness.state.yawning)
            self.drowsiness.mar_threshold = self.mouth.threshold(cfg.drowsiness.mar_yawn)
        if measure is not None and cfg.adaptive.enabled:
            sig = self.eyes.update(t, measure, dist.yaw if dist.pose_reliable else None,
                                   dist.pitch if dist.pose_reliable else None, self.luma[0])
            self.eye_signal = sig
            drowsy = self.drowsiness.update(t, sig.openness, measure.mar,
                                            thresholds=(sig.closed_threshold, sig.open_threshold))
        else:
            if measure is None:
                self.eye_signal = None
            drowsy = self.drowsiness.update(t, measure.ear if measure else None, measure.mar if measure else None)

        # 3b. fatigue trend (personal baseline + slope; computed once per second).
        # While detection reliability is low the baseline must not learn from bad frames.
        self.perf.observe(t, measure, self.eye_signal.confidence if (measure and self.eye_signal) else None,
                          pose.reprojection_error if pose is not None else None)
        if cfg.prediction.enabled:
            self.predictor.observe_frame(t, dist.pitch if dist.pose_reliable else None)
            trend = self.predictor.update(t, drowsy, measure is not None and not self.perf.degraded)
        else:
            trend = None

        lap("eyes")

        # 4. phone (every Nth frame, independent of head pose) ----------------
        ran = False
        det = None
        if self.phone_detector is not None and getattr(self.phone_detector, "available", False):
            self._phone_ran_frames += 1
            if self._phone_ran_frames >= max(1, cfg.phone.detect_every_n_frames):
                self._phone_ran_frames = 0
                ran = True
                det = self.phone_detector.detect(frame)
                self._last_phone_det = det
            else:
                det = self._last_phone_det
        phone_active, phone_score, phone_hits = self.phone_confirm.update(t, ran, det if ran else None)

        lap("phone")

        # 5. calibration --------------------------------------------------------
        self._update_calibration(t, measure, pose)

        # 6. conditions -> alerts ----------------------------------------------
        conditions: Dict[EventType, dict] = {}
        if drowsy.prolonged_closure:
            evidence = {"closure_s": round(drowsy.closure_duration, 2),
                        "ear": round(measure.ear, 3) if measure else 0.0,
                        "ear_threshold": round(self.eye_signal.ear_threshold, 3) if self.eye_signal
                        else drowsy.ear_closed_threshold}
            if self.eye_signal is not None:
                evidence["openness"] = round(self.eye_signal.openness, 3)
            conditions[EventType.PROLONGED_EYE_CLOSURE] = evidence
        if drowsy.drowsiness_warning:
            conditions[EventType.DROWSINESS_WARNING] = {
                "perclos": drowsy.perclos, "long_blinks": drowsy.long_blinks_in_window,
                "yawns": drowsy.yawns_in_window, "fatigue_index": drowsy.fatigue_index,
                "reasons": ",".join(drowsy.warning_reasons) or "recovering"}
        if dist.looking_away:
            evidence = {"abs_yaw_deg": abs(dist.yaw), "abs_pitch_deg": abs(dist.pitch)}
            if dist.direction != "forward":      # keep the turn direction, not the recovery pose
                evidence["direction"] = dist.direction
            conditions[EventType.LOOKING_AWAY] = evidence
        if phone_active:
            conditions[EventType.PHONE_DETECTED] = {"confidence": round(self.phone_confirm.peak_score, 3),
                                                    "hits": phone_hits}
        if trend is not None and trend.early_warning and not drowsy.drowsiness_warning:
            conditions[EventType.FATIGUE_PREDICTED] = {
                "trend_score": trend.score, "slope_per_min": trend.slope_per_min, "confidence": trend.confidence}
        if self.face_detector is not None and missing_s >= cfg.face.face_not_visible_alert_s:
            conditions[EventType.FACE_NOT_VISIBLE] = {"missing_s": round(missing_s, 1)}

        transitions = self.alerts.update(t, wall, conditions)
        self._log_transitions(transitions)
        level = self.alerts.alarm_level(t)
        self.audio.set_level(level if cfg.alerts.server_audio else None)

        attention = self._attention(measure is not None, missing_s, drowsy, dist, phone_active)
        top_level = self.alerts.top_level(t)
        factors = risk_factors(face_present=measure is not None, missing_s=missing_s, drowsy=drowsy, dist=dist,
                               phone=phone_active, trend=self.predictor.state if trend is not None else None,
                               has_face_model=self.face_detector is not None)
        rec = self.recovery.update(t, wall, self.alerts.open_events, measure is not None, drowsy, dist,
                                   trend if trend is not None else None)
        rec_pts = self.recovery.risk_points()
        if rec_pts >= 0.5:
            factors.append({"key": "recovering", "label": "Still recovering", "points": rec_pts,
                            "detail": f"{rec.progress_s:.0f} of {rec.required_s:.0f} s of normal behaviour after the "
                                      f"{rec.kind} episode"})
            factors.sort(key=lambda f: -f["points"])
        self.risk = live_risk(factors, top_level, True, recovering=rec.active)
        self.responses.update(t, self.alerts.open_events, self.risk["safety_score"])
        if any(tr.kind == "started" and tr.event.event_type == EventType.PROLONGED_EYE_CLOSURE for tr in transitions):
            self.rest.note_microsleep(t)
        self.rest.update(t, t - self._t0, wall, trend, drowsy.drowsiness_warning,
                         EventType.FATIGUE_PREDICTED in conditions, top_level == "emergency")
        ignored = self.responses.recent_ignored(t)
        self.alerts.set_fast_escalation(ignored >= cfg.alerts.ignored_for_fast,
                                        f"{ignored} alerts ignored in the last 10 minutes")

        # Emergency workflow: driven by the alert level; "attentive" lets a countdown auto-cancel.
        cur = self.alerts.current(t)
        reason = ""
        if cur is not None:
            reason = LABELS.get(cur.event_type.value, cur.event_type.value)
            if cur.event_type == EventType.PROLONGED_EYE_CLOSURE:
                reason += f" ({cur.evidence.get('closure_s', 0):.1f} s)"
        self.emergency.update(t, top_level, reason,
                              attentive=measure is not None and not drowsy.eyes_closed and not dist.looking_away,
                              wall=wall)

        # 7. metrics sample (1 Hz by default) ----------------------------------
        if self.logger and self.session_id is not None and t - self._last_metric_t >= cfg.storage.metrics_interval_s:
            self._last_metric_t = t
            self.logger.add_metric(self.session_id, wall, {
                "face_present": int(measure is not None),
                "ear": round(measure.ear, 4) if measure else None,
                "left_ear": round(measure.left_ear, 4) if measure else None,
                "right_ear": round(measure.right_ear, 4) if measure else None,
                "openness": round(self.eye_signal.openness, 4) if (measure and self.eye_signal) else None,
                "blink_score": (round((measure.blink_left + measure.blink_right) / 2, 4)
                                if measure and measure.blink_left is not None and measure.blink_right is not None
                                else None),
                "eyes_closed": int(drowsy.eyes_closed) if measure else None,
                "risk_score": self.risk["score"], "alert_level": top_level,
                "brightness": round(self.luma[0], 1),
                "reliability": (self.perf.summary.get("reliability") or {}).get("score"),
                "latency_ms": self.perf.summary.get("latency_ms"),
                "mar": round(measure.mar, 4) if measure else None,
                "yaw": dist.yaw if dist.pose_reliable else None,
                "pitch": dist.pitch if dist.pose_reliable else None,
                "perclos": drowsy.perclos, "fatigue_index": drowsy.fatigue_index,
                "attention": attention, "fps": round(fps, 1)})

        perf = self.perf.summarize(t, self.luma[0], self.luma[1], self.camera_status)
        lap("decide")

        # 8. overlay ------------------------------------------------------------
        annotated = frame.copy()
        if measure is not None:
            draw_face(annotated, measure, drowsy.eyes_closed)
        if det is not None:
            draw_phone(annotated, det, phone_active)
        self._draw_hud(annotated, fps, measure, dist)
        self.incidents.observe(wall, annotated)
        self._capture_incidents(transitions, annotated, frame, wall)
        lap("overlay")
        self.perf.frame_done(time.perf_counter() - p0)      # processing latency (camera wait excluded)

        self._live = {"measure": measure, "drowsy": drowsy, "dist": dist, "missing_s": missing_s,
                      "phone": (phone_active, phone_score, phone_hits), "attention": attention, "fps": fps}
        status = self._publish_status()
        return FrameResult(annotated, transitions, status)

    # ---------------------------------------------------------- helpers
    def _attention(self, face: bool, missing_s: float, drowsy, dist, phone: bool) -> Optional[float]:
        """Heuristic 0-100 'alertness index' for the dashboard (not a validated measure).

        None when it cannot be computed (no face model, or no face seen yet).
        """
        if self.face_detector is None:
            return None
        if not face:
            grace = self.cfg.face.face_lost_grace_s
            if missing_s >= grace:          # decays while the face stays out of view
                return round(max(0.0, 60.0 - 15.0 * (missing_s - grace)), 1)
            return self._live["attention"] if self._live else None
        score = 100.0 - 0.5 * drowsy.fatigue_index
        if drowsy.eyes_closed:
            score -= min(60.0, 40.0 * drowsy.closure_duration)
        if dist.looking_away:
            score -= 40.0
        elif dist.deviating:
            score -= 15.0
        if phone:
            score -= 25.0
        return round(max(0.0, min(100.0, score)), 1)

    def _capture_incidents(self, transitions: List[Transition], annotated, raw, wall: float) -> None:
        for tr in transitions:
            if tr.kind not in ("started", "escalated", "emergency"):
                continue
            ev = tr.event
            if ev.event_type == EventType.CAMERA_UNAVAILABLE:
                continue
            sev = "emergency" if tr.kind == "emergency" else ev.severity
            self.incidents.capture(self.session_id, ev.db_id, tr.kind, ev.event_type.value, sev,
                                   LABELS.get(ev.event_type.value, ev.event_type.value), wall, annotated, raw)
            if tr.kind in ("started", "emergency"):
                self.incidents.begin_clip(self.session_id, ev.db_id, tr.kind, ev.event_type.value, sev, wall)

    def _update_calibration(self, t, measure, pose) -> None:
        cal = self.calibration
        if not cal.active:
            return
        if measure is not None and pose is not None:
            cal.ears.append(measure.ear)
            cal.left.append(measure.left_ear)
            cal.right.append(measure.right_ear)
            cal.yaws.append(pose.yaw)
            cal.pitches.append(pose.pitch)
        if t - cal.started_t >= cal.duration_s:
            cal.active = False
            if len(cal.ears) < CALIBRATION_MIN_SAMPLES:
                cal.message = (f"Calibration failed: only {len(cal.ears)} usable frames. "
                               "Face the camera with eyes open in good light and try again.")
                return
            b = {"open_ear": round(statistics.median(cal.ears), 4),
                 "open_ear_left": round(statistics.median(cal.left), 4),
                 "open_ear_right": round(statistics.median(cal.right), 4),
                 "yaw": round(statistics.median(cal.yaws), 2),
                 "pitch": round(statistics.median(cal.pitches), 2),
                 "samples": len(cal.ears)}
            if b["open_ear"] < 0.10:
                cal.message = "Calibration rejected: eyes looked closed (EAR too low). Keep eyes open and retry."
                return
            spread = statistics.pstdev(cal.ears) if len(cal.ears) > 1 else 0.0
            if spread > 0.35 * b["open_ear"]:
                cal.message = ("Calibration rejected: eye openness varied too much (blinking or moving). "
                               "Hold still, look ahead and retry.")
                return
            self._apply_baseline(b)
            cal.result = b
            cal.message = "Calibrated"
            self.looking.reset()
            if self.logger and self.session_id is not None:
                self.logger.update_calibration(self.session_id, b)

    def _log_transitions(self, transitions: List[Transition]) -> None:
        if not transitions:
            return
        self.event_version += 1
        if not self.logger or self.session_id is None:
            return
        for tr in transitions:
            ev = tr.event
            if tr.kind == "started":
                ev.db_id = self.logger.open_event(self.session_id, ev.event_type.value, ev.severity,
                                                  ev.start_wall, ev.evidence)
            elif ev.db_id is not None and tr.kind in ("escalated", "emergency"):
                self.logger.update_event(ev.db_id, ev.severity, ev.evidence, ev.peak_level or None)
            elif ev.db_id is not None and tr.kind == "ended":
                r = incident_risk(ev.event_type.value, ev.duration, ev.evidence, ev.severity, ev.peak_level)
                self.logger.close_event(ev.db_id, tr.end_wall, ev.duration, ev.severity, ev.evidence,
                                        ev.peak_level or None, r["score"], r["level"])

    def _draw_hud(self, img, fps, measure, dist) -> None:
        h, w = img.shape[:2]
        top = img[0:26].copy()
        cv2.rectangle(top, (0, 0), (w, 26), (0, 0, 0), -1)
        img[0:26] = cv2.addWeighted(img[0:26], 0.35, top, 0.65, 0)
        txt = f"FPS {fps:4.1f}"
        if self.enhanced:
            txt += " | low-light boost"
        if measure is not None:
            sig = self.eye_signal
            txt += (f" | eyes {100 * sig.openness:3.0f}%" if sig is not None else f" | EAR {measure.ear:.3f}")
            txt += f" | MAR {measure.mar:.2f}"
            if dist.pose_reliable:
                txt += f" | yaw {dist.yaw:+.0f} pitch {dist.pitch:+.0f}"
        elif self.face_detector is None:
            txt += " | face model not loaded"
        else:
            txt += " | no face"
        cv2.putText(img, txt, (8, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
        cur = self.alerts.current(self.last_t)
        if cur is not None:
            color = (0, 0, 220) if cur.severity == "critical" else (0, 140, 255)
            cv2.rectangle(img, (0, 26), (w, 56), color, -1)
            cv2.putText(img, MESSAGES[cur.event_type], (10, 47), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                        (255, 255, 255), 2, cv2.LINE_AA)

    # --------------------------------------------------------- publishing
    def _encode(self, img: np.ndarray) -> bytes:
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, self.cfg.server.jpeg_quality])
        return buf.tobytes() if ok else b""

    def _publish(self, img: np.ndarray, t: Optional[float] = None) -> None:
        now = time.monotonic()
        if now - self._jpeg_t >= 1.0 / max(1, self.cfg.server.stream_fps):
            self._jpeg_t = now
            jpg = self._encode(img)
            with self._lock:
                self._jpeg = jpg
        if t is not None:
            self._publish_status()

    def _publish_status(self, final: bool = False, prev: Optional[dict] = None) -> dict:
        status = self._build_status(self.last_t, final)
        with self._lock:
            self._status = status
        with self._cond:
            self.version += 1
            self._cond.notify_all()
        return status

    def _build_status(self, t: float, final: bool = False) -> dict:
        live = getattr(self, "_live", None) if not final else None
        running = self.running and not final
        m = live["measure"] if live else None
        drowsy = live["drowsy"].to_dict() if live else self.drowsiness.state.to_dict()
        dist = live["dist"].to_dict() if live else self.looking.state.to_dict()
        p_active, p_score, p_hits = live["phone"] if live else (False, 0.0, 0)
        pd = self.phone_detector
        cal = self.calibration
        progress = 0.0
        if cal.active and cal.duration_s > 0:
            progress = min(1.0, max(0.0, (t - cal.started_t) / cal.duration_s))
        return {
            "running": running,
            "session_id": self.session_id,
            "driver": self.driver_label,
            "source": self.source,
            "source_type": ("file" if self.camera is not None and self.camera.is_file else "camera"),
            "started_at": self.started_wall or None,
            "elapsed_s": round(t - self._t0, 1) if (self._t0 is not None and running) else 0.0,
            "frames": self.frames,
            "fps": round(live["fps"], 1) if live else 0.0,
            "camera": {"status": self.camera_status, "message": self.camera_message},
            "models": {
                "face": {"available": self.face_detector is not None, "reason": self.face_model_error},
                "phone": {"available": bool(pd is not None and getattr(pd, "available", False)),
                          "reason": getattr(pd, "unavailable_reason", "") if pd is not None else "not loaded"},
            },
            "face": {
                "present": m is not None,
                "missing_s": round(live["missing_s"], 1) if live else 0.0,
                "ear": round(m.ear, 4) if m else None,
                "left_ear": round(m.left_ear, 4) if m else None,
                "right_ear": round(m.right_ear, 4) if m else None,
                "mar": round(m.mar, 4) if m else None,
                "blink_left": round(m.blink_left, 3) if m and m.blink_left is not None else None,
                "blink_right": round(m.blink_right, 3) if m and m.blink_right is not None else None,
            },
            "eyes": (self.eye_signal.to_dict() if (self.eye_signal is not None and m is not None and live)
                     else None),
            "lighting": {"luma": round(self.luma[0], 1), "contrast": round(self.luma[1], 1),
                         "enhanced": self.enhanced,
                         "label": ("very low" if self.luma[0] < 40 else "low" if self.luma[0] < 85
                                   else "harsh" if self.luma[0] > 205 else "good") if running else "-"},
            "pose_baseline": self.pose_source,
            "profile": ({"name": self.profile.get("name"), "sessions": self.profile.get("sessions", 0),
                         "calibrated": self.profile.get("calibrated", False)} if self.profile else None),
            "yawn_threshold": round(self.drowsiness.mar_threshold or self.cfg.drowsiness.mar_yawn, 3),
            "fatigue_trend": self.predictor.state.to_dict() if (running and cfg_enabled(self.cfg.prediction)) else None,
            "risk": self.risk if running else {"score": 0.0, "level": "idle", "safety_score": None, "factors": []},
            "emergency": self.emergency.status(),
            "responses": self.responses.stats() if running else None,
            "recovery": self.recovery.state.to_dict() if running else None,
            "rest": self.rest.advice.to_dict() if running else None,
            "perf": self.perf.summary if running else None,
            "incidents_captured": self.incidents._count if running else 0,
            "last_finished_session": self.last_finished_session,
            "simulation": ({**self.simulation, "progress": round(min(1.0, (t - (self._t0 or t)) / self.simulation["duration_s"]), 3)}
                           if (running and self.simulated and self.simulation) else None),
            "drowsiness": drowsy,
            "distraction": dist,
            "phone": {"active": p_active, "score": round(p_score, 3), "hits": p_hits,
                      "window": self.cfg.phone.window, "min_hits": self.cfg.phone.min_hits},
            "alerts": self.alerts.snapshot(t),
            "attention": live["attention"] if live else None,
            "calibration": {"active": cal.active, "progress": round(progress, 2), "message": cal.message,
                            "baseline": self.baseline},
            "db": {"healthy": self.logger.healthy if self.logger else False,
                   "error": self.logger.last_error if self.logger else "no database"},
            "event_version": self.event_version,
            "browser_audio": self.cfg.alerts.browser_audio,
            "server_time": time.time(),
        }

    # ---------------------------------------------------------- readers
    def get_status(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._status)

    def get_jpeg(self) -> bytes:
        with self._lock:
            return self._jpeg

    def wait_for_update(self, last_version: int, timeout: float = 1.0) -> int:
        with self._cond:
            if self.version == last_version:
                self._cond.wait(timeout)
            return self.version
