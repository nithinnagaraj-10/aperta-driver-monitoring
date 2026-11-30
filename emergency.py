"""
emergency.py - Escalating emergency workflow for an unresponsive driver.

    alert level "emergency"            (alerts.py: eyes closed >= 4 s, or a
            |                           critical alarm unanswered for 10 s)
            v
    COUNTDOWN  -- siren + full-screen "Are you OK?" with a countdown --.
            |   driver taps "I'm OK" / presses Space   -> CANCELLED    |
            |   driver attentive again for N seconds   -> CANCELLED    |
            v   countdown expires                                       |
    DISPATCHING -- notify every contact on every configured channel    |
            |      (ntfy push, webhook, email, SMS) with the last      |
            |      known GPS location; ask the vehicle adapter for      |
            |      hazard lights / slowdown (reports "unavailable"      |
            |      unless real certified hardware is connected)         |
            v                                                           |
    NOTIFIED  -- "Send all-clear" lets the driver tell contacts they   |
                 are OK; no re-notification within the cooldown  <-----'

Nothing here dials emergency services automatically: an automated false
call to 112/911 is a real harm, and doing it properly needs a certified eCall
module. Instead the emergency number is shown to the driver and included in
the message to contacts.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from config import EmergencyConfig
from notifiers import Message, build_channels, dispatch
from vehicle import NoVehicleAdapter, VehicleAdapter

log = logging.getLogger(__name__)

PHONE_RE = re.compile(r"^\+?[0-9 ()-]{6,20}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TELEGRAM_RE = re.compile(r"^-?[0-9]{5,20}$")
CONTACT_FIELDS = ("name", "relation", "phone", "email", "ntfy_topic", "telegram_chat_id")
MAX_CONTACTS = 10
CANCEL_GRACE_S = 60.0


class ContactsStore:
    """Emergency contacts in a local JSON file (git-ignored)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self.contacts: List[dict] = []
        self._load()

    def _load(self) -> None:
        try:
            if self.path.is_file():
                data = json.loads(self.path.read_text(encoding="utf-8"))
                raw = data.get("contacts", []) if isinstance(data, dict) else []
                self.contacts = []
                for c in raw if isinstance(raw, list) else []:
                    try:                       # re-validate: the file may have been edited or corrupted
                        if isinstance(c, dict):
                            self.contacts.append({**self.validate(c), "id": str(c.get("id") or uuid.uuid4().hex[:10])[:20]})
                    except ValueError as exc:
                        log.warning("Skipping invalid emergency contact in %s: %s", self.path, exc)
                self.contacts = self.contacts[:MAX_CONTACTS]
        except (OSError, ValueError) as exc:     # ValueError covers bad JSON and bad UTF-8
            log.warning("Could not read emergency contacts %s: %s", self.path, exc)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"contacts": self.contacts}, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def validate(data: dict) -> dict:
        c = {k: str(data.get(k, "") or "").strip()[:120] for k in CONTACT_FIELDS}
        if not c["name"]:
            raise ValueError("Contact name is required")
        if not (c["phone"] or c["email"] or c["ntfy_topic"] or c["telegram_chat_id"]):
            raise ValueError("Give at least one of: phone, email, ntfy topic or Telegram chat ID")
        if c["phone"] and not PHONE_RE.match(c["phone"]):
            raise ValueError("Phone number should look like +91 98765 43210")
        if c["email"] and not EMAIL_RE.match(c["email"]):
            raise ValueError("Email address is not valid")
        if c["ntfy_topic"] and not TOPIC_RE.match(c["ntfy_topic"]):
            raise ValueError("ntfy topic may only contain letters, digits, - and _")
        if c["telegram_chat_id"] and not TELEGRAM_RE.match(c["telegram_chat_id"]):
            raise ValueError("Telegram chat ID is a number, e.g. 123456789")
        return c

    def add(self, data: dict) -> dict:
        c = self.validate(data)
        with self._lock:
            if len(self.contacts) >= MAX_CONTACTS:
                raise ValueError(f"At most {MAX_CONTACTS} contacts")
            c["id"] = uuid.uuid4().hex[:10]
            self.contacts.append(c)
            self._save()
        return c

    def update(self, cid: str, data: dict) -> dict:
        c = self.validate(data)
        with self._lock:
            for i, old in enumerate(self.contacts):
                if old.get("id") == cid:
                    c["id"] = cid
                    self.contacts[i] = c
                    self._save()
                    return c
        raise KeyError(cid)

    def delete(self, cid: str) -> bool:
        with self._lock:
            n = len(self.contacts)
            self.contacts = [c for c in self.contacts if c.get("id") != cid]
            if len(self.contacts) != n:
                self._save()
                return True
        return False

    def all(self) -> List[dict]:
        with self._lock:
            return [dict(c) for c in self.contacts]


class EmergencyManager:
    IDLE, COUNTDOWN, DISPATCHING, NOTIFIED = "idle", "countdown", "dispatching", "notified"

    def __init__(self, cfg: EmergencyConfig, contacts: ContactsStore, logger=None,
                 vehicle: Optional[VehicleAdapter] = None, channels_factory=None):
        self.cfg = cfg
        self.contacts = contacts
        self.logger = logger
        self.vehicle = vehicle or NoVehicleAdapter()
        self._channels_factory = channels_factory or (lambda: build_channels(cfg.ntfy_server, cfg.webhook_url))
        self.location: Optional[dict] = None
        self._lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        self.state = self.IDLE
        self.session_id: Optional[int] = None
        self.driver = "Driver"
        self._countdown_start: Optional[float] = None
        self._recovered_since: Optional[float] = None
        self._last_dispatch_wall: float = float("-inf")
        self._suppress_until: float = float("-inf")
        self.reason = ""
        self.message = ""
        self.results: List[dict] = []
        self.vehicle_results: List[dict] = []
        self.history: List[dict] = []
        self._now = 0.0
        self._wall: Optional[float] = None
        self._wall_mono = 0.0
        self.live = True

    def start_session(self, session_id: Optional[int], driver: str, live: bool = True) -> None:
        """`live=False` (recorded video): the workflow is rehearsed on screen but no
        alert is ever sent to contacts - a test video must not alarm real people."""
        with self._lock:
            loc = self.location
            self.reset()
            self.location = loc
            self.session_id, self.driver, self.live = session_id, driver, live

    # -------------------------------------------------------------- inputs
    def set_location(self, lat: float, lon: float, accuracy: Optional[float] = None,
                     speed: Optional[float] = None, heading: Optional[float] = None) -> None:
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("Invalid coordinates")
        self.location = {"lat": round(lat, 6), "lon": round(lon, 6),
                         "accuracy_m": None if accuracy is None else round(float(accuracy), 1),
                         "speed_kmh": None if speed is None or speed < 0 else round(float(speed) * 3.6, 1),
                         "heading": heading, "ts": time.time()}

    def location_url(self) -> str:
        loc = self.location
        if not loc or not self.cfg.share_location or time.time() - loc["ts"] > 600:
            return ""
        return f"https://maps.google.com/?q={loc['lat']},{loc['lon']}"

    def _clock(self) -> float:
        """Session clock (the engine's wall time, which for recorded video is video
        time) so the black-box timeline lines up with the incidents."""
        if self.session_id is not None and self._wall is not None:
            return self._wall + (time.monotonic() - self._wall_mono)
        return time.time()

    def _log(self, stage: str, channel: str = "", target: str = "", ok: Optional[bool] = None, detail: str = ""):
        ts = self._clock()
        self.history.append({"ts": ts, "stage": stage, "channel": channel, "target": target,
                             "ok": ok, "detail": detail})
        self.history = self.history[-50:]
        if self.logger is not None:
            self.logger.log_emergency(self.session_id, stage, channel, target, ok, detail, ts=ts)

    # -------------------------------------------------------------- update
    def update(self, t: float, alert_level: Optional[str], reason: str = "", attentive: bool = False,
               wall: Optional[float] = None) -> None:
        """Called every frame by the engine with the current alert level."""
        if wall is not None:
            self._wall, self._wall_mono = wall, time.monotonic()
        if not self.cfg.enabled:
            return
        with self._lock:
            self._now = t
            if self.state == self.IDLE and alert_level == "emergency":
                if time.time() - self._last_dispatch_wall < self.cfg.redispatch_cooldown_s:
                    return                    # contacts were just notified - do not spam them
                if t < self._suppress_until:
                    return                    # the driver just confirmed they are OK
                self.state = self.COUNTDOWN
                self._countdown_start = t
                self._recovered_since = None
                self.reason = reason
                self._log("countdown", detail=reason)
                log.warning("Emergency countdown started: %s", reason)
            elif self.state == self.COUNTDOWN:
                if attentive and alert_level not in ("critical", "emergency"):
                    if self._recovered_since is None:
                        self._recovered_since = t
                    if t - self._recovered_since >= self.cfg.auto_cancel_recovery_s:
                        self._cancel("driver became attentive again")
                        return
                else:
                    self._recovered_since = None
                if t - self._countdown_start >= self.cfg.countdown_s:
                    self._begin_dispatch()

    def countdown_remaining(self) -> float:
        if self.state != self.COUNTDOWN or self._countdown_start is None:
            return 0.0
        return max(0.0, self.cfg.countdown_s - (self._now - self._countdown_start))

    # -------------------------------------------------------------- actions
    def cancel(self, by: str = "driver") -> bool:
        with self._lock:
            if self.state != self.COUNTDOWN:
                return False
            self._cancel(f"cancelled by {by}")
            # The driver proved they are responsive; if the camera keeps reading
            # "eyes closed" (sunglasses, glare) do not restart the countdown at once.
            self._suppress_until = self._now + CANCEL_GRACE_S
            return True

    def _cancel(self, why: str) -> None:
        self.state = self.IDLE
        self._countdown_start = None
        self.message = why
        self._log("cancelled", detail=why)
        log.info("Emergency countdown %s", why)

    def _compose(self, test: bool = False, all_clear: bool = False) -> Message:
        when = datetime.now().strftime("%H:%M:%S on %d %b %Y")
        url = self.location_url()
        loc = self.location
        where = (f"Last known location: {url} (accuracy ~{loc['accuracy_m']:.0f} m)" if url and loc.get("accuracy_m")
                 else f"Last known location: {url}" if url else "Location: not available (not shared or no GPS fix)")
        if all_clear:
            return Message("Aperta: driver is OK", f"{self.driver} confirmed they are OK at {when}. "
                           "No further action is needed.", urgent=False, location_url=url)
        if test:
            return Message("Aperta test alert", f"This is a TEST of the Aperta emergency contact for "
                           f"{self.driver}, sent at {when}. No action is needed.\n{where}",
                           urgent=False, location_url=url)
        speed = f" Last GPS speed: {loc['speed_kmh']:.0f} km/h." if loc and loc.get("speed_kmh") is not None else ""
        body = (f"{self.driver} may be unresponsive while driving. Reason: {self.reason or 'no response to alarms'}. "
                f"Detected at {when}; the driver did not respond to a {self.cfg.countdown_s:.0f}-second "
                f"alarm countdown.{speed}\n{where}\n"
                f"Try calling them now. If you cannot reach them and believe they are in danger, call the "
                f"emergency number ({self.cfg.emergency_number}) and give the location above.")
        return Message("Aperta EMERGENCY: driver unresponsive", body, urgent=True, location_url=url)

    def _begin_dispatch(self, manual: bool = False) -> None:
        if not self.live and not manual:
            self.state = self.NOTIFIED
            self.message = "Recorded video: rehearsal only - no alert was sent to your contacts."
            self._log("rehearsal", detail="countdown expired on a recorded video; nothing sent")
            return
        self.state = self.DISPATCHING
        self._last_dispatch_wall = time.time()
        msg = self._compose()
        contacts = self.contacts.all()
        threading.Thread(target=self._dispatch_worker, args=(msg, contacts, "notify"),
                         name="emergency-dispatch", daemon=True).start()

    def _dispatch_worker(self, msg: Message, contacts: List[dict], stage: str) -> None:
        try:
            results = [r.to_dict() for r in dispatch(self._channels_factory(), contacts, msg)]
        except Exception as exc:  # noqa: BLE001 - never leave the UI stuck on "sending..."
            log.exception("Emergency dispatch failed")
            results = [{"channel": "all", "target": "", "ok": False, "detail": f"dispatch error: {exc}"[:300]}]
        vehicle = []
        if stage == "notify":
            try:
                vehicle = [r.to_dict() for r in self.vehicle.on_driver_unresponsive()]
            except Exception as exc:
                vehicle = [{"action": "vehicle", "performed": False, "detail": f"adapter error: {exc}"}]
        with self._lock:
            for r in results:
                self._log(stage, r["channel"], r["target"], r["ok"], r["detail"])
            for v in vehicle:
                self._log("vehicle", v["action"], "", v["performed"], v["detail"])
            if stage == "notify":
                self.results, self.vehicle_results = results, vehicle
                sent = sum(1 for r in results if r["ok"])
                if not contacts:
                    self.message = (f"No emergency contacts are configured. Call {self.cfg.emergency_number} "
                                    "yourself if help is needed.")
                elif not results:
                    self.message = "No notification channel is configured - nobody could be notified."
                else:
                    self.message = f"{sent} of {len(results)} notifications delivered."
                self.state = self.NOTIFIED
            else:
                ok = sum(1 for r in results if r["ok"])
                self.message = f"{'Test' if stage == 'test' else 'All-clear'}: {ok} of {len(results)} delivered."
                if stage == "test":
                    self.results = results
        log.warning("Emergency %s finished: %s", stage, self.message)

    def manual_sos(self) -> None:
        """The driver asked for help: notify contacts immediately (no countdown, no cooldown)."""
        with self._lock:
            if self.state == self.DISPATCHING:
                return
            self.reason = "the driver pressed the SOS button"
            self._log("sos", detail="manual SOS")
            self._begin_dispatch(manual=True)

    def all_clear(self) -> bool:
        with self._lock:
            if self.state != self.NOTIFIED:
                return False
            self.state = self.IDLE
            if not self.results:            # rehearsal or nothing delivered: nobody to reassure
                return True
            self._log("all_clear", detail="driver confirmed OK")
        threading.Thread(target=self._dispatch_worker, args=(self._compose(all_clear=True), self.contacts.all(),
                                                             "all_clear"), daemon=True).start()
        return True

    def send_test(self, wait: bool = False) -> List[dict]:
        args = (self._compose(test=True), self.contacts.all(), "test")
        if wait:
            self._dispatch_worker(*args)
            return self.results
        threading.Thread(target=self._dispatch_worker, args=args, daemon=True).start()
        return []

    # -------------------------------------------------------------- status
    def channel_status(self) -> List[dict]:
        out = []
        for ch in self._channels_factory():
            n = sum(1 for c in self.contacts.all() if ch.target_for(c)) if ch.name != "webhook" else None
            out.append({"channel": ch.name, "configured": ch.configured(), "status": ch.status(), "contacts": n})
        return out

    def status(self) -> dict:
        with self._lock:
            loc = self.location
            return {
                "enabled": self.cfg.enabled,
                "live": self.live,
                "state": self.state,
                "countdown_s": self.cfg.countdown_s,
                "countdown_remaining": round(self.countdown_remaining(), 1),
                "reason": self.reason,
                "message": self.message,
                "results": self.results,
                "vehicle_results": self.vehicle_results,
                "contacts": len(self.contacts.all()),
                "emergency_number": self.cfg.emergency_number,
                "location": ({**loc, "age_s": round(time.time() - loc["ts"], 1)} if loc else None),
                "share_location": self.cfg.share_location,
            }
