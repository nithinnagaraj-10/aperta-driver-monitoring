"""
logger.py - SQLite storage for sessions, events and metric samples, plus CSV export.

Privacy: continuous video is never stored. Measurements, events and - if
incident capture is enabled - one JPEG snapshot per incident start /
escalation are stored locally (data/incidents/). Deleting a session deletes
its snapshots too.

Schema changes are additive: new columns/tables are added to an existing
database on start-up, so earlier sessions remain readable.

Robustness: every database call is wrapped so that a database failure (disk
full, locked file, read-only folder) is logged and reported through
`healthy` / `last_error` but never stops the monitoring loop.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at       REAL NOT NULL,
    ended_at         REAL,
    driver_label     TEXT,
    source           TEXT,
    status           TEXT NOT NULL DEFAULT 'running',  -- running | completed | interrupted
    frames_processed INTEGER DEFAULT 0,
    avg_fps          REAL,
    calibration_json TEXT,
    config_json      TEXT,
    notes            TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id     INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    event_type     TEXT NOT NULL,
    severity       TEXT NOT NULL,
    started_at     REAL NOT NULL,
    ended_at       REAL,
    duration_s     REAL,
    evidence_json  TEXT
);
CREATE TABLE IF NOT EXISTS metrics (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id    INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    ts            REAL NOT NULL,
    face_present  INTEGER,
    ear           REAL,
    mar           REAL,
    yaw           REAL,
    pitch         REAL,
    perclos       REAL,
    fatigue_index REAL,
    attention     REAL,
    fps           REAL
);
CREATE TABLE IF NOT EXISTS snapshots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    event_id    INTEGER REFERENCES events(id) ON DELETE CASCADE,
    ts          REAL NOT NULL,
    kind        TEXT NOT NULL,            -- started | escalated | emergency
    event_type  TEXT,
    severity    TEXT,
    path        TEXT NOT NULL,            -- annotated JPEG, relative to the incidents dir
    raw_path    TEXT                      -- optional un-annotated JPEG
);
CREATE TABLE IF NOT EXISTS clips (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    event_id    INTEGER,
    ts          REAL NOT NULL,            -- incident moment (frame times are relative to it)
    kind        TEXT NOT NULL,
    event_type  TEXT,
    severity    TEXT,
    dir         TEXT NOT NULL,            -- relative to the incidents dir
    frames      INTEGER,
    fps         REAL,
    times_json  TEXT
);
CREATE TABLE IF NOT EXISTS emergency_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER REFERENCES sessions(id) ON DELETE CASCADE,
    ts          REAL NOT NULL,
    stage       TEXT NOT NULL,            -- countdown | cancelled | dispatched | notify | all_clear | vehicle | test
    channel     TEXT,
    target      TEXT,
    ok          INTEGER,
    detail      TEXT
);
CREATE TABLE IF NOT EXISTS alert_responses (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id      INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    event_id        INTEGER,
    event_type      TEXT NOT NULL,
    level           TEXT,
    peak_level      TEXT,
    started_at      REAL NOT NULL,
    response_s      REAL,
    outcome         TEXT,                 -- acknowledged | self_corrected | unresolved
    ignored         INTEGER,
    escalated       INTEGER,
    relapsed        INTEGER,
    safety_before   REAL,
    safety_after    REAL,
    improved        INTEGER
);
CREATE TABLE IF NOT EXISTS recoveries (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id   INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL,           -- fatigue | distraction | emergency
    started_at   REAL NOT NULL,           -- episode began
    recovered_at REAL NOT NULL,           -- sustained normal behaviour reached
    duration_s   REAL,
    resets       INTEGER                  -- lapses during recovery
);
CREATE INDEX IF NOT EXISTS idx_responses_session ON alert_responses(session_id, started_at);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id, started_at);
CREATE INDEX IF NOT EXISTS idx_metrics_session ON metrics(session_id, ts);
CREATE INDEX IF NOT EXISTS idx_snapshots_session ON snapshots(session_id, ts);
"""

# Columns added after the first release: (table, column, type).
MIGRATIONS = [
    ("events", "risk_score", "REAL"),
    ("events", "risk_level", "TEXT"),
    ("events", "peak_level", "TEXT"),
    ("metrics", "left_ear", "REAL"),
    ("metrics", "right_ear", "REAL"),
    ("metrics", "openness", "REAL"),
    ("metrics", "blink_score", "REAL"),
    ("metrics", "eyes_closed", "INTEGER"),
    ("metrics", "brightness", "REAL"),
    ("metrics", "risk_score", "REAL"),
    ("metrics", "alert_level", "TEXT"),
    ("sessions", "risk_score", "REAL"),
    ("sessions", "risk_level", "TEXT"),
    ("sessions", "simulated", "INTEGER DEFAULT 0"),
    ("metrics", "reliability", "REAL"),
    ("metrics", "latency_ms", "REAL"),
]

EVENT_CSV_FIELDS = ["event_id", "session_id", "driver_label", "event_type", "severity",
                    "started_at", "ended_at", "duration_s", "evidence", "peak_level", "risk_score", "risk_level"]
METRIC_FIELDS = ["face_present", "ear", "left_ear", "right_ear", "openness", "blink_score", "eyes_closed",
                 "mar", "yaw", "pitch", "perclos", "fatigue_index", "attention", "risk_score", "alert_level",
                 "brightness", "reliability", "latency_ms", "fps"]
SNAPSHOT_CSV_FIELDS = ["snapshot_id", "session_id", "event_id", "timestamp", "kind", "event_type",
                       "severity", "image", "raw_image"]


def iso(ts: Optional[float]) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds") if ts else ""


class EventLogger:
    def __init__(self, db_path: str):
        self.db_path = str(db_path)
        self.healthy = True
        self.last_error = ""
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._connect()

    # ---------------------------------------------------------- internals
    def _connect(self) -> None:
        try:
            if self.db_path != ":memory:":
                Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=5)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            if self.db_path != ":memory:":
                conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            for table, col, typ in MIGRATIONS:
                have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
                if col not in have:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
            # Sessions left 'running' by a crash or power cut are marked interrupted.
            conn.execute("UPDATE sessions SET status='interrupted' WHERE status='running'")
            conn.commit()
            self._conn = conn
            self.healthy, self.last_error = True, ""
        except (sqlite3.Error, OSError) as exc:
            self._fail(exc)

    def _fail(self, exc: Exception) -> None:
        self.healthy = False
        self.last_error = f"{type(exc).__name__}: {exc}"
        log.error("Database error: %s", self.last_error)

    def _exec(self, sql: str, params: tuple = (), fetch: str = "") -> Any:
        with self._lock:
            if self._conn is None:
                self._connect()
                if self._conn is None:
                    return None
            try:
                cur = self._conn.execute(sql, params)
                if fetch == "all":
                    return [dict(r) for r in cur.fetchall()]
                if fetch == "one":
                    r = cur.fetchone()
                    return dict(r) if r else None
                self._conn.commit()
                if not self.healthy:
                    self.healthy, self.last_error = True, ""
                # INSERT -> new row id; UPDATE/DELETE -> number of rows affected.
                return cur.lastrowid if sql.lstrip().upper().startswith("INSERT") else cur.rowcount
            except sqlite3.Error as exc:
                self._fail(exc)
                return None

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    # ----------------------------------------------------------- sessions
    def start_session(self, driver_label: str, source: str, config: dict,
                      calibration: Optional[dict] = None, simulated: bool = False) -> Optional[int]:
        return self._exec(
            "INSERT INTO sessions (started_at, driver_label, source, status, config_json, calibration_json, simulated) "
            "VALUES (?, ?, ?, 'running', ?, ?, ?)",
            (time.time(), driver_label, source, json.dumps(config),
             json.dumps(calibration) if calibration else None, int(simulated)))

    def update_calibration(self, session_id: int, calibration: dict) -> None:
        self._exec("UPDATE sessions SET calibration_json=? WHERE id=?", (json.dumps(calibration), session_id))

    def end_session(self, session_id: int, frames: int, avg_fps: float, status: str = "completed",
                    notes: str = "") -> None:
        self._exec("UPDATE sessions SET ended_at=?, frames_processed=?, avg_fps=?, status=?, notes=? WHERE id=?",
                   (time.time(), frames, round(avg_fps, 2), status, notes, session_id))

    def list_sessions(self, limit: int = 50) -> List[dict]:
        rows = self._exec(
            "SELECT s.*, (SELECT COUNT(*) FROM events e WHERE e.session_id = s.id) AS event_count, "
            "(SELECT MAX(ts) FROM metrics m WHERE m.session_id = s.id) AS last_sample "
            "FROM sessions s ORDER BY s.id DESC LIMIT ?", (limit,), fetch="all") or []
        for r in rows:
            r.pop("config_json", None)
            r["calibration"] = json.loads(r.pop("calibration_json") or "null")
            r["duration_s"] = round(self._end_time(r, r.pop("last_sample")) - r["started_at"], 1)
        return rows

    @staticmethod
    def _end_time(session: dict, last_sample: Optional[float]) -> float:
        """End of a session. A session that crashed has no ended_at: use its last
        measurement instead of 'now', otherwise it looks hundreds of hours long."""
        if session.get("ended_at"):
            return session["ended_at"]
        if session.get("status") == "running":
            return time.time()
        return last_sample or session["started_at"]

    def get_session(self, session_id: int) -> Optional[dict]:
        row = self._exec("SELECT * FROM sessions WHERE id=?", (session_id,), fetch="one")
        if row:
            row["config"] = json.loads(row.pop("config_json") or "{}")
            row["calibration"] = json.loads(row.pop("calibration_json") or "null")
        return row

    def delete_session(self, session_id: int) -> bool:
        return bool(self._exec("DELETE FROM sessions WHERE id=?", (session_id,)))

    def set_session_risk(self, session_id: int, score: float, level: str) -> None:
        self._exec("UPDATE sessions SET risk_score=?, risk_level=? WHERE id=?", (score, level, session_id))

    # ------------------------------------------------------------- events
    def open_event(self, session_id: int, event_type: str, severity: str, started_at: float,
                   evidence: dict) -> Optional[int]:
        return self._exec(
            "INSERT INTO events (session_id, event_type, severity, started_at, evidence_json) VALUES (?,?,?,?,?)",
            (session_id, event_type, severity, started_at, json.dumps(evidence)))

    def update_event(self, event_id: int, severity: str, evidence: dict, peak_level: Optional[str] = None) -> None:
        self._exec("UPDATE events SET severity=?, evidence_json=?, peak_level=COALESCE(?, peak_level) WHERE id=?",
                   (severity, json.dumps(evidence), peak_level, event_id))

    def close_event(self, event_id: int, ended_at: float, duration_s: float, severity: str,
                    evidence: dict, peak_level: Optional[str] = None, risk_score: Optional[float] = None,
                    risk_level: Optional[str] = None) -> None:
        self._exec("UPDATE events SET ended_at=?, duration_s=?, severity=?, evidence_json=?, "
                   "peak_level=COALESCE(?, peak_level), risk_score=?, risk_level=? WHERE id=?",
                   (ended_at, round(duration_s, 3), severity, json.dumps(evidence), peak_level,
                    risk_score, risk_level, event_id))

    def recent_events(self, session_id: Optional[int] = None, limit: int = 50) -> List[dict]:
        if session_id is None:
            rows = self._exec("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,), fetch="all")
        else:
            rows = self._exec("SELECT * FROM events WHERE session_id=? ORDER BY id DESC LIMIT ?",
                              (session_id, limit), fetch="all")
        rows = rows or []
        for r in rows:
            r["evidence"] = json.loads(r.pop("evidence_json") or "{}")
        return rows

    # ---------------------------------------------------------- snapshots
    def add_snapshot(self, session_id: int, event_id: Optional[int], ts: float, kind: str,
                     event_type: str, severity: str, path: str, raw_path: Optional[str] = None) -> Optional[int]:
        return self._exec(
            "INSERT INTO snapshots (session_id, event_id, ts, kind, event_type, severity, path, raw_path) "
            "VALUES (?,?,?,?,?,?,?,?)", (session_id, event_id, ts, kind, event_type, severity, path, raw_path))

    def snapshots_for(self, session_id: int) -> List[dict]:
        return self._exec("SELECT * FROM snapshots WHERE session_id=? ORDER BY ts", (session_id,), fetch="all") or []

    def get_snapshot(self, snapshot_id: int) -> Optional[dict]:
        return self._exec("SELECT * FROM snapshots WHERE id=?", (snapshot_id,), fetch="one")

    def add_clip(self, session_id: int, event_id: Optional[int], ts: float, kind: str, event_type: str,
                 severity: str, rel_dir: str, frames: int, fps: float, times: list) -> Optional[int]:
        return self._exec("INSERT INTO clips (session_id, event_id, ts, kind, event_type, severity, dir, frames, fps, "
                          "times_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
                          (session_id, event_id, ts, kind, event_type, severity, rel_dir, frames, fps, json.dumps(times)))

    def clips_for(self, session_id: int) -> List[dict]:
        rows = self._exec("SELECT * FROM clips WHERE session_id=? ORDER BY ts", (session_id,), fetch="all") or []
        for r in rows:
            r["times"] = json.loads(r.pop("times_json") or "[]")
        return rows

    def get_clip(self, clip_id: int) -> Optional[dict]:
        return self._exec("SELECT * FROM clips WHERE id=?", (clip_id,), fetch="one")

    def count_snapshots(self, session_id: int) -> int:
        r = self._exec("SELECT COUNT(*) AS n FROM snapshots WHERE session_id=?", (session_id,), fetch="one")
        return int(r["n"]) if r else 0

    # ---------------------------------------------------- alert responses
    def add_response(self, session_id: int, r: dict) -> None:
        b = lambda v: None if v is None else int(bool(v))
        self._exec("INSERT INTO alert_responses (session_id, event_id, event_type, level, peak_level, started_at, "
                   "response_s, outcome, ignored, escalated, relapsed, safety_before, safety_after, improved) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (session_id, r.get("db_event_id"), r["event_type"], r.get("level"), r.get("peak_level"),
                    r["started_wall"], r.get("response_s"), r.get("outcome"), b(r.get("ignored")),
                    b(r.get("escalated")), b(r.get("relapsed")), r.get("safety_before"), r.get("safety_after"),
                    b(r.get("improved"))))

    def responses_for(self, session_id: Optional[int] = None) -> List[dict]:
        if session_id is None:
            return self._exec("SELECT * FROM alert_responses ORDER BY started_at", fetch="all") or []
        return self._exec("SELECT * FROM alert_responses WHERE session_id=? ORDER BY started_at",
                          (session_id,), fetch="all") or []

    def add_recovery(self, session_id: int, kind: str, started_at: float, recovered_at: float, resets: int) -> None:
        self._exec("INSERT INTO recoveries (session_id, kind, started_at, recovered_at, duration_s, resets) "
                   "VALUES (?,?,?,?,?,?)", (session_id, kind, started_at, recovered_at,
                                             round(recovered_at - started_at, 1), resets))

    def recoveries_for(self, session_id: Optional[int] = None) -> List[dict]:
        if session_id is None:
            return self._exec("SELECT * FROM recoveries ORDER BY started_at", fetch="all") or []
        return self._exec("SELECT * FROM recoveries WHERE session_id=? ORDER BY started_at",
                          (session_id,), fetch="all") or []

    # ----------------------------------------------------- emergency log
    def log_emergency(self, session_id: Optional[int], stage: str, channel: str = "", target: str = "",
                      ok: Optional[bool] = None, detail: str = "", ts: Optional[float] = None) -> None:
        self._exec("INSERT INTO emergency_log (session_id, ts, stage, channel, target, ok, detail) "
                   "VALUES (?,?,?,?,?,?,?)",
                   (session_id, ts or time.time(), stage, channel, target, None if ok is None else int(ok), detail[:1000]))

    def emergency_log(self, session_id: Optional[int] = None, limit: int = 100) -> List[dict]:
        if session_id is None:
            return self._exec("SELECT * FROM emergency_log ORDER BY id DESC LIMIT ?", (limit,), fetch="all") or []
        return self._exec("SELECT * FROM emergency_log WHERE session_id=? ORDER BY id DESC LIMIT ?",
                          (session_id, limit), fetch="all") or []

    # ------------------------------------------------------------ metrics
    def add_metric(self, session_id: int, ts: float, values: Dict[str, Any]) -> None:
        cols = ", ".join(METRIC_FIELDS)
        marks = ", ".join("?" for _ in METRIC_FIELDS)
        self._exec(f"INSERT INTO metrics (session_id, ts, {cols}) VALUES (?, ?, {marks})",
                   (session_id, ts, *[values.get(k) for k in METRIC_FIELDS]))

    def metrics_for(self, session_id: int, max_points: Optional[int] = 600) -> List[dict]:
        rows = self._exec("SELECT * FROM metrics WHERE session_id=? ORDER BY ts", (session_id,), fetch="all") or []
        if max_points and len(rows) > max_points:   # down-sample for charts
            step = len(rows) / max_points
            rows = [rows[int(i * step)] for i in range(max_points)]
        return rows

    # ------------------------------------------------------------ summary
    def session_summary(self, session_id: int) -> Optional[dict]:
        session = self.get_session(session_id)
        if session is None:
            return None
        by_type = self._exec(
            "SELECT event_type, COUNT(*) AS count, COALESCE(SUM(duration_s),0) AS total_s, "
            "COALESCE(MAX(duration_s),0) AS longest_s FROM events WHERE session_id=? GROUP BY event_type",
            (session_id,), fetch="all") or []
        agg = self._exec(
            "SELECT COUNT(*) AS samples, AVG(ear) AS avg_ear, AVG(perclos) AS avg_perclos, "
            "MAX(fatigue_index) AS max_fatigue, AVG(attention) AS avg_attention, MIN(attention) AS min_attention, "
            "AVG(fps) AS avg_fps, AVG(face_present) AS face_visible_ratio, AVG(openness) AS avg_openness, "
            "AVG(brightness) AS avg_brightness, AVG(reliability) AS avg_reliability, AVG(latency_ms) AS avg_latency_ms, "
            "MAX(ts) AS last_sample FROM metrics WHERE session_id=?",
            (session_id,), fetch="one") or {}
        end = self._end_time(session, agg.get("last_sample"))
        hours = max((end - session["started_at"]) / 3600.0, 1e-9)
        alarms = sum(r["count"] for r in by_type if r["event_type"] != "CAMERA_UNAVAILABLE")
        return {
            "session": session,
            "duration_s": round(end - session["started_at"], 1),
            "events_by_type": by_type,
            "total_events": sum(r["count"] for r in by_type),
            "alerts_per_hour": round(alarms / hours, 1),
            "snapshot_count": self.count_snapshots(session_id),
            "metrics": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in agg.items() if k != "last_sample"},
        }

    # ---------------------------------------------------------------- CSV
    def export_events_csv(self, session_id: Optional[int] = None) -> str:
        sql = ("SELECT e.*, s.driver_label FROM events e JOIN sessions s ON s.id = e.session_id "
               + ("WHERE e.session_id=? " if session_id is not None else "") + "ORDER BY e.started_at")
        rows = self._exec(sql, (session_id,) if session_id is not None else (), fetch="all") or []
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(EVENT_CSV_FIELDS)
        for r in rows:
            w.writerow([r["id"], r["session_id"], r["driver_label"], r["event_type"], r["severity"],
                        iso(r["started_at"]), iso(r["ended_at"]),
                        "" if r["duration_s"] is None else r["duration_s"], r["evidence_json"] or "{}",
                        r.get("peak_level") or "", "" if r.get("risk_score") is None else r["risk_score"],
                        r.get("risk_level") or ""])
        return buf.getvalue()

    def export_snapshots_csv(self, session_id: int) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(SNAPSHOT_CSV_FIELDS)
        for r in self.snapshots_for(session_id):
            w.writerow([r["id"], r["session_id"], r["event_id"], iso(r["ts"]), r["kind"], r["event_type"],
                        r["severity"], r["path"], r["raw_path"] or ""])
        return buf.getvalue()

    def export_session_json(self, session_id: int) -> Optional[dict]:
        """Everything recorded for a session as one JSON-serialisable document."""
        summary = self.session_summary(session_id)
        if summary is None:
            return None
        return {"format": "aperta-session/2", "exported_at": time.time(), "summary": summary,
                "events": self.recent_events(session_id, 100000)[::-1],
                "snapshots": self.snapshots_for(session_id),
                "alert_responses": self.responses_for(session_id),
                "recoveries": self.recoveries_for(session_id),
                "metrics": self.metrics_for(session_id, max_points=None),
                "emergency_log": self.emergency_log(session_id, 1000)[::-1]}

    def export_metrics_csv(self, session_id: int) -> str:
        rows = self._exec("SELECT * FROM metrics WHERE session_id=? ORDER BY ts", (session_id,), fetch="all") or []
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["timestamp"] + METRIC_FIELDS)
        for r in rows:
            w.writerow([datetime.fromtimestamp(r["ts"]).isoformat(timespec="milliseconds")]
                       + [r[k] for k in METRIC_FIELDS])
        return buf.getvalue()
