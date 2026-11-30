"""
config.py - All tunable thresholds and settings in one place.

Every detection threshold lives here so it can be tuned without touching the
detection code. Values can be overridden in three ways (later wins):

1. The defaults below.
2. A JSON file at ``data/settings.json`` (written by the dashboard's Settings tab).
3. Runtime updates through ``AppConfig.update_from_dict`` (used by the API).

Units: seconds for durations, degrees for angles, 0..1 for ratios/confidences.
"""
from __future__ import annotations

import json
import math
import logging
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Dict

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent
MODELS_DIR = PROJECT_ROOT / "models"
DATA_DIR = PROJECT_ROOT / "data"
WEB_DIR = PROJECT_ROOT / "web"
SETTINGS_FILE = DATA_DIR / "settings.json"


@dataclass
class CameraConfig:
    source: str = "0"               # "0" = first webcam, or a path to a video file
    width: int = 640
    height: int = 480
    target_fps: int = 30
    max_failed_reads: int = 30      # consecutive bad reads before the camera is declared lost
    reconnect_interval_s: float = 3.0
    realtime_video: bool = True     # pace video files at their native FPS


@dataclass
class FaceConfig:
    model_path: str = str(MODELS_DIR / "face_landmarker.task")
    min_detection_confidence: float = 0.5
    min_presence_confidence: float = 0.5
    min_tracking_confidence: float = 0.5
    face_lost_grace_s: float = 1.0          # brief dropouts shorter than this are ignored
    face_not_visible_alert_s: float = 3.0   # FACE_NOT_VISIBLE after this long without a face


@dataclass
class DrowsinessConfig:
    # Eye closure (hysteresis: closes below `ear_closed`, re-opens above `ear_open`)
    ear_closed: float = 0.20
    ear_open: float = 0.23
    # If calibrated, thresholds become baseline * ratio (overrides the absolute values)
    calibrated_closed_ratio: float = 0.70
    calibrated_open_ratio: float = 0.80
    blink_max_s: float = 0.50               # shorter = normal blink; longer (until prolonged) = long blink
    prolonged_closure_s: float = 1.50       # PROLONGED_EYE_CLOSURE alarm threshold
    # Rolling-window fatigue indicators
    window_s: float = 60.0
    min_window_coverage: float = 0.5        # need data for >=50% of the window before judging
    perclos_threshold: float = 0.15         # fraction of time eyes closed in window
    long_blinks_threshold: int = 3          # long blinks within window
    # Yawning (mouth aspect ratio)
    mar_yawn: float = 0.60
    yawn_min_s: float = 1.5
    yawns_threshold: int = 3                # yawns within window -> drowsiness warning
    warning_recovery_s: float = 10.0        # indicators must stay below thresholds this long to clear


@dataclass
class PredictionConfig:
    """Fatigue trend prediction (see predict.py)."""
    enabled: bool = True
    baseline_s: float = 120.0               # calm driving used to learn the personal baseline
    sample_s: float = 1.0                   # trend score computed once per second
    trend_window_s: float = 300.0           # slope fitted over the last 5 minutes
    rising_slope: float = 1.5               # score points per minute counted as "rising"
    warn_score: float = 35.0                # early warning only above this score ...
    drowsy_score: float = 70.0              # ... projection target ("drowsy")
    min_confidence: float = 0.35            # trend must be this reliable before warning
    confirm_s: float = 20.0                 # condition must hold this long (no flapping)
    nod_deg: float = 12.0                   # head drop that counts as a nod


@dataclass
class AdaptiveEyeConfig:
    """Per-driver, per-eye adaptive eye-state model (see adaptive.py).

    Instead of one fixed EAR threshold for everyone, each eye's own "open" and
    "closed" levels are learned continuously from robust percentiles of recent
    samples, so narrow, wide, asymmetric or partially occluded eyes all work.
    """
    enabled: bool = True
    history_s: float = 90.0                 # rolling history the percentiles are computed over
    sample_hz: float = 10.0                 # history sampling rate (caps memory and CPU)
    min_samples: int = 40                   # ~4 s of good frames before the model takes over
    open_percentile: float = 85.0           # eyes are open most of the time -> high percentile = open level
    closed_percentile: float = 3.0          # blinks give the closed level
    closed_fraction: float = 0.50           # closed when openness < 50 % of the open-closed range
    open_fraction: float = 0.65             # open again above 65 % (hysteresis)
    max_drift: float = 0.25                 # adaptive baseline may move at most +/-25 % from a calibration
    blendshape_weight: float = 0.35         # weight of MediaPipe's learned eyeBlink score in the fusion
    pitch_compensation: float = 0.30        # looking down lowers the eyelid: compensate up to this fraction
    stable_yaw_deg: float = 20.0            # only learn from roughly forward-facing frames
    stable_pitch_deg: float = 15.0
    auto_pose_baseline: bool = True         # learn the forward head pose when not calibrated
    low_light_enhance: bool = True          # CLAHE contrast enhancement for dark / flat frames
    low_light_luma: float = 85.0            # mean luma (0-255) below which enhancement is applied


@dataclass
class DistractionConfig:
    yaw_threshold_deg: float = 30.0
    pitch_threshold_deg: float = 20.0
    recovery_ratio: float = 0.8             # must come back inside 80% of the threshold to recover
    looking_away_s: float = 2.0             # sustained deviation needed before LOOKING_AWAY
    recovery_s: float = 0.7                 # must stay forward this long to clear
    smoothing_alpha: float = 0.4            # EMA smoothing of head angles (1 = no smoothing)
    max_reprojection_error_px: float = 25.0 # pose rejected as unreliable above this


@dataclass
class PhoneConfig:
    enabled: bool = True
    model_path: str = str(MODELS_DIR / "efficientdet_lite0.tflite")
    score_threshold: float = 0.45
    detect_every_n_frames: int = 3          # object detection is the slowest stage
    window: int = 8                         # last N detector runs ...
    min_hits: int = 4                       # ... at least this many must contain a phone
    clear_s: float = 2.0                    # no phone for this long -> event ends


@dataclass
class AlertConfig:
    cooldown_s: float = 10.0                # min gap between two audible alarms of the same type
    merge_gap_s: float = 2.0                # re-triggers within this gap continue the same event
    escalate_after_s: float = 5.0           # warning -> critical
    ack_silence_s: float = 15.0             # "Acknowledge" mutes the alarm for this long
    server_audio: bool = False              # also beep on the machine running Python
    browser_audio: bool = True
    voice_prompts: bool = True              # spoken prompts in the browser (Speech Synthesis)
    emergency_closure_s: float = 4.0        # eyes closed this long -> EMERGENCY alert level
    unresponsive_after_s: float = 10.0      # a critical alarm unanswered this long -> EMERGENCY
    fatigue_escalate_index: float = 75.0    # fatigue warning becomes a full warning above this index
    ramp_s: float = 8.0                     # alarm intensity ramps from soft to full over this time
    advisory_sound_s: float = 6.0           # an advisory chimes this long, then stays visual-only ...
    advisory_repeat_s: float = 180.0        # ... and chimes again only after this, if still present
    adaptive_escalation: bool = True        # escalate faster for a driver who keeps ignoring alerts
    ignored_for_fast: int = 2               # ignored alerts in the last 10 min that trigger it


@dataclass
class ResponseConfig:
    """Driver response intelligence (see responses.py)."""
    ignore_after_s: float = 10.0            # no response within this time = ignored
    follow_s: float = 30.0                  # after-effect measured over this window
    relapse_s: float = 60.0                 # same problem again within this time = relapse


@dataclass
class RecoveryConfig:
    """Sustained normal behaviour needed before risk returns to safe (see recovery.py)."""
    fatigue_s: float = 60.0
    emergency_s: float = 120.0
    distraction_s: float = 15.0
    max_blink_s: float = 0.5                # a closure longer than this interrupts recovery


@dataclass
class IncidentConfig:
    capture_snapshots: bool = True          # save a JPEG of the moment each incident starts / escalates
    save_raw_frames: bool = False           # also save the un-annotated frame (ML datasets); off for privacy
    jpeg_quality: int = 85
    max_per_session: int = 200              # hard cap so a bad session cannot fill the disk
    capture_clips: bool = True              # black-box clip around each incident (JPEG sequence)
    clip_pre_s: float = 4.0                 # seconds kept before the incident
    clip_post_s: float = 3.0                # seconds recorded after it
    clip_fps: float = 5.0
    clip_width: int = 320
    max_clips_per_session: int = 40


@dataclass
class EmergencyConfig:
    """Escalating emergency workflow (see emergency.py). Secrets (SMTP password,
    Twilio token) are read from environment variables only - never stored here."""
    enabled: bool = True
    countdown_s: float = 15.0               # "Are you OK?" countdown before contacts are notified
    auto_cancel_recovery_s: float = 5.0     # driver attentive this long during countdown -> cancel
    redispatch_cooldown_s: float = 300.0    # never notify the same contacts twice within this window
    share_location: bool = True             # include the browser's GPS position if permission is given
    ntfy_server: str = "https://ntfy.sh"    # push notifications (free, no account) - topic per contact
    webhook_url: str = ""                   # optional generic JSON webhook (Slack/Discord/Teams/IFTTT/...)
    emergency_number: str = "112"           # shown to the driver and to contacts; never dialled automatically


@dataclass
class PrivacyConfig:
    retention_days: int = 0                 # delete sessions (and their media) older than this; 0 = keep


@dataclass
class StorageConfig:
    db_path: str = str(DATA_DIR / "driver_monitor.db")
    metrics_interval_s: float = 1.0         # how often to store a metrics sample
    store_raw_video: bool = False           # privacy: continuous video is never stored
    incidents_dir: str = str(DATA_DIR / "incidents")
    reports_dir: str = str(DATA_DIR / "reports")
    contacts_file: str = str(DATA_DIR / "emergency_contacts.json")
    profiles_file: str = str(DATA_DIR / "driver_profiles.json")


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"                 # local only by default (privacy)
    port: int = 8000
    stream_fps: int = 15
    jpeg_quality: int = 75


@dataclass
class AppConfig:
    camera: CameraConfig = field(default_factory=CameraConfig)
    face: FaceConfig = field(default_factory=FaceConfig)
    drowsiness: DrowsinessConfig = field(default_factory=DrowsinessConfig)
    adaptive: AdaptiveEyeConfig = field(default_factory=AdaptiveEyeConfig)
    prediction: PredictionConfig = field(default_factory=PredictionConfig)
    distraction: DistractionConfig = field(default_factory=DistractionConfig)
    phone: PhoneConfig = field(default_factory=PhoneConfig)
    alerts: AlertConfig = field(default_factory=AlertConfig)
    incidents: IncidentConfig = field(default_factory=IncidentConfig)
    responses: ResponseConfig = field(default_factory=ResponseConfig)
    recovery: RecoveryConfig = field(default_factory=RecoveryConfig)
    emergency: EmergencyConfig = field(default_factory=EmergencyConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    server: ServerConfig = field(default_factory=ServerConfig)

    # Sections the dashboard is allowed to edit at runtime.
    EDITABLE_SECTIONS = ("drowsiness", "adaptive", "prediction", "distraction", "phone", "alerts", "recovery", "incidents", "emergency", "privacy")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def update_from_dict(self, data: Dict[str, Any], editable_only: bool = False) -> Dict[str, Any]:
        """Apply a nested dict of overrides. Unknown keys are rejected.

        Returns the dict of values actually applied. Raises ValueError on
        unknown keys or values of the wrong type.
        """
        sections = {f.name for f in fields(self)}
        staged = []                                   # validate everything first: all-or-nothing
        for section_name, values in data.items():
            if section_name not in sections:
                raise ValueError(f"Unknown config section '{str(section_name)[:40]}'")
            if editable_only and section_name not in self.EDITABLE_SECTIONS:
                raise ValueError(f"Section '{section_name}' cannot be edited at runtime")
            if not isinstance(values, dict):
                raise ValueError(f"Section '{section_name}' must be an object")
            section = getattr(self, section_name)
            valid = {f.name for f in fields(section)}
            for key, value in values.items():
                if key not in valid:
                    raise ValueError(f"Unknown setting '{section_name}.{str(key)[:40]}'")
                staged.append((section_name, section, key,
                               _coerce(value, getattr(section, key), f"{section_name}.{key}")))
        applied: Dict[str, Any] = {}
        for section_name, section, key, value in staged:
            setattr(section, key, value)
            applied.setdefault(section_name, {})[key] = value
        return applied

    def save_overrides(self, path: Path = SETTINGS_FILE) -> None:
        """Persist the editable sections so they survive restarts."""
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {s: asdict(getattr(self, s)) for s in self.EDITABLE_SECTIONS}
        tmp = path.with_suffix(".tmp")           # write-then-rename: a crash never leaves half a file
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path = SETTINGS_FILE) -> "AppConfig":
        cfg = cls()
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("settings file is not a JSON object")
                cfg.update_from_dict(data)
                log.info("Loaded settings overrides from %s", path)
            except (OSError, ValueError) as exc:    # ValueError covers bad JSON and bad UTF-8
                log.warning("Ignoring invalid settings file %s: %s", path, exc)
        env_source = os.environ.get("DMS_CAMERA_SOURCE")
        if env_source:
            cfg.camera.source = env_source
        return cfg


def _coerce(value: Any, current: Any, name: str) -> Any:
    """Convert `value` to the type of `current`, with validation."""
    try:
        if isinstance(current, bool):
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on")
            return bool(value)
        if isinstance(current, (int, float)):
            if isinstance(value, (list, dict)) or value is None:
                raise TypeError
            num = float(value)
            if not math.isfinite(num):
                raise ValueError
            out = int(num) if isinstance(current, int) else num
        else:
            if isinstance(value, (list, dict)) or value is None:
                raise TypeError
            return str(value).strip()[:500]
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"Invalid value for {name}: {str(value)[:40]!r}") from None
    if out < 0:
        raise ValueError(f"{name} must not be negative")
    if out > MAX_SETTING_VALUE:
        raise ValueError(f"{name} is unrealistically large (max {MAX_SETTING_VALUE:g})")
    limit = SETTING_LIMITS.get(name.split(".", 1)[1] if "." in name else name)
    if limit is not None and not (limit[0] <= out <= limit[1]):
        raise ValueError(f"{name} must be between {limit[0]:g} and {limit[1]:g}")
    return out


MAX_SETTING_VALUE = 1_000_000
# Settings whose valid range is narrower than "non-negative" (by field name).
SETTING_LIMITS = {
    "jpeg_quality": (10, 100),
    "open_percentile": (0, 100),
    "closed_percentile": (0, 100),
    "clip_width": (64, 1920),
}
