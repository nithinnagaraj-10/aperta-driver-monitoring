"""
blackbox.py - The session "black box": one chronological story of everything
that happened, merged from the stored records.

    session start / end
    incident detected  (+ snapshot, + clip, severity, evidence)
    escalations        (warning -> critical -> emergency)
    driver responses   (pressed "I'm alert", corrected, ignored)
    recoveries         (sustained normal behaviour reached)
    emergency workflow (countdown, cancelled, alerts sent, vehicle actions)

Pure function over database rows - easy to test, cheap to compute on demand.
"""
from __future__ import annotations

from typing import Dict, List

from risk import LABELS

STAGES = {"countdown": "Emergency countdown started", "cancelled": "Emergency countdown cancelled",
          "notify": "Emergency alert sent", "sos": "SOS pressed", "all_clear": "All-clear sent to contacts",
          "vehicle": "Vehicle action requested", "rehearsal": "Countdown ended (test video - nothing sent)",
          "test": "Test alert sent"}
OUTCOMES = {"acknowledged": "pressed I'm alert", "acknowledged_voice": "answered by voice", "self_corrected": "corrected it", "unresolved": "no response before the end"}


def build_timeline(session: dict, events: List[dict], snapshots: List[dict], clips: List[dict],
                   responses: List[dict], recoveries: List[dict], emergency_log: List[dict]) -> List[dict]:
    snaps_by_event: Dict[int, List[dict]] = {}
    for s in snapshots:
        snaps_by_event.setdefault(s.get("event_id"), []).append(s)
    clips_by_event: Dict[int, List[dict]] = {}
    for c in clips:
        clips_by_event.setdefault(c.get("event_id"), []).append(c)

    out: List[dict] = [{"t": session["started_at"], "kind": "session", "title": "Session started",
                        "detail": session.get("driver_label") or ""}]
    for e in events:
        label = LABELS.get(e["event_type"], e["event_type"])
        ev_snaps = snaps_by_event.get(e["id"], [])
        ev_clips = clips_by_event.get(e["id"], [])
        out.append({"t": e["started_at"], "kind": "incident", "title": f"{label} detected",
                    "severity": e.get("risk_level") or e["severity"], "event_type": e["event_type"],
                    "duration_s": e.get("duration_s"), "evidence": e.get("evidence") or {}, "event_id": e["id"],
                    "snapshot_id": next((s["id"] for s in ev_snaps if s["kind"] == "started"), None),
                    "clip_id": next((c["id"] for c in ev_clips if c["kind"] == "started"), None)})
        for s in ev_snaps:
            if s["kind"] in ("escalated", "emergency"):
                out.append({"t": s["ts"], "kind": "escalation", "event_type": e["event_type"],
                            "title": f"{label} {'became an EMERGENCY' if s['kind'] == 'emergency' else 'escalated to critical'}",
                            "severity": "emergency" if s["kind"] == "emergency" else "critical", "snapshot_id": s["id"],
                            "clip_id": next((c["id"] for c in ev_clips if c["kind"] == s["kind"]), None)})
        if e.get("ended_at"):
            out.append({"t": e["ended_at"], "kind": "cleared", "title": f"{label} cleared",
                        "event_type": e["event_type"], "detail": f"lasted {float(e.get('duration_s') or 0):.1f} s"})
    for r in responses:
        label = LABELS.get(r["event_type"], r["event_type"])
        if r.get("response_s") is not None and r.get("outcome") != "unresolved":
            how = OUTCOMES.get(r.get("outcome") or "", r.get("outcome") or "")
            late = " - late: it had already escalated" if r.get("ignored") else ""
            out.append({"t": r["started_at"] + r["response_s"], "kind": "response",
                        "title": f"Driver {how} after {r['response_s']:.1f} s",
                        "detail": f"{label} alert ({r.get('peak_level') or r.get('level')}){late}",
                        "ignored": bool(r.get("ignored"))})
        elif r.get("ignored") or r.get("outcome") == "unresolved":
            out.append({"t": r["started_at"] + 10, "kind": "ignored", "title": f"{label} alert ignored",
                        "detail": "no response within 10 s" + (" - it escalated" if r.get("escalated") else "")})
    for rc in recoveries:
        out.append({"t": rc["recovered_at"], "kind": "recovered",
                    "title": f"Fully recovered from {rc['kind']}",
                    "detail": f"{rc['duration_s']:.0f} s after the episode began" + (f", {rc['resets']} relapse(s)" if rc.get("resets") else "")})
    for g in emergency_log:
        title = STAGES.get(g["stage"], g["stage"])
        detail = " ".join(x for x in (g.get("channel") or "", f"-> {g['target']}" if g.get("target") else "",
                                      g.get("detail") or "") if x)
        out.append({"t": g["ts"], "kind": "emergency", "title": title, "detail": detail,
                    "ok": None if g.get("ok") is None else bool(g["ok"])})
    if session.get("ended_at"):
        out.append({"t": session["ended_at"], "kind": "session", "title": "Session ended",
                    "detail": session.get("status") or ""})
    out.sort(key=lambda x: (x["t"], 0 if x["kind"] == "session" else 1))
    return out
