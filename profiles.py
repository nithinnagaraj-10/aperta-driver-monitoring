"""
profiles.py - Personal driver profiles that carry what Aperta learned about
a driver from one session to the next.

Stored per driver (keyed by the name typed on the Drive tab), numbers only:

    eyes   - learned open / closed eye-aspect levels for each eye
    pose   - the driver's forward head pose for their usual camera position
    mouth  - resting mouth opening (personal yawn threshold)
    blink  - normal blink duration / rate / PERCLOS (fatigue-trend baseline)

Each session blends into the profile with an exponential moving average, so
one unusual session (sunglasses, a cold) cannot overwrite it. A profile is a
*starting point*: the in-session adaptive models still take over within
seconds. No images or biometric templates are stored - and the user can
delete any profile from Settings.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

log = logging.getLogger(__name__)
BLEND = 0.35            # weight of the newest session
MAX_PROFILES = 50


def profile_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")[:40]


def _blend(old: Optional[dict], new: Optional[dict]) -> Optional[dict]:
    if not new:
        return old
    if not old:
        return dict(new)
    out = dict(old)
    for k, v in new.items():
        if isinstance(v, (int, float)) and isinstance(old.get(k), (int, float)):
            out[k] = round((1 - BLEND) * old[k] + BLEND * v, 4)
        else:
            out[k] = v
    return out


class ProfileStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self.profiles: Dict[str, dict] = {}
        try:
            if self.path.is_file():
                self.profiles = json.loads(self.path.read_text(encoding="utf-8")).get("profiles", {})
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("Could not read driver profiles %s: %s", self.path, exc)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"profiles": self.profiles}, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def get(self, name: str) -> Optional[dict]:
        key = profile_key(name)
        with self._lock:
            p = self.profiles.get(key)
            return json.loads(json.dumps(p)) if p else None

    def update(self, name: str, eyes: Optional[dict] = None, pose: Optional[dict] = None,
               mouth: Optional[dict] = None, blink: Optional[dict] = None, calibrated: bool = False) -> Optional[dict]:
        """Blend one session's learned values into the driver's profile."""
        key = profile_key(name)
        if not key or key == "driver" or not any((eyes, pose, mouth, blink)):
            return None                          # anonymous sessions are not remembered
        with self._lock:
            p = self.profiles.get(key) or {"name": name.strip()[:60], "sessions": 0, "created": time.time()}
            p["eyes"] = _blend(p.get("eyes"), eyes)
            p["pose"] = _blend(p.get("pose"), pose)
            p["mouth"] = _blend(p.get("mouth"), mouth)
            p["blink"] = _blend(p.get("blink"), blink)
            p["sessions"] = int(p.get("sessions", 0)) + 1
            p["calibrated"] = bool(p.get("calibrated")) or calibrated
            p["updated"] = time.time()
            self.profiles[key] = p
            if len(self.profiles) > MAX_PROFILES:           # drop the stalest
                oldest = min(self.profiles, key=lambda k: self.profiles[k].get("updated", 0))
                self.profiles.pop(oldest, None)
            self._save()
            return dict(p)

    def list(self) -> List[dict]:
        with self._lock:
            return sorted(({"key": k, **v} for k, v in self.profiles.items()),
                          key=lambda p: p.get("updated", 0), reverse=True)

    def delete(self, key: str) -> bool:
        with self._lock:
            if self.profiles.pop(key, None) is None:
                return False
            self._save()
            return True

    def delete_all(self) -> int:
        with self._lock:
            n = len(self.profiles)
            self.profiles = {}
            self._save()
            return n
