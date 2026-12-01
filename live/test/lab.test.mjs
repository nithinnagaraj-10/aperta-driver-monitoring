// Every Lab scenario through the real decision engine, headless (mirrors tests/test_lab.py).
import assert from "node:assert/strict";
import { test } from "node:test";
import { CONFIG } from "../js/core.js";
import { Monitor } from "../js/engine.js";
import { SCENARIOS, scenarioFace, scenarioPerson } from "../js/lab.js";
import { analyseSession, computeAnalytics, summarizeResponses } from "../js/analysis.js";
import { zipFiles } from "../js/zip.js";

function run(sc) {
  const m = new Monitor(CONFIG), fps = 15, actions = [...sc.actions];
  const seen = new Set();
  let countdown = false, frame = 0;
  for (let t = 0; t < sc.duration; t += 1 / fps, frame++) {
    while (actions.length && t >= actions[0][0]) { actions.shift(); m.acknowledge(t); }
    const f = scenarioFace(sc, t);
    const phone = sc.phonePhases.some(([a, b]) => t >= a && t < b);
    const s = m.step(t, t * 1000, {
      face: f ? { leftEar: f.ear, rightEar: f.ear, mar: f.mar, leftEyeWidth: 40, rightEyeWidth: 40, blinkLeft: null, blinkRight: null } : null,
      pose: f ? { yaw: f.yaw, pitch: f.pitch } : null, phoneRan: frame % 3 === 0, phoneScore: phone ? 0.82 : 0, personScore: scenarioPerson(sc, t) ? 0.9 : 0 });
    for (const tr of s.transitions) if (tr.kind === "started") seen.add(tr.type);
    if (s.emergency.state === "countdown") countdown = true;
  }
  return { seen, countdown, monitor: m };
}

for (const sc of SCENARIOS) {
  test(`lab scenario: ${sc.title}`, () => {
    const { seen, countdown } = run(sc);
    for (const [type, want] of Object.entries(sc.expect)) {
      if (type === "FATIGUE_PREDICTED") continue;      // needs the browser-side trend model
      assert.equal(seen.has(type), want, `${type} expected ${want}, saw [${[...seen]}]`);
    }
    if (sc.expectEmergency !== null) assert.equal(countdown, sc.expectEmergency, "emergency countdown");
  });
}

test("analysis of an empty and a busy session never throws", () => {
  const empty = analyseSession({ events: [], timeline: [], responses: [], duration_s: 0 });
  assert.equal(empty.incidents, 0);
  assert.equal(empty.level, "low");
  const ev = (type, t, score, lvl) => ({ id: t, event_type: type, started_at: t, ended_at: t + 3, duration_s: 3, evidence: { closure_s: 3 }, risk_score: score, risk_level: lvl, peak_level: "critical" });
  const busy = analyseSession({ driver_label: "A", duration_s: 900, events: [ev("PROLONGED_EYE_CLOSURE", 10, 95, "critical"), ev("LOOKING_AWAY", 50, 70, "high")],
    timeline: Array.from({ length: 900 }, (_, i) => ({ ts: i, risk_score: i % 100, attention: 100 - (i % 100) })), responses: [] });
  assert.ok(busy.score > 50 && busy.risk_periods.length > 0 && busy.recommendations.length > 1);
  assert.equal(busy.longest_closure_s, 3);
});

test("response summary and analytics handle odd data", () => {
  assert.equal(summarizeResponses([]).responsiveness, null);
  const r = summarizeResponses([{ outcome: "acknowledged", response_s: 2, ignored: 0, escalated: 0, relapsed: 0, improved: 1 },
    { outcome: "self_corrected", response_s: 12, ignored: 1, escalated: 1, relapsed: 1, improved: 0 }]);
  assert.equal(r.alerts, 2); assert.equal(r.median_response_s, 7); assert.equal(r.improved_pct, 50);
  const a = computeAnalytics([{ id: 1, simulated: 0, driver_label: "X", started_at: 1e9, duration_s: 3600, risk_score: 40, events: [], timeline: [], responses: [], snapshots: [] },
    { id: 2, simulated: 1, driver_label: "Lab", started_at: 1e9, duration_s: 10, risk_score: 90, events: [], timeline: [], responses: [], snapshots: [] }]);
  assert.equal(a.totals.sessions, 1, "simulations are excluded from insights");
  assert.equal(a.time_of_day.length, 24);
});

test("zip export is a valid archive", async () => {
  const blob = zipFiles([{ name: "a.txt", data: "hello" }, { name: "dir/b.bin", data: new Uint8Array([0, 1, 2, 255]) }]);
  const b = new Uint8Array(await blob.arrayBuffer());
  assert.deepEqual([...b.slice(0, 4)], [0x50, 0x4b, 0x03, 0x04]);
  const eocd = b.length - 22;
  assert.deepEqual([...b.slice(eocd, eocd + 4)], [0x50, 0x4b, 0x05, 0x06]);
  assert.equal(b[eocd + 10], 2, "two entries");
});
