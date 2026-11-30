"""
dashboard.py - Local web backend (Flask) for the live dashboard.

The browser UI in web/ talks to these endpoints:

  GET  /                          dashboard page
  GET  /video_feed                live annotated video (MJPEG)
  GET  /api/stream                live status (Server-Sent Events, ~10/s)
  GET  /api/status                one status snapshot (JSON)
  GET  /api/health                server / model / database health
  POST /api/session/start         {"source": "0" | "path/to/video.mp4", "driver": "Name"}
  POST /api/session/stop
  POST /api/upload                multipart video upload for safe offline testing
  POST /api/calibrate             start 4-second neutral-pose / open-eye calibration
  POST /api/calibrate/clear
  POST /api/alarm/ack             mute the alarm for ack_silence_s
  GET  /api/events                ?session_id=&limit=
  GET  /api/sessions              session history
  GET  /api/sessions/<id>         summary + metrics timeline
  DELETE /api/sessions/<id>       delete a session and its data (privacy)
  GET  /api/export/events.csv     ?session_id= (optional)
  GET  /api/export/metrics.csv    ?session_id=
  GET/PUT /api/settings           read / update tunable thresholds
  POST /api/models/reload         reload models after downloading them

  GET  /api/sessions/<id>/review          summary + risk analysis + incident snapshots
  GET  /api/sessions/<id>/report.pdf      professional PDF report
  GET  /api/snapshots/<id>.jpg            one incident snapshot
  GET  /api/export/session/<id>.json      everything recorded for a session (JSON)
  GET  /api/export/incidents.csv          ?session_id=  snapshot index
  GET  /api/export/dataset.zip            ?session_id= (optional) ML-ready dataset bundle

  GET  /api/emergency                     workflow state, channels, vehicle capabilities, log
  GET/POST /api/emergency/contacts        list / add contact;  PUT/DELETE /api/emergency/contacts/<id>
  POST /api/emergency/cancel              "I'm OK" during the countdown
  POST /api/emergency/sos                 driver asks for help now (skips the countdown)
  POST /api/emergency/all-clear           tell contacts the driver is OK
  POST /api/emergency/test                send a clearly-labelled test notification
  POST /api/location                      browser GPS fix {lat, lon, accuracy, speed, heading}

The server binds to 127.0.0.1 by default, so nothing is reachable from the
network and no video ever leaves the computer.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import time
import uuid
import zipfile
from urllib.parse import urlsplit
from datetime import datetime
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_file, send_from_directory, stream_with_context

from camera import CameraUnavailableError
from config import DATA_DIR, SETTINGS_FILE, WEB_DIR, AppConfig
from engine import MonitoringEngine
from logger import METRIC_FIELDS, iso
from responses import summarize as summarize_responses
from risk import analyse_session

log = logging.getLogger(__name__)

UPLOAD_DIR = DATA_DIR / "uploads"
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}
MAX_UPLOAD_MB = 500
LOCAL_HOSTNAMES = {"localhost", "127.0.0.1", "::1"}
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def create_app(engine: MonitoringEngine, cfg: AppConfig, settings_path: Path = SETTINGS_FILE,
               upload_dir: Path = UPLOAD_DIR) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024
    logger = engine.logger

    def error(msg: str, code: int = 400):
        return jsonify({"ok": False, "error": msg}), code

    def arg_int(name: str, default=None, lo: int = -1_000_000_000, hi: int = 1_000_000_000):
        """Integer query parameter, or `default` when missing, malformed or out of range."""
        v = request.args.get(name, type=int)
        return v if v is not None and lo <= v <= hi else default

    def json_body() -> dict:
        """The request's JSON object, or {} for a missing, invalid or non-object body."""
        body = request.get_json(silent=True)
        return body if isinstance(body, dict) else {}

    # ------------------------------------------------------------ pages
    @app.get("/")
    def index():
        return send_from_directory(WEB_DIR, "index.html")

    @app.get("/static/<path:name>")
    def static_files(name):
        return send_from_directory(WEB_DIR, name)

    # ------------------------------------------------------- live data
    @app.get("/video_feed")
    def video_feed():
        interval = 1.0 / max(1, cfg.server.stream_fps)

        def gen():
            last, last_t = None, 0.0
            while True:
                jpg = engine.get_jpeg()
                # Browsers paint a multipart part only when the next one starts, so an
                # unchanged frame (idle placeholder) is re-sent about once a second.
                if jpg and (jpg is not last or time.monotonic() - last_t > 1.0):
                    last, last_t = jpg, time.monotonic()
                    yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                           + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
                time.sleep(interval)

        return Response(stream_with_context(gen()), mimetype="multipart/x-mixed-replace; boundary=frame",
                        headers={"Cache-Control": "no-store"})

    @app.get("/api/stream")
    def stream():
        def gen():
            version = -1
            last_sent = 0.0
            yield "retry: 2000\n\n"
            while True:
                version = engine.wait_for_update(version, timeout=1.0)
                now = time.monotonic()
                if now - last_sent < 0.1:
                    time.sleep(0.1 - (now - last_sent))
                last_sent = time.monotonic()
                yield f"data: {json.dumps(engine.get_status())}\n\n"

        return Response(stream_with_context(gen()), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.get("/api/status")
    def status():
        return jsonify(engine.get_status())

    @app.get("/api/health")
    def health():
        s = engine.get_status()
        return jsonify({"ok": True, "models": s["models"], "db": s["db"], "running": s["running"]})

    # --------------------------------------------------------- session
    @app.post("/api/session/start")
    def start_session():
        body = json_body()
        source = str(body.get("source", "") or cfg.camera.source).strip()
        driver = str(body.get("driver", "") or "Driver")
        try:
            info = engine.start_session(source, driver)
        except CameraUnavailableError as exc:
            return error(str(exc), 409)
        except RuntimeError as exc:
            return error(str(exc), 409)
        return jsonify({"ok": True, **info})

    @app.post("/api/session/stop")
    def stop_session():
        if not engine.running:
            return error("No session is running", 409)
        sid = engine.stop_session()
        return jsonify({"ok": True, "session_id": sid})

    @app.post("/api/upload")
    def upload():
        f = request.files.get("video")
        if f is None or not f.filename:
            return error("No file uploaded (form field 'video')")
        ext = Path(f.filename).suffix.lower()
        if ext not in VIDEO_EXTENSIONS:
            return error(f"Unsupported file type {ext}. Use one of: {', '.join(sorted(VIDEO_EXTENSIONS))}")
        upload_dir.mkdir(parents=True, exist_ok=True)
        dest = upload_dir / f"{uuid.uuid4().hex[:12]}{ext}"   # never trust the client's filename
        f.save(dest)
        return jsonify({"ok": True, "source": str(dest), "name": f.filename})

    @app.post("/api/calibrate")
    def calibrate():
        try:
            engine.request_calibration()
        except RuntimeError as exc:
            return error(str(exc), 409)
        return jsonify({"ok": True})

    @app.post("/api/calibrate/clear")
    def clear_calibration():
        engine.clear_calibration()
        return jsonify({"ok": True})

    @app.post("/api/alarm/ack")
    def ack():
        engine.acknowledge()
        return jsonify({"ok": True, "muted_for_s": cfg.alerts.ack_silence_s})

    # --------------------------------------------------------- history
    @app.get("/api/events")
    def events():
        sid = arg_int("session_id")
        limit = arg_int("limit", 50, 1, 1000)
        return jsonify(logger.recent_events(sid, limit) if logger else [])

    @app.get("/api/sessions")
    def sessions():
        rows = logger.list_sessions(arg_int("limit", 50, 1, 1000)) if logger else []
        for r in rows:          # sessions recorded before risk scoring existed get scored once
            if r.get("risk_score") is None and r["status"] != "running":
                summary = logger.session_summary(r["id"])
                if summary:
                    a = analyse_session(summary, logger.recent_events(r["id"], 100000),
                                        logger.metrics_for(r["id"], max_points=None))
                    logger.set_session_risk(r["id"], a["score"], a["level"])
                    r["risk_score"], r["risk_level"] = a["score"], a["level"]
        return jsonify(rows)

    @app.get("/api/sessions/<int:sid>")
    def session_detail(sid: int):
        summary = logger.session_summary(sid) if logger else None
        if summary is None:
            return error("Session not found", 404)
        summary["timeline"] = logger.metrics_for(sid)
        summary["events"] = logger.recent_events(sid, 500)
        return jsonify(summary)

    @app.delete("/api/sessions/<int:sid>")
    def delete_session(sid: int):
        if engine.running and engine.session_id == sid:
            return error("Stop the session before deleting it", 409)
        if not logger or not logger.delete_session(sid):
            return error("Session not found", 404)
        engine.incidents.delete_session(sid)          # snapshots go with the session (privacy)
        return jsonify({"ok": True})

    # ------------------------------------------------- review & reports
    def snapshot_rows(sid: int):
        rows = logger.snapshots_for(sid) if logger else []
        for r in rows:
            r["url"] = f"/api/snapshots/{r['id']}.jpg"
            r["available"] = engine.incidents.resolve(r["path"]) is not None
        return rows

    @app.get("/api/sessions/<int:sid>/review")
    def session_review(sid: int):
        summary = logger.session_summary(sid) if logger else None
        if summary is None:
            return error("Session not found", 404)
        events = logger.recent_events(sid, 100000)[::-1]
        metrics = logger.metrics_for(sid, max_points=None)
        analysis = analyse_session(summary, events, metrics)
        responses = logger.responses_for(sid)
        analysis["responses"] = summarize_responses(responses)
        return jsonify({"summary": summary, "analysis": analysis, "snapshots": snapshot_rows(sid),
                        "responses": responses, "recoveries": logger.recoveries_for(sid),
                        "timeline": logger.metrics_for(sid), "events": analysis.pop("scored_events")})

    @app.get("/api/sessions/<int:sid>/blackbox")
    def session_blackbox(sid: int):
        from blackbox import build_timeline
        session = logger.get_session(sid) if logger else None
        if session is None:
            return error("Session not found", 404)
        events = logger.recent_events(sid, 100000)[::-1]
        summary = logger.session_summary(sid)
        scored = {e["id"]: e for e in analyse_session(summary, events, [])["scored_events"]}
        events = [scored.get(e["id"], e) for e in events]
        clips = logger.clips_for(sid)
        for c in clips:
            c["url"] = f"/api/clips/{c['id']}"
        return jsonify({"timeline": build_timeline(session, events, logger.snapshots_for(sid), clips,
                                                   logger.responses_for(sid), logger.recoveries_for(sid),
                                                   logger.emergency_log(sid, 1000)[::-1]),
                        "clips": clips})

    @app.get("/api/clips/<int:clip_id>/<int:index>.jpg")
    def clip_frame(clip_id: int, index: int):
        row = logger.get_clip(clip_id) if logger else None
        path = engine.incidents.clip_frame(row["dir"], index) if row else None
        if path is None:
            return error("Clip frame not found", 404)
        return send_file(path, mimetype="image/jpeg", max_age=3600)

    @app.get("/api/snapshots/<int:snap_id>.jpg")
    def snapshot(snap_id: int):
        row = logger.get_snapshot(snap_id) if logger else None
        path = engine.incidents.resolve(row["path"]) if row else None
        if path is None:
            return error("Snapshot not found", 404)
        return send_file(path, mimetype="image/jpeg", max_age=3600)

    @app.get("/api/sessions/<int:sid>/report.pdf")
    def session_report(sid: int):
        from report import ReportUnavailable, build_report
        if not logger or logger.get_session(sid) is None:
            return error("Session not found", 404)
        try:
            pdf = build_report(logger, sid, Path(cfg.storage.incidents_dir))
        except ReportUnavailable as exc:
            return error(str(exc), 501)
        except Exception as exc:
            log.exception("Report generation failed")
            return error(f"Could not build the report: {exc}", 500)
        name = f"Aperta_session_{sid}_report.pdf"
        inline = request.args.get("inline") == "1"
        return Response(pdf, mimetype="application/pdf", headers={
            "Content-Disposition": f'{"inline" if inline else "attachment"}; filename="{name}"'})

    # ------------------------------------------------------------ exports
    @app.get("/api/export/session/<int:sid>.json")
    def export_session_json(sid: int):
        data = logger.export_session_json(sid) if logger else None
        if data is None:
            return error("Session not found", 404)
        data["analysis"] = analyse_session(data["summary"], data["events"], data["metrics"])
        data["analysis"].pop("scored_events", None)
        return Response(json.dumps(data, indent=2, default=str), mimetype="application/json",
                        headers={"Content-Disposition": f'attachment; filename="session_{sid}.json"'})

    @app.get("/api/export/incidents.csv")
    def export_incidents():
        sid = arg_int("session_id")
        if not sid:
            return error("session_id is required")
        return csv_response(logger.export_snapshots_csv(sid) if logger else "", f"incidents_session_{sid}.csv")

    @app.get("/api/export/dataset.zip")
    def export_dataset():
        """ML-ready bundle: per-session metrics (time series), labelled events, snapshots and a schema README."""
        if not logger:
            return error("No database", 500)
        sid = arg_int("session_id")
        sessions = [logger.get_session(sid)] if sid else logger.list_sessions(10000)
        sessions = [s for s in sessions if s]
        if not sessions:
            return error("Session not found", 404)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("README.md", DATASET_README)
            index = io.StringIO()
            iw = csv.writer(index)
            iw.writerow(["session_id", "driver_label", "started_at", "ended_at", "status", "risk_score",
                         "risk_level", "frames_processed", "avg_fps"])
            for s in sessions:
                i = s["id"]
                iw.writerow([i, s.get("driver_label"), iso(s.get("started_at")), iso(s.get("ended_at")),
                             s.get("status"), s.get("risk_score"), s.get("risk_level"),
                             s.get("frames_processed"), s.get("avg_fps")])
                base = f"sessions/session_{i}"
                z.writestr(f"{base}/metrics.csv", _metrics_csv(logger, i))
                z.writestr(f"{base}/events.csv", logger.export_events_csv(i))
                z.writestr(f"{base}/snapshots.csv", logger.export_snapshots_csv(i))
                full = logger.export_session_json(i) or {}
                full.pop("metrics", None)
                z.writestr(f"{base}/session.json", json.dumps(full, indent=2, default=str))
                for c in logger.clips_for(i):
                    folder = engine.incidents.resolve_dir(c["dir"])
                    if folder is not None:
                        for f in sorted(folder.iterdir()):
                            z.write(f, f"{base}/clips/{folder.name}/{f.name}")
                for sn in logger.snapshots_for(i):
                    for key in ("path", "raw_path"):
                        p = engine.incidents.resolve(sn[key]) if sn.get(key) else None
                        if p is not None:
                            z.write(p, f"{base}/snapshots/{p.name}")
            z.writestr("sessions.csv", index.getvalue())
        buf.seek(0)
        stamp = datetime.now().strftime("%Y%m%d_%H%M")
        name = f"aperta_dataset_session_{sid}.zip" if sid else f"aperta_dataset_{stamp}.zip"
        return send_file(buf, mimetype="application/zip", as_attachment=True, download_name=name)

    # ------------------------------------------------------- analytics
    @app.get("/api/analytics")
    def analytics():
        from analytics import compute
        days = arg_int("days")
        return jsonify(compute(logger, request.args.get("driver") or None, days if days and days > 0 else None))

    @app.get("/api/analytics.csv")
    def analytics_csv():
        from analytics import compute, to_csv
        days = arg_int("days")
        res = compute(logger, request.args.get("driver") or None, days if days and days > 0 else None)
        return csv_response(to_csv(res), "aperta_analytics.csv")

    # --------------------------------------------------------- privacy
    @app.get("/api/privacy")
    def privacy_overview():
        from privacy import overview
        return jsonify(overview(engine, cfg, upload_dir))

    @app.post("/api/privacy/delete-simulated")
    def privacy_delete_simulated():
        from privacy import delete_simulated
        return jsonify({"ok": True, "deleted": delete_simulated(engine)})

    @app.post("/api/privacy/apply-retention")
    def privacy_apply_retention():
        from privacy import apply_retention
        return jsonify({"ok": True, "deleted": apply_retention(engine, cfg.privacy.retention_days)})

    @app.post("/api/privacy/delete-all")
    def privacy_delete_all():
        from privacy import delete_all
        body = json_body()
        if body.get("confirm") != "DELETE":
            return error('Type DELETE to confirm')
        try:
            out = delete_all(engine, upload_dir, bool(body.get("sessions")), bool(body.get("profiles")),
                             bool(body.get("contacts")), bool(body.get("uploads")))
        except RuntimeError as exc:
            return error(str(exc), 409)
        return jsonify({"ok": True, "deleted": out})

    # ------------------------------------------------------------- lab
    @app.get("/api/lab/scenarios")
    def lab_scenarios():
        from sim import SCENARIOS
        return jsonify([sc.summary() for sc in SCENARIOS.values()])

    @app.post("/api/lab/run")
    def lab_run():
        body = json_body()
        try:
            try:
                speed = float(body["speed"]) if body.get("speed") else None
            except (TypeError, ValueError):
                return error("Speed must be a number")
            if speed is not None and not 0.5 <= speed <= 8:
                return error("Speed must be between 0.5x and 8x")
            return jsonify({"ok": True, **engine.start_simulation(str(body.get("scenario", "")), speed)})
        except KeyError:
            return error("Unknown scenario", 404)
        except (RuntimeError, ValueError) as exc:
            return error(str(exc), 409)

    @app.get("/api/lab/result/<int:sid>")
    def lab_result(sid: int):
        from sim import SCENARIOS, evaluate
        session = logger.get_session(sid) if logger else None
        if session is None or not session.get("simulated"):
            return error("Not a lab session", 404)
        sc = SCENARIOS.get((session.get("source") or "").removeprefix("lab:"))
        if sc is None:
            return error("Scenario no longer exists", 404)
        checks = evaluate(sc, logger.recent_events(sid, 100000), logger.emergency_log(sid, 1000))
        return jsonify({"scenario": sc.summary(), "checks": checks, "passed": all(c["passed"] for c in checks),
                        "session_id": sid, "responses": summarize_responses(logger.responses_for(sid))})

    # ---------------------------------------------------------- profiles
    @app.get("/api/profiles")
    def profiles_list():
        return jsonify(engine.profiles.list())

    @app.delete("/api/profiles/<key>")
    def profiles_delete(key: str):
        # A running session keeps its in-memory copy; nothing is written back if it was deleted.
        return jsonify({"ok": True}) if engine.profiles.delete(key) else error("Profile not found", 404)

    # ---------------------------------------------------------- emergency
    em = engine.emergency

    @app.get("/api/emergency")
    def emergency_info():
        return jsonify({"status": em.status(), "channels": em.channel_status(),
                        "vehicle": {"adapter": em.vehicle.name, "capabilities": em.vehicle.capabilities()},
                        "log": logger.emergency_log(limit=30) if logger else []})

    @app.get("/api/emergency/contacts")
    def contacts_list():
        return jsonify(engine.contacts.all())

    @app.post("/api/emergency/contacts")
    def contacts_add():
        try:
            return jsonify({"ok": True, "contact": engine.contacts.add(json_body())})
        except ValueError as exc:
            return error(str(exc))

    @app.put("/api/emergency/contacts/<cid>")
    def contacts_update(cid: str):
        try:
            return jsonify({"ok": True, "contact": engine.contacts.update(cid, json_body())})
        except ValueError as exc:
            return error(str(exc))
        except KeyError:
            return error("Contact not found", 404)

    @app.delete("/api/emergency/contacts/<cid>")
    def contacts_delete(cid: str):
        return jsonify({"ok": True}) if engine.contacts.delete(cid) else error("Contact not found", 404)

    @app.post("/api/emergency/cancel")
    def emergency_cancel():
        body = json_body()
        engine.acknowledge("voice" if body.get("via") == "voice" else "button")
        return jsonify({"ok": True, "status": em.status()})

    @app.post("/api/emergency/sos")
    def emergency_sos():
        if not cfg.emergency.enabled:
            return error("The emergency workflow is turned off in Settings", 409)
        em.manual_sos()
        return jsonify({"ok": True, "status": em.status()})

    @app.post("/api/emergency/all-clear")
    def emergency_all_clear():
        if not em.all_clear():
            return error("No emergency notification to clear", 409)
        return jsonify({"ok": True})

    @app.post("/api/emergency/test")
    def emergency_test():
        if not engine.contacts.all():
            return error("Add at least one contact first")
        results = em.send_test(wait=True)
        return jsonify({"ok": any(r["ok"] for r in results), "results": results})

    @app.get("/api/rest/nearby")
    def rest_nearby():
        """Places to stop near the last GPS fix. Only on request: it sends the rounded
        position to OpenStreetMap's public Overpass service."""
        from rest import find_nearby
        loc = em.location
        if not loc or time.time() - loc["ts"] > 300:
            return error("No recent GPS position. Turn on location sharing under Safety net.", 409)
        result = find_nearby(loc["lat"], loc["lon"])
        return jsonify(result)              # ok=False still carries map-search links

    @app.post("/api/location")
    def location():
        body = json_body()
        try:
            def opt(k):
                v = body.get(k)
                return None if v is None else float(v)
            em.set_location(float(body["lat"]), float(body["lon"]), opt("accuracy"), opt("speed"), opt("heading"))
        except (KeyError, TypeError, ValueError) as exc:
            return error(f"Invalid location: {exc}")
        return jsonify({"ok": True})

    def csv_response(text: str, name: str) -> Response:
        return Response(text, mimetype="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/api/export/events.csv")
    def export_events():
        sid = arg_int("session_id")
        name = f"events_session_{sid}.csv" if sid else "events_all_sessions.csv"
        return csv_response(logger.export_events_csv(sid) if logger else "", name)

    @app.get("/api/export/metrics.csv")
    def export_metrics():
        sid = arg_int("session_id")
        if not sid:
            return error("session_id is required")
        return csv_response(logger.export_metrics_csv(sid) if logger else "", f"metrics_session_{sid}.csv")

    # -------------------------------------------------------- settings
    @app.get("/api/settings")
    def get_settings():
        d = cfg.to_dict()
        return jsonify({k: d[k] for k in AppConfig.EDITABLE_SECTIONS})

    @app.put("/api/settings")
    def put_settings():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return error("Expected a JSON object")
        try:
            applied = cfg.update_from_dict(body, editable_only=True)
        except ValueError as exc:
            return error(str(exc))
        try:
            cfg.save_overrides(settings_path)
        except OSError as exc:
            log.warning("Could not save settings: %s", exc)
        return jsonify({"ok": True, "applied": applied})

    @app.post("/api/models/reload")
    def reload_models():
        if engine.running:
            return error("Stop the session before reloading models", 409)
        engine.load_models()
        return jsonify({"ok": True, "models": engine.get_status()["models"]})

    # ------------------------------------------------------ request guard
    # The server only listens on this computer, but any web page open in the
    # browser can still send requests to localhost. Without this guard a
    # malicious site could start the webcam, press SOS (alerting real
    # contacts) or wipe all data, and a DNS-rebinding site could read reports.
    @app.before_request
    def reject_foreign_requests():
        hostname = (urlsplit("//" + (request.host or "")).hostname or "").lower()
        if cfg.server.host in ("127.0.0.1", "localhost", "::1") and hostname not in LOCAL_HOSTNAMES:
            return error("Requests must use localhost", 403)
        for v in (request.view_args or {}).values():
            if isinstance(v, int) and not 0 <= v < 2 ** 63:
                return error("Not found", 404)
        site = request.headers.get("Sec-Fetch-Site", "")
        mode = request.headers.get("Sec-Fetch-Mode", "")
        if site == "cross-site" and not (request.method == "GET" and mode == "navigate"):
            return error("Cross-site requests are not allowed", 403)
        if request.method in UNSAFE_METHODS:
            origin = request.headers.get("Origin")
            if origin is not None and urlsplit(origin).netloc.lower() != (request.host or "").lower():
                return error("Cross-origin requests are not allowed", 403)

    @app.errorhandler(413)
    def too_large(_):
        return error(f"File too large (max {MAX_UPLOAD_MB} MB)", 413)

    @app.errorhandler(500)
    def internal_error(_):
        # last line of defence: a JSON message the UI can show, never an HTML traceback page
        return error("Internal error - see data/app.log", 500)

    return app


def _metrics_csv(logger, sid: int) -> str:
    rows = logger.metrics_for(sid, max_points=None)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["timestamp", "unix_ts"] + METRIC_FIELDS)
    for r in rows:
        w.writerow([iso(r["ts"]), r["ts"]] + [r.get(k) for k in METRIC_FIELDS])
    return buf.getvalue()


DATASET_README = """# Aperta dataset export

One folder per monitoring session plus `sessions.csv` (index).

## sessions/session_<id>/metrics.csv  - time series (default 1 sample per second)
| column | meaning |
|---|---|
| timestamp, unix_ts | sample time |
| face_present | 1 if a face was tracked |
| ear, left_ear, right_ear | eye aspect ratio (geometric, per eye) |
| openness | adaptive, per-driver normalised eye openness (1 = normal open, 0 = closed) |
| blink_score | MediaPipe eyeBlink blendshape mean (0 open .. 1 closed) |
| eyes_closed | 1 if the eye-state machine considered the eyes closed |
| mar | mouth aspect ratio (yawning) |
| yaw, pitch | head angles relative to the forward pose, degrees |
| perclos | fraction of the last 60 s with eyes closed |
| fatigue_index, attention, risk_score | heuristic 0-100 indices |
| alert_level | advisory / warning / critical / emergency / system, empty = none |
| brightness | mean frame luma (0-255) |
| reliability | detection reliability 0-100 (face presence, tracking stability, eye confidence, pose fit, light) |
| latency_ms | mean processing latency per frame |
| fps | processing rate |

## events.csv - labelled episodes
One row per incident with start/end, duration, severity, peak alert level,
risk score/level and JSON evidence. Use them as weak labels: they are the
*system's* detections, not human ground truth. For evaluation, label videos
by hand (see docs/EVALUATION.md).

## snapshots.csv + snapshots/
JPEG frames captured when incidents started / escalated (annotated). `_raw`
files exist only if "save raw frames" was enabled.

Privacy: this export may contain images of a person's face. Obtain consent
before sharing it and delete it when no longer needed.
"""
