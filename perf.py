"""
perf.py - System performance and detection reliability.

Performance (cheap: a few perf_counter() calls per frame, summarised 1x/s):
    per-stage processing time, end-to-end latency (mean / p95), real FPS,
    process CPU % (from process_time, standard library), memory (current RSS on
    Linux, peak RSS elsewhere - no psutil dependency), camera health.

Detection reliability (0-100), from what the pipeline can actually observe:
    face presence      share of the last 10 s with a tracked face
    tracking stability frame-to-frame jitter of rigid landmarks (nose, eye
                       corners) relative to face size - unstable tracking jumps
    eye measurement    the adaptive eye model's own confidence (eye size in
                       pixels, head turn, darkness)
    pose fit           head-pose reprojection error
    lighting           frame brightness / contrast

Safe handling of low reliability (see engine.py): eye-closure alarms are
never suppressed (a missed microsleep is worse than a false alarm), but
learning (fatigue baseline) pauses and the driver is asked to fix the
camera or the light.
"""
from __future__ import annotations

import os
import platform
import time
from collections import deque
from typing import Deque, Dict, Optional

import numpy as np

STAGES = ("read", "face", "pose", "eyes", "phone", "decide", "overlay")
RIGID = (1, 33, 263, 133, 362)          # nose tip + eye corners: barely move with expressions


def _rss_mb() -> Dict[str, Optional[float]]:
    current = peak = None
    try:
        with open("/proc/self/statm") as f:                   # Linux: current resident set
            current = int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1e6
    except (OSError, ValueError, AttributeError):
        pass
    try:
        import resource
        ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak = ru / 1e6 if platform.system() == "Darwin" else ru / 1e3   # bytes on macOS, KiB on Linux
    except (ImportError, OSError):
        pass
    return {"current_mb": None if current is None else round(current, 1), "peak_mb": None if peak is None else round(peak, 1)}


class PerfMonitor:
    def __init__(self, target_fps: float = 30.0):
        self.target_fps = target_fps
        self.reset()

    def reset(self) -> None:
        self._stage: Dict[str, float] = {}
        self._ema: Dict[str, float] = {s: 0.0 for s in STAGES}
        self._lat: Deque[float] = deque(maxlen=300)
        self._frame_t: Deque[float] = deque(maxlen=120)
        self._presence: Deque[tuple] = deque(maxlen=600)
        self._jitter: Deque[float] = deque(maxlen=60)
        self._prev_rigid: Optional[np.ndarray] = None
        self._eye_conf: Deque[float] = deque(maxlen=60)
        self._pose_err: Deque[float] = deque(maxlen=60)
        self._cpu0 = (time.process_time(), time.monotonic())
        self.failed_reads = 0
        self.reconnects = 0
        self.low_since: Optional[float] = None
        self._last_summary_t = -1e9
        self.summary: dict = {}

    # ------------------------------------------------------------- timing
    def stage(self, name: str, seconds: float) -> None:
        self._stage[name] = self._stage.get(name, 0.0) + seconds

    def frame_done(self, total_s: float) -> None:
        for name in STAGES:
            v = self._stage.get(name, 0.0) * 1000.0
            self._ema[name] = v if self._ema[name] == 0 else 0.9 * self._ema[name] + 0.1 * v
        self._stage = {}
        self._lat.append(total_s * 1000.0)
        self._frame_t.append(time.monotonic())

    # -------------------------------------------------------- reliability
    def observe(self, t: float, measure, eye_conf: Optional[float], pose_err: Optional[float]) -> None:
        self._presence.append((t, measure is not None))
        if measure is not None:
            pts = np.asarray(measure.landmarks_px)[list(RIGID)]
            fw = max(measure.face_width, 1.0)
            if self._prev_rigid is not None:
                # median rigid-point movement as % of face width; subtracting the mean removes head motion
                d = (pts - pts.mean(0)) - (self._prev_rigid - self._prev_rigid.mean(0))
                self._jitter.append(float(np.median(np.linalg.norm(d, axis=1))) / fw * 100.0)
            self._prev_rigid = pts
        else:
            self._prev_rigid = None
        if eye_conf is not None:
            self._eye_conf.append(eye_conf)
        if pose_err is not None:
            self._pose_err.append(pose_err)

    def reliability(self, t: float, luma: float, contrast: float) -> Dict[str, object]:
        recent = [p for ts, p in self._presence if ts >= t - 10.0]
        presence = sum(recent) / len(recent) if recent else 0.0
        jitter = float(np.median(self._jitter)) if self._jitter else 0.0
        stability = float(np.clip(1.0 - (jitter - 0.5) / 2.5, 0, 1))          # <0.5 % ok, >3 % unusable
        eye = float(np.mean(self._eye_conf)) if self._eye_conf else (1.0 if presence else 0.0)
        pose = float(np.clip(1.0 - (np.mean(self._pose_err) - 8.0) / 17.0, 0, 1)) if self._pose_err else 1.0
        if presence == 0.0:                     # nothing to measure: unknown is not "perfect"
            stability = pose = 0.0
        light = float(np.clip(min((luma - 25) / 45, (235 - luma) / 30, 1.0), 0, 1)) * (0.6 if contrast < 18 else 1.0)
        comps = {"face_presence": presence, "tracking_stability": stability, "eye_measurement": eye,
                 "pose_fit": pose, "lighting": light}
        weights = {"face_presence": 0.25, "tracking_stability": 0.25, "eye_measurement": 0.25, "pose_fit": 0.1,
                   "lighting": 0.15}
        score = 100.0 * sum(comps[k] * w for k, w in weights.items())
        weakest = min(comps, key=comps.get)
        advice = {"face_presence": "Keep your face in the camera view", "tracking_stability": "Hold the camera steady",
                  "eye_measurement": "Face the camera and move a little closer", "pose_fit": "Face the camera",
                  "lighting": "Improve the lighting on your face"}[weakest]
        return {"score": round(score), "components": {k: round(v * 100) for k, v in comps.items()},
                "jitter_pct": round(jitter, 2), "weakest": weakest, "advice": advice}

    # ------------------------------------------------------------ summary
    def summarize(self, t: float, luma: float, contrast: float, camera_status: str) -> dict:
        """Recomputed at most once per second; returns the cached summary otherwise."""
        if t - self._last_summary_t < 1.0 and self.summary:
            return self.summary
        self._last_summary_t = t
        now = time.monotonic()
        cpu_t, wall0 = self._cpu0
        cpu_now = time.process_time()
        cpu_pct = 100.0 * (cpu_now - cpu_t) / max(1e-6, now - wall0)
        self._cpu0 = (cpu_now, now)
        ft = list(self._frame_t)
        fps = (len(ft) - 1) / (ft[-1] - ft[0]) if len(ft) > 1 and ft[-1] > ft[0] else 0.0
        lat = sorted(self._lat)
        rel = self.reliability(t, luma, contrast)
        if rel["score"] < 45:
            self.low_since = self.low_since if self.low_since is not None else t
        else:
            self.low_since = None
        self.summary = {
            "fps": round(fps, 1), "target_fps": self.target_fps,
            "latency_ms": round(float(np.mean(lat)), 1) if lat else None,
            "latency_p95_ms": round(lat[int(0.95 * (len(lat) - 1))], 1) if lat else None,
            "stages_ms": {k: round(v, 2) for k, v in self._ema.items()},
            "cpu_pct": round(cpu_pct, 1), "cpu_count": os.cpu_count(),
            "memory": _rss_mb(),
            "camera": {"status": camera_status, "failed_reads": self.failed_reads, "reconnects": self.reconnects},
            "reliability": rel,
            "degraded": self.low_since is not None and t - self.low_since >= 3.0,
        }
        return self.summary

    @property
    def degraded(self) -> bool:
        return bool(self.summary.get("degraded"))
