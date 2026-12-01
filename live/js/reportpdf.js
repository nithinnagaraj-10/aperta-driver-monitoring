// reportpdf.js - the session report as a real PDF file (same content as the
// printable page in report.js), drawn with the small writer in pdf.js.
import { A4, PdfDoc, dataUrlBytes, textWidth, wrap } from "./pdf.js";

const INK = "#111A2C", MUTED = "#6B778C", RULE = "#E3E8F0", BOX = "#F1F4F9", ACCENT = "#3D6299";
const LEVEL_COLORS = { critical: "#D63A47", high: "#E3672A", moderate: "#D99A1E", low: "#2A9D84" };
const fmtDur = (s) => (s === null || s === undefined ? "-" : s < 60 ? `${Number(s).toFixed(1)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`);
const fmtTime = (ts) => (ts ? new Date(ts * 1000).toLocaleTimeString() : "-");

export function buildReportPdf(d, LABELS) {
  const s = d.summary.session, a = d.analysis, m = d.summary.metrics || {};
  const doc = new PdfDoc(), M = 44, W = A4.w - 2 * M, BOTTOM = A4.h - 54;
  let y = 0;
  const need = (h) => { if (y + h > BOTTOM) { doc.addPage(); y = 56; } };
  const heading = (t) => { need(44); y += 26; doc.text(M, y, t, { size: 13, bold: true, color: INK }); y += 7; doc.line(M, y, M + W, y, { width: 1.2, color: RULE }); y += 16; };
  const para = (t, { size = 10, color = "#2B3447", bold = false, indent = 0 } = {}) => {
    for (const ln of wrap(t, size, W - indent, bold)) { need(size + 5); doc.text(M + indent, y, ln, { size, color, bold }); y += size + 5; }
  };

  // ---- header: mark, title, score
  y = 58;
  doc.circle(M + 9.5, y - 9, 6.3, { stroke: INK, width: 3.6 });
  doc.line(M + 19.5, y - 15, M + 19.5, y - 3, { width: 3.6, color: INK, cap: 1 });
  doc.circle(M + 9.5, y - 9, 2.1, { fill: ACCENT });
  doc.text(M + 30, y - 3, "aperta", { size: 13, bold: true, color: INK });
  y += 26;
  doc.text(M, y, "Driving session report", { size: 22, bold: true, color: INK });
  const lvlColor = LEVEL_COLORS[a.level] || ACCENT;
  doc.text(M + W, y - 4, String(Math.round(a.score)), { size: 34, bold: true, color: INK, align: "right" });
  y += 16;
  const meta = [s.driver_label || "Driver", `session ${s.id}`, new Date(s.started_at * 1000).toLocaleString(), fmtDur(d.summary.duration_s)]
    .concat(s.simulated ? ["simulation"] : []).join("  ·  ");
  doc.text(M, y, meta, { size: 9.5, color: MUTED });
  const badge = `${String(a.level).toUpperCase()} RISK`, bw = textWidth(badge, 8.5, true) + 14;
  doc.roundRect(M + W - bw, y - 10, bw, 15, 3, lvlColor);
  doc.text(M + W - bw / 2, y, badge, { size: 8.5, bold: true, color: "#FFFFFF", align: "center" });
  doc.text(M + W - bw - 6, y, "risk out of 100", { size: 8, color: MUTED, align: "right" });
  y += 12;
  doc.line(M, y, M + W, y, { width: 2.2, color: ACCENT });
  y += 6;

  // ---- summary + stats
  heading("Summary");
  para(a.summary);
  y += 8;
  const pick = (v, f) => (v === null || v === undefined ? "-" : f(v));
  const stats = [[String(a.incidents), "Incidents"], [`${a.by_level.critical} / ${a.by_level.high}`, "Critical / high"],
    [a.longest_closure_s ? fmtDur(a.longest_closure_s) : "none", "Longest eye closure"],
    [pick(m.avg_attention, (v) => String(Math.round(v))), "Average safety score"],
    [pick(m.avg_perclos, (v) => `${(v * 100).toFixed(1)}%`), "Average PERCLOS"],
    [pick(m.face_visible_ratio, (v) => `${Math.round(v * 100)}%`), "Face visible"]];
  const bxw = (W - 2 * 10) / 3, bxh = 44;
  need(2 * bxh + 10);
  stats.forEach(([v, l], i) => {
    const bx = M + (i % 3) * (bxw + 10), by = y + Math.floor(i / 3) * (bxh + 10);
    doc.roundRect(bx, by, bxw, bxh, 5, BOX);
    doc.text(bx + 12, by + 20, v, { size: 15, bold: true, color: INK });
    doc.text(bx + 12, by + 35, l, { size: 9, color: MUTED });
  });
  y += 2 * bxh + 10;

  // ---- timeline chart
  const tl = d.timeline || [];
  heading("Timeline");
  if (tl.length > 1) {
    const H = 150, t0 = tl[0].ts, span = Math.max(1, tl[tl.length - 1].ts - t0);
    need(H + 30);
    const X = (t) => M + Math.max(0, Math.min(1, (t - t0) / span)) * W, Yv = (v) => y + H - (Math.max(0, Math.min(100, v)) / 100) * H;
    doc.rect(M, y, W, H, { fill: "#F7F9FC" });
    for (const g of [25, 50, 75]) doc.line(M, Yv(g), M + W, Yv(g), { width: 0.5, color: RULE });
    for (const e of d.events) {
      const x1 = X(e.started_at), x2 = X(e.ended_at || e.started_at + (e.duration_s || 0));
      doc.rect(x1, y, Math.max(1.5, x2 - x1), H, { fill: LEVEL_COLORS[e.risk_level] || "#D99A1E", opacity: 0.18 });
    }
    const series = (k, f = (v) => v) => tl.map((p) => (p[k] === null || p[k] === undefined ? null : [X(p.ts), Yv(f(p[k]))]));
    doc.polyline(series("openness", (v) => v * 80), { width: 0.7, color: "#2F5FD0" });
    doc.polyline(series("fatigue_index"), { width: 1.1, color: "#D63A47" });
    doc.polyline(series("attention"), { width: 1.5, color: "#2A9D84" });
    y += H + 14;
    let lx = M;
    for (const [c, l] of [["#2A9D84", "Safety score"], ["#D63A47", "Fatigue index"], ["#2F5FD0", "Eye openness"]]) {
      doc.line(lx, y - 3, lx + 14, y - 3, { width: 2, color: c });
      doc.text(lx + 18, y, l, { size: 8.5, color: MUTED });
      lx += 26 + textWidth(l, 8.5);
    }
    doc.text(M + W, y, `Shaded: incidents  ·  ${fmtTime(t0)} - ${fmtTime(t0 + span)}`, { size: 8.5, color: MUTED, align: "right" });
    y += 6;
  } else para("Not enough measurements for a chart.", { color: MUTED });

  // ---- incidents table
  heading("Incidents");
  if (d.events.length) {
    const cols = [[0, "Time"], [78, "Type"], [250, "Duration"], [320, "Peak level"], [400, "Severity"]];
    const header = () => {
      for (const [cx, t] of cols) doc.text(M + cx, y, t, { size: 9, bold: true, color: INK });
      y += 6; doc.line(M, y, M + W, y, { width: 0.8, color: RULE }); y += 13;
    };
    need(40); header();
    for (const e of d.events) {
      if (y + 18 > BOTTOM) { doc.addPage(); y = 56; header(); }
      doc.text(M, y, fmtTime(e.started_at), { size: 9.5 });
      doc.text(M + 78, y, LABELS[e.event_type] || e.event_type, { size: 9.5 });
      doc.text(M + 250, y, fmtDur(e.duration_s), { size: 9.5 });
      doc.text(M + 320, y, String(e.peak_level || ""), { size: 9.5 });
      const sev = `${String(e.risk_level).toUpperCase()} ${Math.round(e.risk_score)}`, sw = textWidth(sev, 8, true) + 10;
      doc.roundRect(M + 400, y - 9, sw, 12.5, 3, LEVEL_COLORS[e.risk_level] || "#999999");
      doc.text(M + 405, y, sev, { size: 8, bold: true, color: "#FFFFFF" });
      y += 6; doc.line(M, y, M + W, y, { width: 0.5, color: RULE }); y += 13;
    }
  } else para("No incidents.");

  // ---- risk periods and responses
  if (a.risk_periods && a.risk_periods.length) {
    heading("Risk periods");
    for (const p of a.risk_periods) para(`${fmtTime(p.start)} - ${fmtTime(p.end)}    ${p.reasons.join(", ") || "low alertness"}    (${p.level})`);
  }
  if (a.responses && a.responses.alerts) {
    heading("Response to alerts");
    para(`${a.responses.alerts} alerts  ·  median response ${a.responses.median_response_s ?? "-"} s  ·  ignored ${a.responses.ignored}  ·  responsiveness ${a.responses.responsiveness ?? "-"}/100`);
  }

  // ---- snapshots
  const snaps = (d.snapshots || []).filter((x) => x.available && x.url && String(x.url).startsWith("data:image/jpeg")).slice(0, 12);
  if (snaps.length) {
    heading("Incident snapshots");
    const gw = (W - 2 * 10) / 3, gh = gw * 0.75;
    for (let i = 0; i < snaps.length; i += 3) {
      need(gh + 26);
      snaps.slice(i, i + 3).forEach((sn, j) => {
        const gx = M + j * (gw + 10);
        let bytes = null;
        try { bytes = dataUrlBytes(sn.url); } catch { /* unreadable image: draw a placeholder */ }
        if (!bytes || !doc.image(bytes, gx, y, gw, gh)) doc.rect(gx, y, gw, gh, { fill: BOX });
        doc.text(gx, y + gh + 12, `${LABELS[sn.event_type] || sn.event_type} · ${sn.kind} · ${fmtTime(sn.ts)}`, { size: 8, color: MUTED });
      });
      y += gh + 24;
    }
  }

  // ---- precautions and note
  heading("Precautions for next time");
  for (const r of a.recommendations) {
    const lines = wrap(r, 10, W - 14);
    need(lines.length * 15);
    doc.circle(M + 3, y - 3.5, 1.6, { fill: ACCENT });
    for (const ln of lines) { doc.text(M + 14, y, ln, { size: 10, color: "#2B3447" }); y += 15; }
  }
  y += 10;
  para("Scores are transparent heuristics from visual indicators (eye closure, blinking, yawning, head pose, phone), not a validated crash-risk model or a medical assessment. Aperta is a student prototype.", { size: 8.5, color: MUTED });

  // ---- footer on every page
  const n = doc.pageCount, made = new Date().toLocaleString();
  for (let i = 0; i < n; i++) {
    doc.usePage(i);
    doc.line(M, A4.h - 38, M + W, A4.h - 38, { width: 0.5, color: RULE });
    doc.text(M, A4.h - 26, `Aperta  ·  session ${s.id}  ·  generated ${made}`, { size: 8, color: MUTED });
    doc.text(M + W, A4.h - 26, `Page ${i + 1} of ${n}`, { size: 8, color: MUTED, align: "right" });
  }
  return doc.toBlob(`Aperta report - session ${s.id}`);
}
