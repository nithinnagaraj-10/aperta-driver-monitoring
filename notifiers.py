"""
notifiers.py - Real notification channels for the emergency workflow.

Every channel is genuinely implemented against a public API. Which ones
actually work depends on configuration - the dashboard shows each channel's
status and never pretends a message was sent when it was not.

Channel      Needs                                             Delivers to
-----------  ------------------------------------------------  --------------------------
ntfy         nothing (free public server, or self-hosted)      contact's ntfy topic (phone app / browser push)
webhook      EmergencyConfig.webhook_url                       Slack/Discord/Teams/IFTTT/Zapier/Home Assistant...
email        DS_SMTP_HOST, DS_SMTP_PORT, DS_SMTP_USER,          contact's email address
             DS_SMTP_PASSWORD, DS_SMTP_FROM (env vars)
sms          TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN,            contact's phone number
             TWILIO_FROM (env vars, Twilio account)
telegram     TELEGRAM_BOT_TOKEN (env var, free bot from        contact's Telegram chat ID
             @BotFather)

Secrets are only read from environment variables (or a local .env file that
is git-ignored), never from the settings file or the browser.

Only the standard library is used (urllib, smtplib), so nothing extra must be
installed.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import smtplib
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Dict, List, Optional

log = logging.getLogger(__name__)
TIMEOUT_S = 10


@dataclass
class Message:
    title: str
    body: str
    urgent: bool = True
    location_url: str = ""


@dataclass
class Result:
    channel: str
    target: str
    ok: bool
    detail: str

    def to_dict(self) -> dict:
        return {"channel": self.channel, "target": self.target, "ok": self.ok, "detail": self.detail}


def load_dotenv(path: Path) -> None:
    """Minimal KEY=VALUE loader for a local .env file (does not override real env vars)."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _http(url: str, data: bytes, headers: Dict[str, str]) -> str:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            return f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        body = exc.read(300).decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {exc.code}: {body}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"network error: {exc.reason}") from None


class Channel:
    name = "base"

    def configured(self) -> bool:
        return False

    def status(self) -> str:
        return "ready" if self.configured() else "not configured"

    def target_for(self, contact: dict) -> str:
        return ""

    def send(self, contact: dict, msg: Message) -> Result:
        raise NotImplementedError


class NtfyChannel(Channel):
    name = "ntfy"

    def __init__(self, server: str):
        self.server = server.rstrip("/")

    def configured(self) -> bool:
        return bool(self.server)

    def target_for(self, contact: dict) -> str:
        return (contact.get("ntfy_topic") or "").strip()

    def send(self, contact: dict, msg: Message) -> Result:
        topic = self.target_for(contact)
        headers = {"Title": msg.title.encode("ascii", "replace").decode(), "Tags": "rotating_light,car",
                   "Priority": "urgent" if msg.urgent else "default"}
        if msg.location_url:
            headers["Click"] = msg.location_url
            headers["Actions"] = f"view, Open location, {msg.location_url}"
        detail = _http(f"{self.server}/{urllib.parse.quote(topic)}", msg.body.encode("utf-8"), headers)
        return Result(self.name, topic, True, detail)


class WebhookChannel(Channel):
    name = "webhook"

    def __init__(self, url: str):
        self.url = url.strip()

    def configured(self) -> bool:
        return self.url.startswith(("http://", "https://"))

    def target_for(self, contact: dict) -> str:
        return "webhook" if self.configured() else ""

    def send(self, contact: dict, msg: Message) -> Result:
        payload = {"text": f"*{msg.title}*\n{msg.body}", "content": f"**{msg.title}**\n{msg.body}",
                   "title": msg.title, "message": msg.body, "urgent": msg.urgent,
                   "location_url": msg.location_url, "contact": contact.get("name", ""), "source": "Aperta"}
        detail = _http(self.url, json.dumps(payload).encode(), {"Content-Type": "application/json"})
        return Result(self.name, "webhook", True, detail)


class EmailChannel(Channel):
    name = "email"

    def __init__(self):
        e = os.environ
        self.host = e.get("DS_SMTP_HOST", "")
        self.port = int(e.get("DS_SMTP_PORT", "587") or 587)
        self.user = e.get("DS_SMTP_USER", "")
        self.password = e.get("DS_SMTP_PASSWORD", "")
        self.sender = e.get("DS_SMTP_FROM", "") or self.user

    def configured(self) -> bool:
        return bool(self.host and self.sender)

    def status(self) -> str:
        return "ready" if self.configured() else "not configured (set DS_SMTP_HOST, DS_SMTP_FROM ...)"

    def target_for(self, contact: dict) -> str:
        return (contact.get("email") or "").strip()

    def send(self, contact: dict, msg: Message) -> Result:
        to = self.target_for(contact)
        em = EmailMessage()
        em["Subject"], em["From"], em["To"] = msg.title, self.sender, to
        if msg.urgent:
            em["X-Priority"] = "1"
        em.set_content(msg.body)
        ctx = ssl.create_default_context()
        if self.port == 465:
            with smtplib.SMTP_SSL(self.host, self.port, timeout=TIMEOUT_S, context=ctx) as s:
                if self.user:
                    s.login(self.user, self.password)
                s.send_message(em)
        else:
            with smtplib.SMTP(self.host, self.port, timeout=TIMEOUT_S) as s:
                s.starttls(context=ctx)
                if self.user:
                    s.login(self.user, self.password)
                s.send_message(em)
        return Result(self.name, to, True, "sent")


class TwilioSmsChannel(Channel):
    name = "sms"

    def __init__(self):
        e = os.environ
        self.sid = e.get("TWILIO_ACCOUNT_SID", "")
        self.token = e.get("TWILIO_AUTH_TOKEN", "")
        self.sender = e.get("TWILIO_FROM", "")

    def configured(self) -> bool:
        return bool(self.sid and self.token and self.sender)

    def status(self) -> str:
        return "ready" if self.configured() else "not configured (Twilio account: set TWILIO_* env vars)"

    def target_for(self, contact: dict) -> str:
        return (contact.get("phone") or "").strip()

    def send(self, contact: dict, msg: Message) -> Result:
        to = self.target_for(contact)
        body = f"{msg.title}\n{msg.body}"[:1500]
        data = urllib.parse.urlencode({"To": to, "From": self.sender, "Body": body}).encode()
        auth = base64.b64encode(f"{self.sid}:{self.token}".encode()).decode()
        detail = _http(f"https://api.twilio.com/2010-04-01/Accounts/{self.sid}/Messages.json", data,
                       {"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"})
        return Result(self.name, to, True, detail)


class TelegramChannel(Channel):
    """Free phone alerts through a Telegram bot (create one with @BotFather).

    Each contact opens the bot and presses Start once (a bot cannot message
    someone first), then their numeric chat ID goes in the contact form."""
    name = "telegram"

    def __init__(self):
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()

    def configured(self) -> bool:
        return bool(self.token)

    def status(self) -> str:
        return "ready" if self.configured() else "not configured (free: create a bot with @BotFather, set TELEGRAM_BOT_TOKEN)"

    def target_for(self, contact: dict) -> str:
        return (contact.get("telegram_chat_id") or "").strip()

    def send(self, contact: dict, msg: Message) -> Result:
        chat = self.target_for(contact)
        text = f"\U0001F6A8 {msg.title}\n{msg.body}"
        if msg.location_url and msg.location_url not in msg.body:
            text += f"\n{msg.location_url}"
        data = json.dumps({"chat_id": chat, "text": text[:4000], "disable_notification": not msg.urgent}).encode()
        try:
            detail = _http(f"https://api.telegram.org/bot{self.token}/sendMessage", data,
                           {"Content-Type": "application/json"})
        except RuntimeError as exc:   # never echo the bot token back in logs or the dashboard
            raise RuntimeError(str(exc).replace(self.token, "***")) from None
        return Result(self.name, chat, True, detail)


def build_channels(ntfy_server: str, webhook_url: str) -> List[Channel]:
    return [NtfyChannel(ntfy_server), WebhookChannel(webhook_url), EmailChannel(), TwilioSmsChannel(),
            TelegramChannel()]


def dispatch(channels: List[Channel], contacts: List[dict], msg: Message) -> List[Result]:
    """Send `msg` to every contact on every configured channel they have an address for.

    All deliveries run in parallel, so one slow or unreachable service (each
    has a 10 s timeout) never delays the others. The webhook is sent once (it
    is not per contact). Failures are returned, never raised. Results keep a
    stable channel-then-contact order."""
    jobs = []
    webhook_done = False
    for ch in channels:
        try:
            if not ch.configured():
                continue
        except Exception as exc:  # noqa: BLE001 - a broken channel must not stop the others
            log.warning("Channel %s unusable: %s", getattr(ch, "name", "?"), exc)
            continue
        if isinstance(ch, WebhookChannel):
            if webhook_done:
                continue
            webhook_done = True
            targets = [{"name": "all contacts"}]
        else:
            targets = [c for c in contacts if ch.target_for(c)]
        jobs.extend((ch, c) for c in targets)
    if not jobs:
        return []

    def run(job) -> Result:
        ch, contact = job
        try:
            return ch.send(contact, msg)
        except Exception as exc:  # noqa: BLE001
            log.warning("Emergency notification via %s failed: %s", ch.name, exc)
            return Result(ch.name, ch.target_for(contact), False, str(exc)[:300])

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(16, len(jobs)), thread_name_prefix="notify") as pool:
        return list(pool.map(run, jobs))
