"""
analytics.py - Multi-session driver insights (real sessions only; Lab runs are excluded).

Everything is computed on demand with a handful of SQL aggregates, so it costs
nothing while driving.

    sessions        per-session risk, incidents per hour, microsleeps, PERCLOS,
                    alertness, responsiveness
    trend           is risk improving or worsening across sessions (least squares)
    time of day     incidents per driving hour for each hour of the day
    repeated        incident types and how many sessions they recur in
    alert effect    per alert type: ignored %, median response, improved %
    fatigue onset   typical minutes into a drive before the first fatigue sign
    insights        plain-language findings derived from the above
"""
from __future__ import annotations

import statistics
import time
from collections import Counter, defaultdict
from typing import Dict, List, Optional

import numpy as np

from responses import summarize as summarize_responses
from risk import LABELS, analyse_session

FATIGUE_TYPES = ("PROLONGED_EYE_CLOSURE", "DROWSINESS_WARNING", "FATIGUE_PREDICTED")


def _q(logger, sql: str, params: tuple = ()) -> List[dict]:
    return logger._exec(sql, params, fetch="all") or []


def compute(logger, driver: Optional[str] = None, days: Optional[int] = None) -> dict:
    where = ["COALESCE(s.simulated, 0) = 0", "s.status != 'running'"]
    params: list = []
    if driver:
        where.append("LOWER(s.driver_label) = LOWER(?)")
        params.append(driver)
    if days:
        where.append("s.started_at >= ?")
        params.append(time.time() - days * 86400)
    cond = " AND ".join(where)
    sessions = _q(logger, f"SELECT s.* FROM sessions s WHERE {cond} ORDER BY s.started_at", tuple(params))
    drivers = [r["d"] for r in _q(logger, "SELECT DISTINCT driver_label AS d FROM sessions "
                                          "WHERE COALESCE(simulated,0)=0 AND driver_label IS NOT NULL ORDER BY d")]
    if not sessions:
        return {"sessions": [], "drivers": drivers, "insights": ["No real sessions in this period yet."],
                "totals": {}, "time_of_day": [], "repeated": [], "alert_effectiveness": [], "trend": None,
                "fatigue_onset_min": None}
    ids = [s["id"] for s in sessions]
    marks = ",".join("?" * len(ids))
    events = _q(logger, f"SELECT * FROM events WHERE session_id IN ({marks}) ORDER BY started_at", tuple(ids))
    responses = _q(logger, f"SELECT * FROM alert_responses WHERE session_id IN ({marks})", tuple(ids))
    # driving minutes per hour of day (1 metric sample ~ 1 s with a face or not)
    tod_minutes = {int(r["h"]): r["n"] / 60.0 for r in _q(
        logger, f"SELECT CAST(strftime('%H', ts, 'unixepoch', 'localtime') AS INTEGER) AS h, COUNT(*) AS n "
                f"FROM metrics WHERE session_id IN ({marks}) GROUP BY h", tuple(ids))}
    agg = {r["session_id"]: r for r in _q(
        logger, f"SELECT session_id, AVG(perclos) AS perclos, AVG(attention) AS attention, MAX(ts) AS last_ts "
                f"FROM metrics WHERE session_id IN ({marks}) GROUP BY session_id", tuple(ids))}

    ev_by_session: Dict[int, List[dict]] = defaultdict(list)
    for e in events:
        ev_by_session[e["session_id"]].append(e)
    resp_by_session: Dict[int, List[dict]] = defaultdict(list)
    for r in responses:
        resp_by_session[r["session_id"]].append(r)

    rows, onsets = [], []
    for s in sessions:
        sid = s["id"]
        end = s.get("ended_at") or (agg.get(sid) or {}).get("last_ts") or s["started_at"]
        dur = max(0.0, end - s["started_at"])
        evs = [e for e in ev_by_session[sid] if e["event_type"] != "CAMERA_UNAVAILABLE"]
        risk = s.get("risk_score")
        if risk is None:                                  # older sessions: score once, cheaply
            import json
            for e in evs:
                e["evidence"] = json.loads(e.get("evidence_json") or "{}")
            risk = analyse_session({"duration_s": dur, "session": s, "metrics": {
                "avg_attention": (agg.get(sid) or {}).get("attention"),
                "avg_perclos": (agg.get(sid) or {}).get("perclos")}}, evs, [])["score"]
        fat = [e for e in evs if e["event_type"] in FATIGUE_TYPES]
        if fat and dur >= 600:                     # onset only means something on real drives (>= 10 min)
            onsets.append((fat[0]["started_at"] - s["started_at"]) / 60.0)
        rs = summarize_responses(resp_by_session[sid])
        rows.append({
            "session_id": sid, "driver": s.get("driver_label") or "Driver", "started_at": s["started_at"],
            "duration_min": round(dur / 60.0, 1), "risk_score": round(float(risk), 1),
            "incidents": len(evs), "incidents_per_hour": round(len(evs) / (dur / 3600.0), 1) if dur >= 300 else None,
            "microsleeps": sum(1 for e in evs if e["event_type"] == "PROLONGED_EYE_CLOSURE"),
            "avg_perclos": None if (agg.get(sid) or {}).get("perclos") is None else round(agg[sid]["perclos"], 4),
            "avg_alertness": None if (agg.get(sid) or {}).get("attention") is None else round(agg[sid]["attention"], 1),
            "responsiveness": rs["responsiveness"], "median_response_s": rs["median_response_s"],
            "alerts": rs["alerts"], "ignored": rs["ignored"],
        })

    # trend of risk across sessions (needs >= 3 sessions)
    trend = None
    if len(rows) >= 3:
        x = np.arange(len(rows), dtype=float)
        y = np.array([r["risk_score"] for r in rows])
        slope = float(np.polyfit(x, y, 1)[0])
        trend = {"slope_per_session": round(slope, 2),
                 "direction": "improving" if slope <= -2 else "worsening" if slope >= 2 else "stable"}

    # incidents per driving hour, by hour of day
    tod_inc = Counter()
    for e in events:
        if e["event_type"] != "CAMERA_UNAVAILABLE":
            tod_inc[time.localtime(e["started_at"]).tm_hour] += 1
    tod = [{"hour": h, "driving_min": round(tod_minutes.get(h, 0.0), 1), "incidents": tod_inc.get(h, 0),
            "per_hour": round(tod_inc.get(h, 0) / (tod_minutes[h] / 60.0), 1) if tod_minutes.get(h, 0) >= 15 else None}
           for h in range(24)]

    # repeated incident types
    sessions_with = Counter()
    counts = Counter()
    for sid, evs in ev_by_session.items():
        types = {e["event_type"] for e in evs if e["event_type"] != "CAMERA_UNAVAILABLE"}
        sessions_with.update(types)
        counts.update(e["event_type"] for e in evs if e["event_type"] != "CAMERA_UNAVAILABLE")
    repeated = sorted(({"event_type": t, "label": LABELS.get(t, t), "count": counts[t], "sessions": sessions_with[t],
                        "share_of_sessions": round(sessions_with[t] / len(rows), 2)} for t in counts),
                      key=lambda r: (-r["sessions"], -r["count"]))

    # alert effectiveness per type
    by_type: Dict[str, List[dict]] = defaultdict(list)
    for r in responses:
        by_type[r["event_type"]].append(r)
    effectiveness = []
    for t, rs in by_type.items():
        st = summarize_responses(rs)
        effectiveness.append({"event_type": t, "label": LABELS.get(t, t), "alerts": st["alerts"],
                              "ignored_pct": round(100 * st["ignored"] / st["alerts"]) if st["alerts"] else None,
                              "median_response_s": st["median_response_s"], "improved_pct": st["improved_pct"],
                              "relapsed": st["relapsed"]})
    effectiveness.sort(key=lambda r: -r["alerts"])

    total_min = sum(r["duration_min"] for r in rows)
    totals = {"sessions": len(rows), "driving_hours": round(total_min / 60.0, 1),
              "incidents": sum(r["incidents"] for r in rows), "microsleeps": sum(r["microsleeps"] for r in rows),
              "avg_risk": round(statistics.fmean(r["risk_score"] for r in rows), 1),
              "incidents_per_hour": round(sum(r["incidents"] for r in rows) / (total_min / 60.0), 1) if total_min >= 30 else None}
    onset = round(statistics.median(onsets), 1) if len(onsets) >= 2 else None
    return {"sessions": rows, "drivers": drivers, "totals": totals, "trend": trend, "time_of_day": tod,
            "repeated": repeated, "alert_effectiveness": effectiveness, "fatigue_onset_min": onset,
            "insights": insights(rows, trend, tod, repeated, effectiveness, onset)}


def insights(rows, trend, tod, repeated, effectiveness, onset) -> List[str]:
    out: List[str] = []
    if trend:
        out.append({"improving": "Your risk score is improving from session to session - keep it up.",
                    "worsening": "Your risk score has been getting worse across recent sessions - look at what changed "
                                 "(sleep, drive times, phone use).",
                    "stable": "Your risk score is stable across sessions."}[trend["direction"]])
    if onset is not None:
        out.append(f"Fatigue signs typically appear about {onset:.0f} minutes into a drive - plan a break before then.")
    risky_hours = [t for t in tod if t["per_hour"] is not None]
    if len(risky_hours) >= 2:
        worst = max(risky_hours, key=lambda t: t["per_hour"])
        if worst["per_hour"] > 0:
            out.append(f"Most incidents per driving hour happen around {worst['hour']:02d}:00 "
                       f"({worst['per_hour']:.0f}/h) - avoid long drives at that time if you can.")
    for r in repeated[:2]:
        if r["sessions"] >= 2 and r["share_of_sessions"] >= 0.5:
            out.append(f"\"{r['label']}\" recurs in {r['sessions']} of {len(rows)} sessions - it is a habit worth working on.")
    worst_alert = max((e for e in effectiveness if e["alerts"] >= 3 and e["ignored_pct"] is not None),
                      key=lambda e: e["ignored_pct"], default=None)
    if worst_alert and worst_alert["ignored_pct"] >= 30:
        out.append(f"{worst_alert['ignored_pct']}% of \"{worst_alert['label']}\" alerts were ignored. Respond quickly "
                   "(\"I'm alert\" or correct what triggered it) - within a drive, ignored alerts escalate faster.")
    micro = sum(r["microsleeps"] for r in rows)
    if micro:
        out.append(f"{micro} possible microsleep{'s' if micro != 1 else ''} recorded. Even one is a strong reason to "
                   "rest before driving further.")
    if not out:
        out.append("Not enough history for patterns yet - insights appear after a few sessions.")
    return out


def to_csv(result: dict) -> str:
    import csv
    import io
    from datetime import datetime
    cols = ["session_id", "driver", "started_at", "duration_min", "risk_score", "incidents", "incidents_per_hour",
            "microsleeps", "avg_perclos", "avg_alertness", "alerts", "ignored", "median_response_s", "responsiveness"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in result["sessions"]:
        w.writerow([datetime.fromtimestamp(r[c]).isoformat(timespec="seconds") if c == "started_at" else r.get(c)
                    for c in cols])
    return buf.getvalue()
