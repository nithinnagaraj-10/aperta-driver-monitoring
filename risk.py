"""
risk.py - Risk scoring for live status, individual incidents and whole sessions.

All scores are transparent heuristics on a 0-100 scale built from the
detector outputs. They rank moments by *visual* risk indicators; they are not
a validated crash-risk model and the report says so.

* risk_factors()    - named contributions (points) - the live explanation.
* live_risk()       - sum of those factors -> score, level (safe / caution /
                      warning / danger / emergency) and a 0-100 safety score.
* incident_risk()   - severity of one recorded event (low / moderate / high / critical).
* analyse_session() - session score, risk periods, dominant issues, summary
                      text and practical recommendations for the PDF report.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Dict, List, Optional

LIVE_LEVELS = ("safe", "caution", "warning", "danger", "emergency")

# Base severity of each event type and how fast it grows with duration (points per second).
INCIDENT_BASE = {
    "PROLONGED_EYE_CLOSURE": (65, 8.0),
    "PHONE_DETECTED": (45, 3.0),
    "LOOKING_AWAY": (38, 4.0),
    "DROWSINESS_WARNING": (40, 0.3),
    "FATIGUE_PREDICTED": (28, 0.05),
    "FACE_NOT_VISIBLE": (25, 2.0),
    "CAMERA_UNAVAILABLE": (5, 0.2),
}

LABELS = {
    "PROLONGED_EYE_CLOSURE": "Prolonged eye closure",
    "DROWSINESS_WARNING": "Fatigue signs",
    "FATIGUE_PREDICTED": "Rising fatigue trend",
    "LOOKING_AWAY": "Looking away",
    "PHONE_DETECTED": "Phone in view",
    "FACE_NOT_VISIBLE": "Face not visible",
    "CAMERA_UNAVAILABLE": "Camera unavailable",
}


def level_for(score: float) -> str:
    if score >= 80:
        return "critical"
    if score >= 60:
        return "high"
    if score >= 35:
        return "moderate"
    return "low"


def incident_risk(event_type: str, duration_s: Optional[float], evidence: Optional[dict] = None,
                  severity: str = "warning", peak_level: str = "") -> Dict[str, object]:
    base, per_s = INCIDENT_BASE.get(event_type, (30, 1.0))
    ev = evidence or {}
    score = base + per_s * float(duration_s or 0.0)
    if event_type == "PROLONGED_EYE_CLOSURE":
        score = max(score, 65 + 10 * float(ev.get("closure_s", 0) or 0) - 15)
    if event_type == "DROWSINESS_WARNING":
        score = max(score, 0.6 * float(ev.get("fatigue_index", 0) or 0) + 20)
    if severity == "critical":
        score += 10
    if peak_level == "emergency":
        score = max(score, 95)
    score = max(0.0, min(100.0, score))
    return {"score": round(score, 1), "level": level_for(score)}


def risk_factors(*, face_present: bool, missing_s: float, drowsy=None, dist=None, phone: bool = False,
                 trend=None, has_face_model: bool = True) -> List[dict]:
    """Named contributions (points) to the live risk score - the explanation *is* the score.

    Each factor: {"key", "label", "points", "detail"}. Inputs are the detector
    states from drowsiness.py / distraction.py / predict.py."""
    out: List[dict] = []

    def add(key, label, points, detail):
        if points >= 0.5:
            out.append({"key": key, "label": label, "points": round(min(points, 100.0), 1), "detail": detail})

    if not has_face_model:
        return out
    if not face_present:
        add("face_missing", "Face not visible", min(50.0, 15.0 * missing_s),
            f"No face for {missing_s:.1f} s - the system cannot see the driver")
        return out
    if drowsy is not None:
        if drowsy.eyes_closed:
            add("eyes_closed", "Eyes closed", min(70.0, 40.0 * drowsy.closure_duration),
                f"Eyes closed for {drowsy.closure_duration:.1f} s")
        if drowsy.window_coverage >= 0.5:
            add("perclos", "Eye closure over the last minute", 30.0 * min(1.0, max(0.0, (drowsy.perclos - 0.08) / 0.12)),
                f"Eyes closed {100 * drowsy.perclos:.0f}% of the last minute (normal < 8%)")
        add("long_blinks", "Long blinks", 5.0 * min(3, drowsy.long_blinks_in_window),
            f"{drowsy.long_blinks_in_window} slow blink(s) in the last minute")
        add("yawning", "Yawning", 4.0 * min(3, drowsy.yawns_in_window) + (6.0 if drowsy.yawning else 0.0),
            f"{drowsy.yawns_in_window} yawn(s) in the last minute")
    if trend is not None and getattr(trend, "ready", False):
        add("fatigue_trend", "Fatigue trend", 0.25 * trend.score,
            f"Fatigue {trend.score:.0f}/100 vs. your normal" + (" and rising" if trend.state == "rising" else ""))
    if dist is not None and dist.pose_reliable:
        if dist.looking_away:
            add("head_turned", "Looking away from the road", 40.0,
                f"Head turned {abs(dist.yaw):.0f}° / tilted {abs(dist.pitch):.0f}°")
        elif dist.deviating:
            add("head_turned", "Head turning away", min(20.0, 10.0 * dist.deviation_duration),
                f"Turned away for {dist.deviation_duration:.1f} s")
    if phone:
        add("phone", "Phone in view", 25.0, "A phone is visible in the driver area")
    return sorted(out, key=lambda f: -f["points"])


ALERT_FLOOR = {"advisory": 30, "system": 30, "warning": 55, "critical": 80, "emergency": 100}


def live_risk(factors: List[dict], alert_level: Optional[str], running: bool,
              recovering: bool = False) -> Dict[str, object]:
    """Live risk = sum of the factors (capped), never below the active alert's floor.

    Emergency is reachable only through the alert logic (eyes closed >= 4 s or
    an unanswered critical alarm), never from the score alone."""
    if not running:
        return {"score": 0.0, "level": "idle", "safety_score": None, "factors": []}
    factors = list(factors)
    if len(factors) > 5:                     # keep the list short but the sum exact
        rest = factors[4:]
        factors = factors[:4] + [{"key": "other", "label": "Other indicators", "detail": ", ".join(f["label"] for f in rest),
                                  "points": round(sum(f["points"] for f in rest), 1)}]
    total = sum(f["points"] for f in factors)
    score = min(85.0, total)
    if total > score:                        # show the cap honestly instead of silently trimming
        factors.append({"key": "cap", "label": "Capped (emergency needs an alarm)", "detail": "",
                        "points": round(score - total, 1)})
    floor = ALERT_FLOOR.get(alert_level or "", 0)
    if floor > score:
        factors.append({"key": "alarm", "label": "Active alarm", "points": round(floor - score, 1),
                        "detail": f"A {alert_level} alert is in progress"})
        score = float(floor)
    if alert_level == "emergency":
        lvl = "emergency"
    elif score >= 75:
        lvl = "danger"
    elif score >= 50:
        lvl = "warning"
    elif score >= 25:
        lvl = "caution"
    else:
        lvl = "caution" if recovering else "safe"     # not "safe" until recovery is complete
    return {"score": round(score, 1), "level": lvl, "safety_score": round(100.0 - score), "factors": factors}


# ---------------------------------------------------------------- sessions
def risk_periods(metrics: List[dict], events: List[dict], bin_s: float = 30.0,
                 threshold: float = 50.0) -> List[dict]:
    """Group the session into bins, score each bin and merge consecutive risky bins."""
    if not metrics and not events:
        return []
    times = [m["ts"] for m in metrics] + [e["started_at"] for e in events]
    t0, t1 = min(times), max(times + [e.get("ended_at") or e["started_at"] for e in events])
    nbins = max(1, int((t1 - t0) // bin_s) + 1)
    att: List[List[float]] = [[] for _ in range(nbins)]
    for m in metrics:
        if m.get("attention") is not None:
            att[min(nbins - 1, int((m["ts"] - t0) // bin_s))].append(float(m["attention"]))
    scores = [(100.0 - sum(a) / len(a)) if a else 0.0 for a in att]   # bin average, not one bad sample
    reasons: List[Counter] = [Counter() for _ in range(nbins)]
    for e in events:
        if e["event_type"] == "CAMERA_UNAVAILABLE":
            continue
        start, end = e["started_at"], e.get("ended_at") or e["started_at"]
        r = e.get("risk_score") or incident_risk(e["event_type"], e.get("duration_s"), e.get("evidence"),
                                                 e.get("severity", "warning"))["score"]
        for i in range(int((start - t0) // bin_s), min(nbins, int((end - t0) // bin_s) + 1)):
            scores[i] = max(scores[i], float(r))
            reasons[i][e["event_type"]] += 1
    periods, cur = [], None
    for i, sc in enumerate(scores):
        if sc >= threshold:
            if cur is None:
                cur = {"start": t0 + i * bin_s, "end": t0 + (i + 1) * bin_s, "peak": sc, "reasons": Counter()}
            cur["end"] = t0 + (i + 1) * bin_s
            cur["peak"] = max(cur["peak"], sc)
            cur["reasons"] += reasons[i]
        elif cur is not None:
            periods.append(cur)
            cur = None
    if cur is not None:
        periods.append(cur)
    for p in periods:
        p["end"] = min(p["end"], t1)
        p["level"] = level_for(p["peak"])
        p["reasons"] = [LABELS.get(k, k) for k, _ in p["reasons"].most_common(3)]
        p["peak"] = round(p["peak"], 1)
    return periods


def analyse_session(summary: dict, events: List[dict], metrics: List[dict]) -> dict:
    """Everything the review screen and PDF report need, derived from stored data."""
    duration = max(1.0, float(summary.get("duration_s") or 0.0))
    hours = duration / 3600.0
    m = summary.get("metrics") or {}
    driving_events = [e for e in events if e["event_type"] != "CAMERA_UNAVAILABLE"]
    scored = []
    for e in driving_events:
        r = incident_risk(e["event_type"], e.get("duration_s"), e.get("evidence"), e.get("severity", "warning"),
                          e.get("peak_level") or "")
        scored.append({**e, "risk_score": e.get("risk_score") or r["score"],
                       "risk_level": e.get("risk_level") or r["level"]})
    by_level = Counter(e["risk_level"] for e in scored)
    by_type = Counter(e["event_type"] for e in scored)
    time_by_type: Dict[str, float] = Counter()
    for e in scored:
        time_by_type[e["event_type"]] += float(e.get("duration_s") or 0.0)

    # Session score: worst incident, density of incidents, average alertness and PERCLOS.
    peak = max((e["risk_score"] for e in scored), default=0.0)
    density = min(100.0, 12.0 * len(scored) / max(hours, 1 / 12))     # floor at 5 minutes
    avg_att = m.get("avg_attention")
    att_term = 0.0 if avg_att is None else max(0.0, 100.0 - float(avg_att))
    perclos = float(m.get("avg_perclos") or 0.0)
    score = 0.45 * peak + 0.25 * min(100.0, density) + 0.2 * att_term + 0.1 * min(100.0, perclos * 400)
    if by_level.get("critical"):
        score = max(score, 70.0)
    score = round(min(100.0, score), 1)
    overall = ("severe" if score >= 75 else "high" if score >= 55 else "moderate" if score >= 30 else "low")

    periods = risk_periods(metrics, scored)
    issues = _dominant_issues(by_type, time_by_type, m)
    return {
        "score": score,
        "level": overall,
        "incidents": len(scored),
        "incidents_per_hour": round(len(scored) / hours, 1) if duration >= 300 else None,
        "by_level": {lvl: by_level.get(lvl, 0) for lvl in ("critical", "high", "moderate", "low")},
        "by_type": dict(by_type),
        "time_by_type": {k: round(v, 1) for k, v in time_by_type.items()},
        "longest_closure_s": round(max((float(e["evidence"].get("closure_s", 0) or 0) for e in scored
                                        if e["event_type"] == "PROLONGED_EYE_CLOSURE"), default=0.0), 2),
        "risk_periods": periods,
        "issues": issues,
        "summary": _summary_text(summary, scored, overall, score, periods, m),
        "recommendations": recommendations(issues, overall, duration, m),
        "scored_events": scored,
    }


def _dominant_issues(by_type: Counter, time_by_type: Dict[str, float], m: dict) -> List[str]:
    issues = []
    if by_type.get("PROLONGED_EYE_CLOSURE"):
        issues.append("microsleep")
    if by_type.get("DROWSINESS_WARNING") or by_type.get("FATIGUE_PREDICTED") or float(m.get("avg_perclos") or 0) >= 0.12:
        issues.append("fatigue")
    if by_type.get("LOOKING_AWAY", 0) >= 2 or time_by_type.get("LOOKING_AWAY", 0) >= 10:
        issues.append("distraction")
    if by_type.get("PHONE_DETECTED"):
        issues.append("phone")
    if by_type.get("FACE_NOT_VISIBLE", 0) >= 2:
        issues.append("visibility")
    return issues


def _clock(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S")


def _summary_text(summary: dict, events: List[dict], overall: str, score: float,
                  periods: List[dict], m: dict) -> str:
    dur_min = (summary.get("duration_s") or 0) / 60.0
    driver = (summary.get("session") or {}).get("driver_label") or "The driver"
    if not events:
        att = m.get("avg_attention")
        extra = f" The average alertness index was {att:.0f}/100." if att is not None else ""
        return (f"{driver} was monitored for {dur_min:.1f} minutes and no drowsiness or distraction "
                f"incidents were detected.{extra} Overall risk: {overall} ({score:.0f}/100).")
    worst = max(events, key=lambda e: e["risk_score"])
    n = len(events)
    parts = [f"{driver} was monitored for {dur_min:.1f} minutes. {n} incident{'s' if n != 1 else ''} "
             f"{'were' if n != 1 else 'was'} detected, with an overall risk rating of "
             f"{overall} ({score:.0f}/100)."]
    parts.append(f"The most serious was {LABELS.get(worst['event_type'], worst['event_type']).lower()} at "
                 f"{_clock(worst['started_at'])} (severity {worst['risk_level']}).")
    if periods:
        p = max(periods, key=lambda x: x["peak"])
        parts.append(f"The highest-risk period ran from {_clock(p['start'])} to {_clock(p['end'])}"
                     + (f", driven by {', '.join(r.lower() for r in p['reasons'])}." if p["reasons"] else "."))
    return " ".join(parts)


TIPS = {
    "microsleep": [
        "Your eyes stayed closed long enough to count as a possible microsleep. At 80 km/h a 2-second "
        "microsleep covers about 45 m with nobody steering - stop driving and rest before continuing.",
        "A 15-20 minute nap followed by caffeine is the most effective short-term countermeasure; "
        "opening a window or turning up music does not restore alertness.",
    ],
    "fatigue": [
        "Fatigue indicators (frequent long blinks, yawning, high eye-closure percentage) were present. "
        "Plan a break at least every 2 hours or 200 km, and earlier when you notice these signs.",
        "Avoid driving during your body's natural low points (roughly 02:00-06:00 and 14:00-16:00) "
        "and after less than 6 hours of sleep.",
    ],
    "distraction": [
        "Your head was turned away from the road repeatedly. Set up navigation, music and climate "
        "before departing, and keep glances away from the road under 2 seconds.",
    ],
    "phone": [
        "A phone was visible in the driver area. Put the phone in a mount or out of reach and enable "
        "your phone's Driving Focus / Do-Not-Disturb mode before starting.",
    ],
    "visibility": [
        "The camera often lost sight of your face. Check the camera angle, avoid strong backlight and "
        "re-run calibration so monitoring stays effective.",
    ],
}


def recommendations(issues: List[str], overall: str, duration_s: float, m: dict) -> List[str]:
    out: List[str] = []
    for issue in issues:
        out.extend(TIPS.get(issue, []))
    if overall in ("severe", "high"):
        out.insert(0, "Overall risk was high. Do not continue a long drive in this state - take a proper "
                      "rest break and consider sharing the driving.")
    if duration_s >= 2 * 3600:
        out.append("This session exceeded 2 hours. Even without warning signs, regular breaks reduce "
                   "fatigue-related crash risk.")
    if not out:
        out.append("No risk indicators were detected. Keep it up: rest well before long trips, take a "
                   "break every 2 hours, and keep your phone out of reach while driving.")
    out.append("This report is based on camera indicators only and cannot diagnose fatigue. If you feel "
               "tired, stop - regardless of what any monitoring system says.")
    return out
