"""
privacy.py - Data controls: what is stored, automatic retention, deletion.

Everything Aperta stores is local to this computer:

    data/driver_monitor.db      sessions, measurements, incidents, responses, recoveries, emergency log
    data/incidents/             incident snapshots and black-box clips
    data/driver_profiles.json   learned per-driver levels (numbers only)
    data/emergency_contacts.json
    data/uploads/               videos uploaded for testing

Data leaves the computer only (a) in an emergency alert to the driver's own
contacts (with location if shared), and (b) when the driver presses "Find a
place to stop" (rounded position to OpenStreetMap). Browser speech
recognition, if the driver turns it on, is processed by the browser.
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Dict, List


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    if path.is_dir():
        return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    return 0


def overview(engine, cfg, upload_dir: Path) -> dict:
    lg = engine.logger
    q = lambda sql: (lg._exec(sql, fetch="one") or {}) if lg else {}
    db = Path(cfg.storage.db_path)
    db_bytes = sum(_size(Path(str(db) + suffix)) for suffix in ("", "-wal", "-shm"))
    return {
        "local_only": cfg.server.host in ("127.0.0.1", "localhost", "::1"),
        "host": cfg.server.host,
        "counts": {
            "sessions": q("SELECT COUNT(*) AS n FROM sessions WHERE COALESCE(simulated,0)=0").get("n", 0),
            "simulated_sessions": q("SELECT COUNT(*) AS n FROM sessions WHERE simulated=1").get("n", 0),
            "incidents": q("SELECT COUNT(*) AS n FROM events").get("n", 0),
            "snapshots": q("SELECT COUNT(*) AS n FROM snapshots").get("n", 0),
            "clips": q("SELECT COUNT(*) AS n FROM clips").get("n", 0),
            "measurements": q("SELECT COUNT(*) AS n FROM metrics").get("n", 0),
            "profiles": len(engine.profiles.list()),
            "contacts": len(engine.contacts.all()),
        },
        "bytes": {"database": db_bytes, "media": _size(Path(cfg.storage.incidents_dir)), "uploads": _size(upload_dir)},
        "retention_days": cfg.privacy.retention_days,
        "capture": {"snapshots": cfg.incidents.capture_snapshots, "clips": cfg.incidents.capture_clips,
                    "raw_frames": cfg.incidents.save_raw_frames},
        "leaves_computer": [
            "Emergency alerts to your own contacts (with location only if you share it)",
            "\"Find a place to stop\": your position rounded to ~100 m, sent to OpenStreetMap - only when you press it",
            "Hands-free replies (if turned on): audio processed by your browser's speech service",
        ],
    }


def delete_sessions(engine, session_ids: List[int]) -> int:
    n = 0
    for sid in session_ids:
        if engine.running and engine.session_id == sid:
            continue
        if engine.logger.delete_session(sid):
            engine.incidents.delete_session(sid)
            n += 1
    return n


def apply_retention(engine, days: int) -> int:
    """Delete real and simulated sessions older than `days` (0 = keep forever)."""
    if not days or engine.logger is None:
        return 0
    cutoff = time.time() - days * 86400
    rows = engine.logger._exec("SELECT id FROM sessions WHERE started_at < ? AND status != 'running'",
                               (cutoff,), fetch="all") or []
    return delete_sessions(engine, [r["id"] for r in rows])


def delete_simulated(engine) -> int:
    rows = engine.logger._exec("SELECT id FROM sessions WHERE simulated=1", fetch="all") or []
    return delete_sessions(engine, [r["id"] for r in rows])


def delete_all(engine, upload_dir: Path, sessions: bool, profiles: bool, contacts: bool, uploads: bool) -> Dict[str, int]:
    if engine.running:
        raise RuntimeError("Stop the session first")
    out = {}
    if sessions:
        rows = engine.logger._exec("SELECT id FROM sessions", fetch="all") or []
        out["sessions"] = delete_sessions(engine, [r["id"] for r in rows])
        engine.logger._exec("DELETE FROM emergency_log")
        shutil.rmtree(engine.incidents.root, ignore_errors=True)
        engine.logger._exec("VACUUM")
    if profiles:
        out["profiles"] = engine.profiles.delete_all()
    if contacts:
        ids = [c["id"] for c in engine.contacts.all()]
        out["contacts"] = sum(1 for cid in ids if engine.contacts.delete(cid))
    if uploads:
        n = sum(1 for p in Path(upload_dir).glob("*") if p.is_file())
        shutil.rmtree(upload_dir, ignore_errors=True)
        out["uploads"] = n
    return out
