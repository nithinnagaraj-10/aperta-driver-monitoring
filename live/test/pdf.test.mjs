// The in-browser PDF writer and the session report built with it.
import assert from "node:assert/strict";
import { test } from "node:test";
import { PdfDoc, jpegInfo, textWidth, wrap } from "../js/pdf.js";
import { buildReportPdf } from "../js/reportpdf.js";
import { analyseSession } from "../js/analysis.js";
import { LABELS } from "../js/core.js";

// a valid 2x1 baseline JPEG (tiny, generated once with Pillow)
const JPEG_B64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAYEBQYFBAYGBQYHBwYIChAKCgkJChQODwwQFxQYGBcUFhYaHSUfGhsjHBYWICwgIyYnKSopGR8tMC0oMCUoKSj/2wBDAQcHBwoIChMKChMoGhYaKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCj/wAARCAABAAIDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDnKKKK8Q/UD//Z";

async function bytesOf(blob) { return new Uint8Array(await blob.arrayBuffer()); }
const latin1 = (b) => Array.from(b, (c) => String.fromCharCode(c)).join("");

/** Checks the cross-reference table points at every object and the trailer is sound. */
function assertWellFormed(text) {
  assert.ok(text.startsWith("%PDF-1.4"), "header");
  assert.ok(text.trimEnd().endsWith("%%EOF"), "EOF marker");
  const sx = Number(text.match(/startxref\n(\d+)\n%%EOF\s*$/)[1]);
  assert.equal(text.slice(sx, sx + 4), "xref", "startxref points at the xref table");
  const [, count] = text.slice(sx).match(/^xref\n0 (\d+)\n/).map(Number);
  const rows = text.slice(sx).split("\n").slice(3, 3 + count - 1);
  rows.forEach((row, i) => {
    const off = Number(row.slice(0, 10));
    assert.equal(text.slice(off, off + `${i + 1} 0 obj`.length), `${i + 1} 0 obj`, `object ${i + 1} offset`);
  });
  for (const m of text.matchAll(/<< \/Length (\d+) >>\nstream\n/g)) {
    const start = m.index + m[0].length, len = Number(m[1]);
    assert.equal(text.slice(start + len, start + len + 10), "\nendstream", "stream length matches");
  }
}

test("text measurement and wrapping", () => {
  assert.equal(textWidth("aaaa", 10), 22.24);
  assert.ok(textWidth("W", 10, true) > textWidth("i", 10, true));
  const lines = wrap("one two three four five six seven eight nine ten", 10, 60);
  assert.ok(lines.length > 2 && lines.every((l) => textWidth(l, 10) <= 60 || !l.includes(" ")));
});

test("a document with text, shapes and an image is well formed", async () => {
  const jpg = Uint8Array.from(Buffer.from(JPEG_B64, "base64"));
  assert.deepEqual(jpegInfo(jpg), { width: 2, height: 1, components: 3 });
  const doc = new PdfDoc();
  doc.text(40, 60, "Hello (world) \\ · – ×", { size: 14, bold: true });
  doc.rect(40, 80, 100, 40, { fill: "#ff0000", opacity: 0.3 });
  doc.polyline([[40, 200], [80, 220], null, [100, 200], [140, 260]], { color: "#00ff00" });
  assert.equal(doc.image(jpg, 40, 300, 120, 60), true);
  assert.equal(doc.image(new Uint8Array([1, 2, 3]), 40, 300, 10, 10), false, "non-JPEG is refused");
  doc.addPage().text(40, 60, "page two");
  const text = latin1(await bytesOf(doc.toBlob("t")));
  assertWellFormed(text);
  assert.match(text, /\/Count 2/);
  assert.match(text, /\/Filter \/DCTDecode/);
  assert.match(text, /\(Hello \\\(world\\\) \\\\ \\267 \\226 \\327\) Tj/);
});

test("the session report renders to a valid multi-section PDF", async () => {
  const snap = `data:image/jpeg;base64,${JPEG_B64}`;
  const ev = (id, type, t, dur, lvl, score) => ({ id, event_type: type, started_at: t, ended_at: t + dur, duration_s: dur, evidence: {}, risk_score: score, risk_level: lvl, peak_level: "warning" });
  const t0 = 1_760_000_000;
  const events = Array.from({ length: 40 }, (_, i) => ev(i + 1, ["LOOKING_AWAY", "PHONE_DETECTED", "PROLONGED_EYE_CLOSURE"][i % 3], t0 + 10 + i * 20, 3, ["moderate", "high", "critical"][i % 3], 40 + i));
  const rec = { id: 7, driver_label: "Test driver (night)", started_at: t0, ended_at: t0 + 900, duration_s: 900, simulated: 0, events,
    timeline: Array.from({ length: 900 }, (_, i) => ({ ts: t0 + i, attention: 100 - (i % 60), fatigue_index: i % 40, openness: i % 7 ? 0.9 : null })),
    responses: [], snapshots: events.slice(0, 7).map((e, i) => ({ id: i, event_id: e.id, event_type: e.event_type, kind: "started", ts: e.started_at, url: snap, available: true })) };
  const analysis = analyseSession(rec);
  const d = { summary: { session: rec, duration_s: 900, metrics: { avg_attention: 71.4, avg_perclos: 0.063, face_visible_ratio: 0.91 } },
    events, timeline: rec.timeline, snapshots: rec.snapshots, analysis };
  const text = latin1(await bytesOf(buildReportPdf(d, LABELS)));
  assertWellFormed(text);
  const pages = Number(text.match(/\/Type \/Pages \/Count (\d+)/)[1]);
  assert.ok(pages >= 2, `40 incidents and 7 snapshots need more than one page (got ${pages})`);
  assert.equal((text.match(/\/Subtype \/Image/g) || []).length, 7, "every snapshot embedded");
  for (const s of ["Driving session report", "Summary", "Timeline", "Incidents", "Incident snapshots", "Precautions for next time", `Page ${pages} of ${pages}`])
    assert.ok(text.includes(`(${s})`) || text.includes(s), `contains ${s}`);
});
