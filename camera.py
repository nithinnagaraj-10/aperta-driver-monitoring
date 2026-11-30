"""
camera.py - Camera / video-file capture with failure handling and cleanup.

`Camera` hides the differences between a live webcam (source "0", "1", ...)
and a recorded video file (any other string). Recorded video is the safe way
to test the system: you never need to be in a vehicle.

Failure handling:
* `open()` raises CameraUnavailableError if the device/file cannot be opened.
* `read()` returns (False, None) on a bad frame. After `max_failed_reads`
  consecutive failures `lost` becomes True so the caller can log
  CAMERA_UNAVAILABLE and try `reopen()`.
* Frames that are empty or the wrong shape are rejected (invalid frames).
"""
from __future__ import annotations

import logging
import platform
import time
from typing import Optional, Tuple, Union

import cv2
import numpy as np

log = logging.getLogger(__name__)


class CameraUnavailableError(RuntimeError):
    """The camera or video file could not be opened."""


def parse_source(source: Union[str, int]) -> Union[int, str]:
    """'0' -> 0 (webcam index); anything non-numeric is treated as a file path/URL."""
    if isinstance(source, int):
        return source
    s = str(source).strip()
    return int(s) if s.isdigit() and len(s) <= 3 else s   # long digit strings are not camera indexes


def is_valid_frame(frame: Optional[np.ndarray]) -> bool:
    return (
        isinstance(frame, np.ndarray)
        and frame.ndim == 3
        and frame.shape[2] == 3
        and frame.shape[0] > 0
        and frame.shape[1] > 0
        and frame.dtype == np.uint8
    )


class Camera:
    def __init__(self, source: Union[str, int] = 0, width: int = 640, height: int = 480,
                 max_failed_reads: int = 30, realtime_video: bool = True):
        self.source = parse_source(source)
        self.width = width
        self.height = height
        self.max_failed_reads = max_failed_reads
        self.realtime_video = realtime_video
        self._cap: Optional[cv2.VideoCapture] = None
        self._failed_reads = 0
        self._last_read_t = 0.0
        self.lost = False
        self.ended = False           # True when a video file has no more frames
        self.fps = 0.0               # native FPS reported by a video file (0 for webcams)
        self.frame_index = 0

    # ------------------------------------------------------------------ props
    @property
    def is_file(self) -> bool:
        return isinstance(self.source, str)

    @property
    def is_open(self) -> bool:
        return self._cap is not None and self._cap.isOpened()

    @property
    def media_time_s(self) -> float:
        """Position in a video file in seconds (frame-accurate, independent of CPU speed)."""
        if self.fps > 0:
            return self.frame_index / self.fps
        return 0.0

    # --------------------------------------------------------------- lifecycle
    def open(self) -> "Camera":
        self.release()
        try:
            if self.is_file:
                cap = cv2.VideoCapture(self.source)
            else:
                # AVFoundation on macOS and DirectShow on Windows open faster and more
                # reliably than the default backend for USB/built-in webcams.
                backend = {"Darwin": cv2.CAP_AVFOUNDATION, "Windows": cv2.CAP_DSHOW}.get(
                    platform.system(), cv2.CAP_ANY)
                cap = cv2.VideoCapture(self.source, backend)
                if not cap.isOpened() and backend != cv2.CAP_ANY:
                    cap.release()
                    cap = cv2.VideoCapture(self.source)
        except (cv2.error, OverflowError, TypeError, ValueError) as exc:
            # e.g. a camera index too large for OpenCV, or a path with characters it rejects
            raise CameraUnavailableError(f"Could not open video source {self.source!r}: {exc}") from None
        if not cap.isOpened():
            cap.release()
            hint = ("Check the file path." if self.is_file else
                    "Is another app using the camera? On macOS, allow camera access for "
                    "your Terminal/IDE in System Settings > Privacy & Security > Camera.")
            raise CameraUnavailableError(f"Could not open video source {self.source!r}. {hint}")
        if not self.is_file:
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        else:
            fps = cap.get(cv2.CAP_PROP_FPS)
            self.fps = fps if fps and 1 <= fps <= 240 else 30.0
        self._cap = cap
        self._failed_reads = 0
        self.lost = False
        self.ended = False
        self.frame_index = 0
        log.info("Opened video source %r", self.source)
        return self

    def reopen(self) -> bool:
        try:
            self.open()
            return True
        except CameraUnavailableError as exc:
            log.warning("Reconnect failed: %s", exc)
            return False

    def read(self) -> Tuple[bool, Optional[np.ndarray]]:
        if self._cap is None:
            return False, None
        if self.is_file and self.realtime_video and self.fps > 0:
            # Pace video playback so the dashboard shows it at normal speed.
            wait = (1.0 / self.fps) - (time.monotonic() - self._last_read_t)
            if wait > 0:
                time.sleep(wait)
            self._last_read_t = time.monotonic()
        try:
            ok, frame = self._cap.read()
        except cv2.error as exc:  # some backends raise on unplug
            log.warning("Frame read raised: %s", exc)
            ok, frame = False, None
        if ok and is_valid_frame(frame):
            self._failed_reads = 0
            self.frame_index += 1
            return True, frame
        if self.is_file and not ok:
            self.ended = True        # end of file is not a failure
            return False, None
        self._failed_reads += 1
        if self._failed_reads >= self.max_failed_reads and not self.lost:
            self.lost = True
            log.error("Camera lost after %d failed reads", self._failed_reads)
        return False, None

    def release(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None
            log.info("Released video source %r", self.source)

    def __enter__(self) -> "Camera":
        return self.open()

    def __exit__(self, *exc) -> None:
        self.release()


class FPSCounter:
    """Exponentially smoothed frames-per-second measurement."""

    def __init__(self, alpha: float = 0.1):
        self.alpha = alpha
        self.fps = 0.0
        self._last: Optional[float] = None

    def tick(self, now: Optional[float] = None) -> float:
        now = time.monotonic() if now is None else now
        if self._last is not None:
            dt = now - self._last
            if dt > 0:
                inst = 1.0 / dt
                self.fps = inst if self.fps == 0 else (1 - self.alpha) * self.fps + self.alpha * inst
        self._last = now
        return self.fps
