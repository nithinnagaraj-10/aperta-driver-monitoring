// report.js - printable session report (Print → Save as PDF).
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const time = (ts) => (ts ? new Date(ts * 1000).toLocaleTimeString() : "—");
const dur = (s) => (s === null || s === undefined ? "—" : s < 60 ? `${Number(s).toFixed(1)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`);
const COLORS = { critical: "#d63a47", high: "#e3672a", moderate: "#d99a1e", low: "#2a9d84" };

export function buildReportHtml(d, LABELS) {
  const s = d.summary.session, a = d.analysis, m = d.summary.metrics || {};
  const tl = d.timeline || [];
  let chart = "<p class='muted'>Not enough measurements for a chart.</p>";
  if (tl.length > 1) {
    const W = 900, H = 200, t0 = tl[0].ts, span = Math.max(1, tl[tl.length - 1].ts - t0);
    const X = (t) => ((t - t0) / span) * W, Y = (v) => H - (Math.max(0, Math.min(100, v)) / 100) * H;
    const path = (k, f = (v) => v) => tl.map((p, i) => (p[k] === null || p[k] === undefined ? "" : `${i ? "L" : "M"}${X(p.ts).toFixed(1)},${Y(f(p[k])).toFixed(1)}`)).join(" ");
    const bands = d.events.map((e) => `<rect x="${X(e.started_at)}" y="0" width="${Math.max(2, X(e.ended_at || e.started_at + e.duration_s) - X(e.started_at))}" height="${H}" fill="${COLORS[e.risk_level] || "#d99a1e"}" opacity=".18"/>`).join("");
    chart = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" class="chart">${bands}
      <path d="${path("attention")}" fill="none" stroke="#2a9d84" stroke-width="2"/>
      <path d="${path("fatigue_index")}" fill="none" stroke="#d63a47" stroke-width="1.6"/>
      <path d="${path("openness", (v) => v * 80)}" fill="none" stroke="#2f5fd0" stroke-width="1"/></svg>
      <p class="muted">Green: alertness · Red: fatigue index · Blue: eye openness · Shaded: incidents. ${time(t0)} – ${time(t0 + span)}</p>`;
  }
  const snaps = d.snapshots.filter((x) => x.available && x.url).slice(0, 12);
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Aperta report — session ${s.id}</title>
<style>
  body { font: 14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; color: #111a2c; margin: 32px auto; max-width: 960px; padding: 0 24px; }
  h1 { font-size: 26px; margin: 0; } h2 { font-size: 17px; margin: 26px 0 8px; border-bottom: 2px solid #e3e8f0; padding-bottom: 4px; }
  .head { display: flex; justify-content: space-between; align-items: flex-end; gap: 20px; border-bottom: 3px solid #2f5fd0; padding-bottom: 12px; }
  .score { font-size: 42px; font-weight: 800; line-height: 1; } .lvl { display: inline-block; padding: 2px 10px; border-radius: 6px; color: #fff; font-weight: 700; text-transform: uppercase; font-size: 12px; }
  .stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; } .stats div { background: #f1f4f9; border-radius: 8px; padding: 10px 12px; } .stats b { display: block; font-size: 20px; }
  table { width: 100%; border-collapse: collapse; } th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #e3e8f0; font-size: 13px; }
  .chart { width: 100%; height: 200px; background: #f7f9fc; border-radius: 8px; } .muted { color: #6b778c; font-size: 12px; }
  .shots { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; } .shots img { width: 100%; border-radius: 6px; } .shots figure { margin: 0; font-size: 12px; }
  .print { position: fixed; top: 16px; right: 16px; background: #2f5fd0; color: #fff; border: 0; border-radius: 8px; padding: 10px 16px; font-weight: 700; }
  @media print { .print { display: none; } body { margin: 0 auto; } h2 { break-after: avoid; } figure, tr { break-inside: avoid; } }
</style></head><body>
<p class="muted print">Use your browser's Print (Ctrl+P / ⌘P) → Save as PDF</p>
<div class="head"><div><h1>Aperta driving session report</h1><div class="muted">${esc(s.driver_label || "Driver")} · session ${s.id} · ${new Date(s.started_at * 1000).toLocaleString()} · ${dur(d.summary.duration_s)}${s.simulated ? " · simulation" : ""}</div></div>
<div style="text-align:right"><div class="score">${Math.round(a.score)}<small style="font-size:16px">/100</small></div><span class="lvl" style="background:${COLORS[a.level]}">${esc(a.level)} risk</span></div></div>
<h2>Summary</h2><p>${esc(a.summary)}</p>
<div class="stats"><div><b>${a.incidents}</b>Incidents</div><div><b>${a.by_level.critical} / ${a.by_level.high}</b>Critical / high</div><div><b>${a.longest_closure_s ? dur(a.longest_closure_s) : "none"}</b>Longest eye closure</div>
<div><b>${m.avg_attention === null || m.avg_attention === undefined ? "—" : Math.round(m.avg_attention)}</b>Average alertness</div><div><b>${m.avg_perclos === null || m.avg_perclos === undefined ? "—" : (m.avg_perclos * 100).toFixed(1) + "%"}</b>Average PERCLOS</div>
<div><b>${m.face_visible_ratio === null || m.face_visible_ratio === undefined ? "—" : Math.round(m.face_visible_ratio * 100) + "%"}</b>Face visible</div></div>
<h2>Timeline</h2>${chart}
<h2>Incidents</h2>${d.events.length ? `<table><thead><tr><th>Time</th><th>Type</th><th>Duration</th><th>Peak level</th><th>Severity</th></tr></thead><tbody>${d.events.map((e) => `<tr><td>${time(e.started_at)}</td><td>${esc(LABELS[e.event_type] || e.event_type)}</td><td>${dur(e.duration_s)}</td><td>${esc(e.peak_level)}</td><td><span class="lvl" style="background:${COLORS[e.risk_level]}">${esc(e.risk_level)} ${Math.round(e.risk_score)}</span></td></tr>`).join("")}</tbody></table>` : "<p>No incidents.</p>"}
${a.risk_periods.length ? `<h2>Risk periods</h2><table><tbody>${a.risk_periods.map((p) => `<tr><td>${time(p.start)} – ${time(p.end)}</td><td>${esc(p.reasons.join(", ") || "low alertness")}</td><td>${esc(p.level)}</td></tr>`).join("")}</tbody></table>` : ""}
${a.responses && a.responses.alerts ? `<h2>Response to alerts</h2><p>${a.responses.alerts} alerts · median response ${a.responses.median_response_s ?? "—"} s · ignored ${a.responses.ignored} · responsiveness ${a.responses.responsiveness ?? "—"}/100</p>` : ""}
${snaps.length ? `<h2>Incident snapshots</h2><div class="shots">${snaps.map((x) => `<figure><img src="${x.url}" alt=""><figcaption>${esc(LABELS[x.event_type] || x.event_type)} · ${esc(x.kind)} · ${time(x.ts)}</figcaption></figure>`).join("")}</div>` : ""}
<h2>Precautions for next time</h2><ul>${a.recommendations.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>
<p class="muted">Scores are transparent heuristics from visual indicators (eye closure, blinking, yawning, head pose, phone), not a validated crash-risk model or a medical assessment. Aperta is a student prototype. Generated ${new Date().toLocaleString()} in the browser.</p>
</body></html>`;
}
