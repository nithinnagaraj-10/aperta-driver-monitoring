// analysis.js - session risk analysis, response summaries and cross-session insights
// (ports of risk.analyse_session, responses.summarize and analytics.compute).
import { LABELS } from "./core.js";

const finite = (v) => typeof v === "number" && Number.isFinite(v);
const median = (a) => { const v = a.filter(finite).sort((x, y) => x - y); return v.length ? (v.length % 2 ? v[v.length >> 1] : (v[v.length / 2 - 1] + v[v.length / 2]) / 2) : null; };
const r1 = (v) => (finite(v) ? Math.round(v * 10) / 10 : null);
// One number for the driver everywhere: the safety score (100 = no risk seen), with a plain-word grade.
export const GRADES = { low: "Safe", moderate: "Fair", high: "Risky", critical: "Dangerous" };
export const safetyOf = (risk) => Math.max(0, Math.min(100, Math.round(100 - (risk || 0))));
export const levelFor = (s) => (s >= 80 ? "critical" : s >= 60 ? "high" : s >= 35 ? "moderate" : "low");

export function summarizeResponses(rows) {
  const done = rows.filter((r) => r.outcome !== "pending");
  const alerts = rows.length;
  const ignored = rows.filter((r) => r.ignored).length, escalated = rows.filter((r) => r.escalated).length, relapsed = rows.filter((r) => r.relapsed).length;
  const judged = rows.filter((r) => r.improved === 0 || r.improved === 1);
  const out = {
    alerts, acknowledged: rows.filter((r) => String(r.outcome).startsWith("acknowledged")).length, by_voice: rows.filter((r) => r.outcome === "acknowledged_voice").length,
    self_corrected: rows.filter((r) => r.outcome === "self_corrected").length, ignored, escalated, relapsed,
    median_response_s: r1(median(done.map((r) => r.response_s))),
    improved_pct: judged.length ? Math.round((100 * judged.filter((r) => r.improved === 1).length) / judged.length) : null,
    responsiveness: alerts ? Math.max(0, Math.min(100, Math.round(100 - (60 * ignored) / alerts - (20 * escalated) / alerts - (20 * relapsed) / alerts))) : null,
  };
  return out;
}

export function analyseSession(rec) {
  const evs = rec.events || [], tl = rec.timeline || [];
  const by_level = { low: 0, moderate: 0, high: 0, critical: 0 }, by_type = {}, time_by_type = {};
  let longest = 0, peak = 0;
  for (const e of evs) {
    by_level[e.risk_level] = (by_level[e.risk_level] || 0) + 1;
    by_type[e.event_type] = (by_type[e.event_type] || 0) + 1;
    time_by_type[e.event_type] = r1((time_by_type[e.event_type] || 0) + (e.duration_s || 0));
    if (e.event_type === "PROLONGED_EYE_CLOSURE") longest = Math.max(longest, (e.evidence && e.evidence.closure_s) || e.duration_s || 0);
    peak = Math.max(peak, e.risk_score || 0);
  }
  const risks = tl.map((p) => p.risk_score).filter(finite);
  const avg = risks.length ? risks.reduce((a, b) => a + b, 0) / risks.length : 0;
  const hours = Math.max(1 / 60, (rec.duration_s || 0) / 3600);
  const perHour = (rec.duration_s || 0) >= 600 ? r1(evs.length / hours) : null;
  const score = Math.round(Math.min(100, evs.length ? 0.6 * peak + 0.4 * avg + 2.5 * Math.min(10, evs.length) : avg) * 10) / 10;
  const level = levelFor(score);

  // risk periods: 30 s bins whose peak risk is high, merged
  const periods = [];
  if (tl.length) {
    const t0 = tl[0].ts;
    const bins = new Map();
    for (const p of tl) { const b = Math.floor((p.ts - t0) / 30); bins.set(b, Math.max(bins.get(b) || 0, p.risk_score || 0)); }
    for (const [b, v] of [...bins.entries()].sort((a, c) => a[0] - c[0])) {
      if (v < 55) continue;
      const start = t0 + b * 30, end = start + 30, lvl = levelFor(v >= 80 ? 80 : v >= 60 ? 60 : 35);
      const reasons = [...new Set(evs.filter((e) => e.started_at < end && (e.ended_at || e.started_at + e.duration_s) >= start).map((e) => LABELS[e.event_type] || e.event_type))];
      const last = periods[periods.length - 1];
      if (last && Math.abs(last.end - start) < 1) { last.end = end; last.peak = Math.max(last.peak, v); last.level = levelFor(Math.max(last.peak >= 80 ? 80 : last.peak >= 60 ? 60 : 35)); last.reasons = [...new Set([...last.reasons, ...reasons])]; }
      else periods.push({ start, end, level: lvl, peak: v, reasons });
    }
  }

  const issues = [];
  if (by_type.PROLONGED_EYE_CLOSURE) issues.push("microsleep");
  if (by_type.DROWSINESS_WARNING || by_type.FATIGUE_PREDICTED) issues.push("fatigue");
  if (by_type.LOOKING_AWAY) issues.push("distraction");
  if (by_type.PHONE_DETECTED) issues.push("phone");
  if (by_type.FACE_NOT_VISIBLE) issues.push("camera");
  const responses = summarizeResponses(rec.responses || []);
  const mins = (rec.duration_s || 0) / 60;
  const who = rec.driver_label || "The driver";
  const parts = [`${who} was monitored for ${mins < 1 ? `${Math.round(rec.duration_s || 0)} seconds` : `${r1(mins)} minutes`}.`];
  if (!evs.length) parts.push("No risky behaviour was detected.");
  else {
    parts.push(`${evs.length} incident${evs.length > 1 ? "s were" : " was"} recorded (${Object.entries(by_type).map(([t, n]) => `${n}× ${(LABELS[t] || t).toLowerCase()}`).join(", ")}).`);
    if (longest) parts.push(`The longest eye closure lasted ${r1(longest)} s.`);
    if (responses.alerts) parts.push(`${responses.ignored} of ${responses.alerts} alerts went unanswered for 10 s.`);
  }
  parts.push(`Safety score: ${safetyOf(score)}/100 (${GRADES[level].toLowerCase()}).`);

  const recs = [];
  if (level === "critical" || level === "high") recs.push("The safety score was low. Do not continue a long drive in this state - take a proper rest first.");
  if (issues.includes("microsleep")) recs.push("Eyes stayed closed for 1.5 s or longer. That is a microsleep risk: stop somewhere safe and sleep 20 minutes before driving on.");
  if (issues.includes("fatigue")) recs.push("Fatigue signs appeared (slow blinks, eye closure, yawning). Plan breaks every 90-120 minutes and avoid driving at your low-energy times.");
  if (issues.includes("distraction")) recs.push("Your head was turned away from the road for several seconds. Set navigation and music before starting.");
  if (issues.includes("phone")) recs.push("A phone was in view. Put it in a mount with do-not-disturb on, or out of reach.");
  if (issues.includes("camera")) recs.push("Your face was often out of view. Mount the camera so your whole face is visible at all times.");
  if (responses.alerts && responses.ignored / responses.alerts >= 0.3) recs.push("Many alerts were not answered quickly. Alerts are a warning sign in themselves - respond to them and take a break.");
  if (!recs.length) recs.push("No risky patterns this time. Keep taking a break at least every two hours.");

  return { score, level, safety: safetyOf(score), grade: GRADES[level], incidents: evs.length, incidents_per_hour: perHour, by_level, by_type, time_by_type, longest_closure_s: r1(longest),
    risk_periods: periods, issues, summary: parts.join(" "), recommendations: recs, responses };
}

export function computeAnalytics(all, driver = "", days = 0) {
  const now = Date.now() / 1000;
  const sessions = all.filter((r) => !r.simulated && (!driver || (r.driver_label || "").toLowerCase() === driver.toLowerCase()) && (!days || r.started_at >= now - days * 86400))
    .sort((a, b) => a.started_at - b.started_at);
  const drivers = [...new Set(all.filter((r) => !r.simulated).map((r) => r.driver_label || "Driver"))].sort();
  const rows = sessions.map((r) => {
    const resp = summarizeResponses(r.responses || []);
    const tl = r.timeline || [];
    const avgK = (k) => { const v = tl.map((p) => p[k]).filter(finite); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null; };
    const micro = (r.events || []).filter((e) => e.event_type === "PROLONGED_EYE_CLOSURE").length;
    return { session_id: r.id, driver: r.driver_label, started_at: r.started_at, duration_min: r1((r.duration_s || 0) / 60), risk_score: r.risk_score ?? 0,
      safety: safetyOf(r.risk_score ?? 0), level: levelFor(r.risk_score ?? 0), incidents: (r.events || []).length, incidents_per_hour: (r.duration_s || 0) >= 600 ? r1((r.events || []).length / (r.duration_s / 3600)) : null,
      microsleeps: micro, alerts: resp.alerts, ignored: resp.ignored, median_response_s: resp.median_response_s, responsiveness: resp.responsiveness,
      avg_alertness: r1(avgK("attention")), avg_perclos: finite(avgK("perclos")) ? Math.round(avgK("perclos") * 1e4) / 1e4 : null };
  });
  const hours = rows.reduce((a, r) => a + r.duration_min, 0) / 60;
  const incidents = rows.reduce((a, r) => a + r.incidents, 0);
  const totals = { sessions: rows.length, driving_hours: r1(hours), incidents, incidents_per_hour: hours >= 0.5 ? r1(incidents / hours) : null,
    microsleeps: rows.reduce((a, r) => a + r.microsleeps, 0), avg_risk: rows.length ? r1(rows.reduce((a, r) => a + r.risk_score, 0) / rows.length) : 0 };
  totals.avg_safety = rows.length ? safetyOf(totals.avg_risk) : null;

  const tod = Array.from({ length: 24 }, (_, hour) => ({ hour, driving_min: 0, incidents: 0, per_hour: null }));
  for (const r of sessions) {
    const h = new Date(r.started_at * 1000).getHours();
    tod[h].driving_min += (r.duration_s || 0) / 60;
    for (const e of r.events || []) tod[new Date(e.started_at * 1000).getHours()].incidents++;
  }
  for (const t of tod) { t.driving_min = r1(t.driving_min); t.per_hour = t.driving_min >= 5 ? r1(t.incidents / (t.driving_min / 60)) : null; }

  const typeCount = {}, typeSessions = {};
  for (const r of sessions) {
    const seen = new Set();
    for (const e of r.events || []) { typeCount[e.event_type] = (typeCount[e.event_type] || 0) + 1; seen.add(e.event_type); }
    for (const t of seen) typeSessions[t] = (typeSessions[t] || 0) + 1;
  }
  const repeated = Object.entries(typeCount).map(([event_type, count]) => ({ event_type, label: LABELS[event_type] || event_type, count,
    sessions: typeSessions[event_type], share_of_sessions: rows.length ? typeSessions[event_type] / rows.length : 0 })).sort((a, b) => b.count - a.count);

  const eff = {};
  for (const r of sessions) for (const x of r.responses || []) (eff[x.event_type] ||= []).push(x);
  const alert_effectiveness = Object.entries(eff).map(([event_type, xs]) => {
    const s = summarizeResponses(xs);
    return { event_type, label: LABELS[event_type] || event_type, alerts: s.alerts, ignored_pct: s.alerts ? Math.round((100 * s.ignored) / s.alerts) : null,
      median_response_s: s.median_response_s, improved_pct: s.improved_pct, relapsed: s.relapsed };
  }).sort((a, b) => b.alerts - a.alerts);

  const onsets = sessions.map((r) => { const e = (r.events || []).filter((x) => x.event_type === "DROWSINESS_WARNING" || x.event_type === "FATIGUE_PREDICTED").sort((a, b) => a.started_at - b.started_at)[0];
    return e ? (e.started_at - r.started_at) / 60 : null; }).filter(finite);
  let trend = null;
  if (rows.length >= 4) {
    const half = rows.length >> 1, a = rows.slice(0, half), b = rows.slice(half);
    const m = (x) => x.reduce((p, q) => p + q.risk_score, 0) / x.length;
    const d = m(b) - m(a);
    trend = { direction: d > 5 ? "getting worse" : d < -5 ? "improving" : "steady", change: r1(d) };
  }
  const insights = [];
  if (!rows.length) insights.push("No monitored sessions in this period yet. Drive with Aperta to build your insights.");
  for (const r of repeated.slice(0, 2)) if (r.sessions >= 2) insights.push(`"${r.label}" recurs in ${r.sessions} of ${rows.length} sessions - it is a pattern, not a one-off.`);
  if (onsets.length >= 2) insights.push(`Fatigue signs typically start about ${Math.round(median(onsets))} minutes into a drive - plan a break before then.`);
  const worst = tod.filter((t) => t.per_hour !== null).sort((a, b) => b.per_hour - a.per_hour)[0];
  if (worst && worst.per_hour > 0) insights.push(`Most incidents per hour happen around ${String(worst.hour).padStart(2, "0")}:00.`);
  const badAlert = alert_effectiveness.find((x) => x.ignored_pct >= 30 && x.alerts >= 3);
  if (badAlert) insights.push(`${badAlert.ignored_pct}% of "${badAlert.label}" alerts were ignored - those are the ones to respond to.`);
  if (trend) insights.push(`Your safety score is ${trend.direction} over this period.`);
  if (rows.length && !insights.length) insights.push("No recurring problems found. Keep it up.");

  return { sessions: rows, drivers, totals, time_of_day: tod, repeated, alert_effectiveness, insights, trend,
    fatigue_onset_min: onsets.length ? median(onsets) : null };
}
