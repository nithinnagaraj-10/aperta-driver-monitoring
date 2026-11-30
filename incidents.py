"""
incidents.py - Captures a snapshot of the frame whenever an incident starts,
escalates or becomes an emergency, so the driver can review the risky moments
after the session (review screen and PDF report).

JPEG encoding and disk writes happen on a background thread so the
monitoring loop never waits for the disk. Each snapshot is stamped with the
time, the incident type and its severity.

Black-box clips: a small ring buffer keeps the last `clip_pre_s` seconds of
annotated frames (down-scaled, JPEG-encoded, `clip_fps` per second). When an
incident starts or becomes an emergency, those frames plus the next
`clip_post_s` seconds are written as a numbered JPEG sequence that the
dashboard plays frame by frame - no video codec needed, so it works on every
machine and browser.

Files: <incidents_dir>/session_<id>/<event_id>_<kind>_<ms>.jpg (annotated)
       ..._raw.jpg (optional, un-annotated, for building ML datasets)
       clip_<event_id>_<kind>_<ms>/000.jpg ... (black-box clip)
"""
from __future__ import annotations

import json
import logging
import queue
import shutil
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Deque, List, Optional, Tuple

import cv2
import numpy as np

from config import IncidentConfig

log = logging.getLogger(__name__)

KIND_LABEL = {"started": "DETECTED", "escalated": "ESCALATED", "emergency": "EMERGENCY"}
SEV_COLOR = {"warning": (36, 160, 245), "critical": (60, 60, 235), "emergency": (90, 40, 230), "system": (160, 160, 160)}


def stamp(img: np.ndarray, title: str, subtitle: str, severity: str) -> np.ndarray:
    """Overlay a caption bar on a copy of `img`."""
    out = img.copy()
    h, w = out.shape[:2]
    color = SEV_COLOR.get(severity, (36, 160, 245))
    bar = out[h - 46:h].copy()
    cv2.rectangle(bar, (0, 0), (w, 46), (20, 16, 14), -1)
    out[h - 46:h] = cv2.addWeighted(out[h - 46:h], 0.25, bar, 0.75, 0)
    cv2.rectangle(out, (0, h - 46), (6, h), color, -1)
    cv2.putText(out, title, (16, h - 26), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.putText(out, subtitle, (16, h - 9), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (200, 200, 200), 1, cv2.LINE_AA)
    return out


class IncidentRecorder:
    def __init__(self, cfg: IncidentConfig, root: str, logger=None):
        self.cfg = cfg
        self.root = Path(root)
        self.logger = logger
        self._q: "queue.Queue[Optional[tuple]]" = queue.Queue(maxsize=32)
        self._thread: Optional[threading.Thread] = None
        self._count = 0
        self.last_error = ""
        self._ring: Deque[Tuple[float, bytes]] = deque()
        self._ring_t: Optional[float] = None
        self._pending: List[dict] = []
        self._clips = 0

    def start_session(self) -> None:
        self._count = 0
        self._clips = 0
        self._ring.clear()
        self._ring_t = None
        self._pending = []
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="incident-writer", daemon=True)
            self._thread.start()

    def capture(self, session_id: Optional[int], event_db_id: Optional[int], kind: str, event_type: str,
                severity: str, label: str, wall: float, annotated: np.ndarray,
                raw: Optional[np.ndarray] = None) -> bool:
        """Queue a snapshot. Returns False if capture is off, capped or the queue is full."""
        if not self.cfg.capture_snapshots or session_id is None:
            return False
        if self._count >= self.cfg.max_per_session:
            return False
        sub = f"{datetime.fromtimestamp(wall).strftime('%Y-%m-%d %H:%M:%S')}  |  severity: {severity.upper()}"
        img = stamp(annotated, f"{KIND_LABEL.get(kind, kind.upper())}: {label}", sub, severity)
        raw_copy = raw.copy() if (raw is not None and self.cfg.save_raw_frames) else None
        try:
            self._q.put_nowait(("snap", session_id, event_db_id, kind, event_type, severity, wall, img, raw_copy))
            self._count += 1
            return True
        except queue.Full:
            log.warning("Snapshot queue full - incident snapshot dropped")
            return False

    def _run(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                self._q.task_done()
                return
            try:
                if item[0] == "clip":
                    self._write_clip(item[1])
                else:
                    self._write(*item[1:])
            except Exception as exc:          # disk full / permissions: never crash monitoring
                self.last_error = str(exc)
                log.error("Could not save incident snapshot: %s", exc)
            finally:
                self._q.task_done()

    def _write(self, session_id, event_db_id, kind, event_type, severity, wall, img, raw) -> None:
        folder = self.root / f"session_{session_id}"
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"{event_db_id or 'x'}_{kind}_{int(wall * 1000)}"
        q = [cv2.IMWRITE_JPEG_QUALITY, int(self.cfg.jpeg_quality)]
        path = folder / f"{stem}.jpg"
        if not cv2.imwrite(str(path), img, q):
            raise OSError(f"cv2.imwrite failed for {path}")
        raw_rel = None
        if raw is not None:
            raw_path = folder / f"{stem}_raw.jpg"
            if cv2.imwrite(str(raw_path), raw, q):
                raw_rel = str(raw_path.relative_to(self.root))
        if self.logger is not None:
            self.logger.add_snapshot(session_id, event_db_id, wall, kind, event_type, severity,
                                     str(path.relative_to(self.root)), raw_rel)

    # ------------------------------------------------------------- clips
    def observe(self, wall: float, annotated: np.ndarray) -> None:
        """Feed every annotated frame; keeps the pre-incident ring buffer and fills open clips."""
        c = self.cfg
        if not c.capture_clips:
            return
        if self._ring_t is not None and wall - self._ring_t < 1.0 / max(1.0, c.clip_fps):
            return
        self._ring_t = wall
        h, w = annotated.shape[:2]
        width = int(c.clip_width)
        small = cv2.resize(annotated, (width, int(h * width / w)), interpolation=cv2.INTER_AREA) if w > width else annotated
        ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 70])
        if not ok:
            return
        frame = (wall, buf.tobytes())
        self._ring.append(frame)
        while self._ring and wall - self._ring[0][0] > c.clip_pre_s:
            self._ring.popleft()
        for clip in list(self._pending):
            clip["frames"].append(frame)
            if wall >= clip["until"]:
                self._pending.remove(clip)
                self._enqueue_clip(clip)

    def begin_clip(self, session_id: Optional[int], event_db_id: Optional[int], kind: str, event_type: str,
                   severity: str, wall: float) -> bool:
        c = self.cfg
        if not c.capture_clips or session_id is None or self._clips >= c.max_clips_per_session:
            return False
        self._clips += 1
        self._pending.append({"session_id": session_id, "event_id": event_db_id, "kind": kind,
                              "event_type": event_type, "severity": severity, "wall": wall,
                              "until": wall + c.clip_post_s, "frames": list(self._ring)})
        return True

    def _enqueue_clip(self, clip: dict) -> None:
        try:
            self._q.put_nowait(("clip", clip))
        except queue.Full:
            log.warning("Snapshot queue full - black-box clip dropped")

    def finish_clips(self) -> None:
        """Session end: write clips whose post-incident part was cut short."""
        for clip in self._pending:
            self._enqueue_clip(clip)
        self._pending = []

    def _write_clip(self, clip: dict) -> None:
        if not clip["frames"]:
            return
        folder = self.root / f"session_{clip['session_id']}" / f"clip_{clip['event_id'] or 'x'}_{clip['kind']}_{int(clip['wall'] * 1000)}"
        folder.mkdir(parents=True, exist_ok=True)
        times = []
        for i, (t, jpg) in enumerate(clip["frames"]):
            (folder / f"{i:03d}.jpg").write_bytes(jpg)
            times.append(round(t - clip["wall"], 2))          # seconds relative to the incident
        (folder / "index.json").write_text(json.dumps({"t": times}))
        if self.logger is not None:
            self.logger.add_clip(clip["session_id"], clip["event_id"], clip["wall"], clip["kind"], clip["event_type"],
                                 clip["severity"], str(folder.relative_to(self.root)), len(times),
                                 float(self.cfg.clip_fps), times)

    def clip_frame(self, rel_dir: str, index: int) -> Optional[Path]:
        folder = self.resolve_dir(rel_dir)
        if folder is None or index < 0:
            return None
        p = folder / f"{index:03d}.jpg"
        return p if p.is_file() else None

    def resolve_dir(self, rel_path: str) -> Optional[Path]:
        p = (self.root / rel_path).resolve()
        try:
            p.relative_to(self.root.resolve())
        except ValueError:
            return None
        return p if p.is_dir() else None

    def flush(self, timeout: float = 5.0) -> None:
        """Wait until queued snapshots are on disk (called when a session ends)."""
        done = threading.Event()

        def waiter():
            self._q.join()
            done.set()
        threading.Thread(target=waiter, daemon=True).start()
        done.wait(timeout)

    def resolve(self, rel_path: str) -> Optional[Path]:
        """Absolute path for a stored relative path, refusing anything outside the root."""
        p = (self.root / rel_path).resolve()
        try:
            p.relative_to(self.root.resolve())
        except ValueError:
            return None
        return p if p.is_file() else None

    def delete_session(self, session_id: int) -> None:
        shutil.rmtree(self.root / f"session_{session_id}", ignore_errors=True)

    def stop(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self.flush(3.0)
            self._q.put(None)
            self._thread.join(timeout=2)
        self._thread = None
