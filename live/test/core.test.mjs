// Run: node --test live/test
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  Alerts, CONFIG, Drowsiness, Emergency, LookingAway, PhoneConfirm, eyeAspectRatio, liveRisk,
  measureFace, percentile, poseFromMatrix, riskFactors,
} from "../js/core.js";
import { Monitor } from "../js/engine.js";

const FPS = 20;
const open = { leftEar: 0.3, rightEar: 0.3, mar: 0.1, leftEyeWidth: 40, rightEyeWidth: 40, blinkLeft: 0.05, blinkRight: 0.05 };
const shut = { ...open, leftEar: 0.05, rightEar: 0.05, blinkLeft: 0.95, blinkRight: 0.95 };
const forward = { yaw: 0, pitch: 0 };

function run(mon, seconds, fn, t0 = 0) {
  let s;
  for (let i = 0; i < seconds * FPS; i++) {
    const t = t0 + i / FPS;
    s = mon.step(t, 1e9 + t, fn(t));
  }
  return s;
}

test("percentile matches numpy linear interpolation", () => {
  assert.equal(percentile([1, 2, 3, 4], 50), 2.5);
  assert.equal(percentile([5], 85), 5);
  assert.ok(Number.isNaN(percentile([], 50)));
});

test("EAR of a degenerate eye is 0, normal open eye ~0.3", () => {
  assert.equal(eyeAspectRatio([[0, 0], [0, 0], [0, 0], [0, 0], [0, 0], [0, 0]]), 0);
  const e = eyeAspectRatio([[0, 0], [10, -6], [20, -6], [30, 0], [20, 3], [10, 3]]);
  assert.ok(Math.abs(e - 0.3) < 1e-9);
});

test("measureFace rejects garbage", () => {
  assert.equal(measureFace(null), null);
  assert.equal(measureFace([]), null);
  assert.equal(measureFace(Array(478).fill([NaN, 1])), null);
  assert.equal(measureFace(Array(478).fill([1, 1])), null);   // zero-width eyes
});

test("poseFromMatrix: identity is straight ahead, garbage is null", () => {
  const p = poseFromMatrix([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
  assert.ok(Math.abs(p.yaw) < 1e-9 && Math.abs(p.pitch) < 1e-9);
  assert.equal(poseFromMatrix([1, 2]), null);
  assert.equal(poseFromMatrix(Array(16).fill(NaN)), null);
  const a = 0.6;   // rotation about Y by a radians
  const y = poseFromMatrix([Math.cos(a), 0, -Math.sin(a), 0, 0, 1, 0, 0, Math.sin(a), 0, Math.cos(a), 0, 0, 0, 0, 1]);
  assert.ok(Math.abs(Math.abs(y.yaw) - a * 180 / Math.PI) < 1e-6, JSON.stringify(y));
});

test("a normal blink is counted, not alarmed", () => {
  const m = new Monitor();
  run(m, 10, () => ({ face: open, pose: forward }));
  const s = run(m, 0.2, () => ({ face: shut, pose: forward }), 10);
  run(m, 2, () => ({ face: open, pose: forward }), 10.2);
  assert.equal(s.level, null);
  assert.equal(m.drowsy.blinkCount, 1);
});

test("eyes closed 1.5 s -> critical alarm; 4 s -> emergency countdown", () => {
  const m = new Monitor();
  run(m, 10, () => ({ face: open, pose: forward }));
  let s = run(m, 2, () => ({ face: shut, pose: forward }), 10);
  assert.equal(s.current.type, "PROLONGED_EYE_CLOSURE");
  assert.equal(s.level, "critical");
  assert.ok(s.risk.score >= 80);
  s = run(m, 2.5, () => ({ face: shut, pose: forward }), 12);
  assert.equal(s.level, "emergency");
  assert.equal(s.emergency.state, "countdown");
  assert.equal(s.risk.level, "emergency");
});

test("emergency countdown auto-cancels when the driver recovers, notifies when not", () => {
  const m = new Monitor();
  run(m, 10, () => ({ face: open, pose: forward }));
  run(m, 5, () => ({ face: shut, pose: forward }), 10);
  let s = run(m, 6, () => ({ face: open, pose: forward }), 15);
  assert.equal(s.emergency.state, "idle");

  const m2 = new Monitor();
  run(m2, 10, () => ({ face: open, pose: forward }));
  let notified = false;
  for (let i = 0; i < 25 * FPS; i++) {
    const t = 10 + i / FPS;
    s = m2.step(t, t, { face: shut, pose: forward });
    if (s.emergency.event === "notify") notified = true;
  }
  assert.ok(notified, "contacts were never notified");
  assert.equal(s.emergency.state, "notified");
});

test("acknowledge mutes the alarm but a new escalation breaks through", () => {
  const a = new Alerts();
  a.update(0, 0, { LOOKING_AWAY: {} });
  assert.equal(a.alarmLevel(0.1), "warning");
  a.acknowledge(0.2);
  assert.equal(a.alarmLevel(0.3), null);
  a.update(6, 6, { LOOKING_AWAY: {} });              // escalates to critical after 5 s
  assert.equal(a.level(), "critical");
  assert.equal(a.alarmLevel(6), "critical");
});

test("looking away needs 2 s sustained, recovers after looking back", () => {
  const m = new Monitor();
  m.looking.setBaseline(0, 0);
  run(m, 5, () => ({ face: open, pose: forward }));
  let s = run(m, 1, () => ({ face: open, pose: { yaw: 50, pitch: 0 } }), 5);
  assert.equal(s.dist.lookingAway, false);
  s = run(m, 2, () => ({ face: open, pose: { yaw: 50, pitch: 0 } }), 6);
  assert.equal(s.dist.lookingAway, true);
  assert.equal(s.current.type, "LOOKING_AWAY");
  s = run(m, 3, () => ({ face: open, pose: forward }), 8);
  assert.equal(s.dist.lookingAway, false);
  s = run(m, 3, () => ({ face: open, pose: forward }), 11);
  assert.equal(s.level, null);
});

test("looking-away baseline is learned automatically", () => {
  const l = new LookingAway();
  for (let i = 0; i < 200; i++) l.update(i / 20, { yaw: 12, pitch: -8 });
  assert.ok(l.baseline && Math.abs(l.baseline.yaw - 12) < 0.5 && Math.abs(l.baseline.pitch + 8) < 0.5);
  assert.equal(l.state.lookingAway, false);
});

test("face missing 3 s -> FACE_NOT_VISIBLE", () => {
  const m = new Monitor();
  run(m, 3, () => ({ face: open, pose: forward }));
  const s = run(m, 4, () => ({ face: null, pose: null }), 3);
  assert.equal(s.current.type, "FACE_NOT_VISIBLE");
});

test("phone needs M-of-N confirmation and clears", () => {
  const p = new PhoneConfirm();
  assert.equal(p.update(0, true, 0.9).active, false);
  for (let i = 1; i < 4; i++) p.update(i * 0.1, true, 0.9);
  assert.equal(p.update(0.5, false, null).active, true);
  assert.equal(p.update(3, true, 0.1).active, false);
  const q = new PhoneConfirm();
  for (let i = 0; i < 20; i++) q.update(i, true, i % 3 === 0 ? 0.9 : 0.1);   // flicker
  assert.equal(q.active, false);
});

test("fatigue: frequent long blinks raise a drowsiness warning", () => {
  const d = new Drowsiness();
  let t = 0;
  for (let k = 0; k < 4; k++) {
    for (let i = 0; i < 40; i++, t += 0.05) d.update(t, 0.3, 0.1);
    for (let i = 0; i < 16; i++, t += 0.05) d.update(t, 0.05, 0.1);     // 0.8 s closure
  }
  for (let i = 0; i < 10; i++, t += 0.05) d.update(t, 0.3, 0.1);
  assert.ok(d.state.longBlinks >= 3, JSON.stringify(d.state));
  assert.equal(d.state.warning, true);
});

test("yawns use a personal threshold for a mouth that rests open", () => {
  const m = new Monitor();
  const restOpen = { ...open, mar: 0.55 };
  const s = run(m, 40, () => ({ face: restOpen, pose: forward }));
  assert.ok(m.drowsy.marThreshold > 0.6);
  assert.equal(s.drowsy.yawnCount, 0);
});

test("narrow eyes (EAR 0.17 open) are not treated as closed once learned", () => {
  const m = new Monitor();
  const narrow = { ...open, leftEar: 0.17, rightEar: 0.17, blinkLeft: null, blinkRight: null };
  const s = run(m, 30, () => ({ face: narrow, pose: forward }));
  assert.equal(s.drowsy.eyesClosed, false);
  assert.equal(s.level, null);
});

test("hostile inputs never throw", () => {
  const m = new Monitor();
  const bad = [undefined, null, {}, { leftEar: NaN, rightEar: Infinity, mar: -1, leftEyeWidth: 0, rightEyeWidth: -5 },
    { ...open, mar: "x" }, { ...open, blinkLeft: NaN }];
  const poses = [null, {}, { yaw: NaN, pitch: 1 }, { yaw: 1e308, pitch: -1e308 }];
  let t = 0;
  for (let k = 0; k < 2000; k++, t += 0.05) {
    const face = bad[k % bad.length] ?? null;
    const s = m.step(t, t, { face: face && typeof face === "object" && "leftEar" in face ? face : null,
      pose: poses[k % poses.length], phoneRan: k % 3 === 0, phoneScore: [NaN, 0.9, null, -1][k % 4] });
    assert.ok(Number.isFinite(s.risk.score), `risk NaN at ${k}`);
  }
  // time going backwards / huge jumps
  for (const tt of [5, 1e9, 3, 1e9 + 0.05]) m.step(tt, tt, { face: open, pose: forward });
});

test("risk: emergency only through the alarm path; cap is honest", () => {
  const f = riskFactors({ facePresent: true, missingS: 0, drowsy: { eyesClosed: true, closureS: 10, coverage: 1, perclos: 1, longBlinks: 3, yawns: 3, yawning: true }, dist: null, phone: true });
  const r = liveRisk(f, null, true);
  assert.equal(r.score, 85);
  assert.notEqual(r.level, "emergency");
  assert.equal(liveRisk(f, "emergency", true).level, "emergency");
  assert.equal(liveRisk([], null, false).level, "idle");
});

test("emergency: cancel blocks re-trigger for 60 s; cooldown stops repeat notify", () => {
  const e = new Emergency();
  e.update(0, "emergency", "x", false);
  assert.equal(e.state, "countdown");
  e.cancel(1);
  e.update(30, "emergency", "x", false);
  assert.equal(e.state, "idle");
  e.update(62, "emergency", "x", false);
  assert.equal(e.state, "countdown");
  assert.equal(e.update(78, "emergency", "x", false), "notify");
  e.allClear();
  e.update(80, "emergency", "x", false);
  assert.equal(e.update(96, "emergency", "x", false), "cooldown");
});

test("long session stays bounded in memory", () => {
  const m = new Monitor();
  run(m, 600, (t) => ({ face: (t * 3) % 5 < 0.15 ? shut : open, pose: forward }));
  assert.ok(m.drowsy.samples.length <= 60 * FPS + 5);
  assert.ok(m.eyes.ear.left.length <= CONFIG.adaptive.historyS * CONFIG.adaptive.sampleHz);
  assert.ok(m.timeline.length <= 601);
});

// ---- regression: normal blinking by a driver whose eyes rest a little narrow
// (openness hovers between the closed and open thresholds) must not read as fatigue.
import { Drowsiness as D2 } from "../js/core.js";
test("normal blinks with narrow resting eyes do not raise fatigue", () => {
  const d = new D2(); const fps = 20;
  let st;
  for (let i = 0; i < 90 * fps; i++) {
    const t = i / fps, ph = t % 3;                     // a blink every 3 s
    // resting openness 0.6 (between closed 0.5 and open 0.65), blink 0.1 s shut, 0.2 s re-open
    const o = ph < 0.1 ? 0.05 : ph < 0.3 ? 0.05 + (0.55 * (ph - 0.1)) / 0.2 : 0.6 + 0.03 * Math.sin(t * 7);
    st = d.update(t, o, 0.1, 0.5, 0.65);
  }
  assert.ok(st.perclos < 0.08, `perclos ${st.perclos}`);
  assert.equal(st.longBlinks, 0);
  assert.equal(st.warning, false);
  assert.equal(st.prolonged, false);
  assert.ok(st.blinksPerMin > 15 && st.blinksPerMin < 25, `blinks/min ${st.blinksPerMin}`);
});
test("genuinely slow blinks still raise the fatigue warning", () => {
  const d = new D2(); const fps = 20;
  let st, warned = false;
  for (let i = 0; i < 70 * fps; i++) {
    const t = i / fps, ph = t % 4;
    st = d.update(t, ph < 0.7 ? 0.05 : 0.9, 0.1, 0.5, 0.65);
    warned ||= st.warning;
  }
  assert.ok(warned);
  assert.ok(st.longBlinks >= 3);
});
test("a 2 s closure is still a prolonged closure", () => {
  const d = new D2(); let st, seen = false;
  for (let i = 0; i < 100; i++) { const t = i / 20; st = d.update(t, t > 1 && t < 3 ? 0.05 : 0.9, 0.1, 0.5, 0.65); seen ||= st.prolonged; }
  assert.ok(seen);
});

// ---- face lost: turned head vs. empty seat
import { Monitor as M2 } from "../js/engine.js";
import { CONFIG as C2 } from "../js/core.js";
function presenceRun({ person, turnFirst }) {
  const m = new M2(C2), seen = new Set(), fps = 15;
  const face = { leftEar: 0.3, rightEar: 0.3, mar: 0.05, leftEyeWidth: 40, rightEyeWidth: 40, blinkLeft: null, blinkRight: null };
  for (let i = 0; i < 25 * fps; i++) {
    const t = i / fps, f = i % 3 === 0;
    let input;
    if (t < 10) input = { face, pose: { yaw: 0, pitch: 0 } };                                   // facing the road
    else if (t < 11) input = { face, pose: { yaw: turnFirst ? 25 : 0, pitch: 0 } };             // starting to turn
    else input = { face: null, pose: null };                                                    // face gone
    input.phoneRan = f; input.phoneScore = 0;
    input.personScore = person === undefined ? undefined : t < 11 ? 0.9 : person;
    const s = m.step(t, t * 1000, input);
    for (const tr of s.transitions) if (tr.kind === "started") seen.add(tr.type);
  }
  return seen;
}
test("head turned out of tracking with the driver still in the seat -> look at the road", () => {
  const seen = presenceRun({ person: 0.85, turnFirst: true });
  assert.ok(seen.has("LOOKING_AWAY"), [...seen].join());
  assert.ok(!seen.has("FACE_NOT_VISIBLE"), [...seen].join());
});
test("empty seat -> driver not detected, not 'look at the road'", () => {
  const seen = presenceRun({ person: 0, turnFirst: false });
  assert.ok(seen.has("FACE_NOT_VISIBLE"), [...seen].join());
  assert.ok(!seen.has("LOOKING_AWAY"), [...seen].join());
});
test("without a person detector, a head turn just before the face vanished counts as looking away", () => {
  assert.ok(presenceRun({ person: undefined, turnFirst: true }).has("LOOKING_AWAY"));
  const still = presenceRun({ person: undefined, turnFirst: false });
  assert.ok(still.has("FACE_NOT_VISIBLE") && !still.has("LOOKING_AWAY"));
});

// ---- the safety score: blinks don't move it, risk shows at once, recovery is gradual and explained
import { Monitor as M3 } from "../js/engine.js";
import { CONFIG as C3 } from "../js/core.js";
function scoreRun(script, seconds = 40) {
  const m = new M3(C3), fps = 20, out = [];
  for (let i = 0; i < seconds * fps; i++) {
    const t = i / fps, sc = script(t);
    const face = { leftEar: sc.ear, rightEar: sc.ear, mar: 0.05, leftEyeWidth: 40, rightEyeWidth: 40, blinkLeft: null, blinkRight: null };
    const s = m.step(t, t * 1000, { face, pose: { yaw: sc.yaw || 0, pitch: 0 }, phoneRan: i % 3 === 0, phoneScore: 0 });
    out.push({ t, safety: s.risk.safety, level: s.risk.level, sum: s.risk.factors.reduce((a, f) => a + f.points, 0), score: s.risk.score });
  }
  return out;
}
test("ordinary blinks leave the safety score at 100", () => {
  const r = scoreRun((t) => ({ ear: t % 3 < 0.15 ? 0.05 : 0.3 }), 30).filter((x) => x.t > 12);
  assert.ok(r.every((x) => x.safety === 100), `min ${Math.min(...r.map((x) => x.safety))}`);
});
test("after a look-away the score climbs back gradually, and Why adds up to it", () => {
  const r = scoreRun((t) => ({ ear: 0.3, yaw: t > 12 && t < 18 ? 45 : 0 }), 40);
  const low = Math.min(...r.map((x) => x.safety));
  assert.ok(low <= 60, `dropped to ${low}`);
  const after = r.filter((x) => x.t > 19 && x.t < 21);
  assert.ok(after.some((x) => x.safety < 100 && x.safety > low), "recovers gradually, not instantly");
  assert.equal(r[r.length - 1].safety, 100, "back to 100 after steady driving");
  for (const x of r) assert.ok(Math.abs(x.sum - x.score) < 1.01 || x.score >= 85, `factors ${x.sum} vs score ${x.score} at ${x.t}`);
  for (const x of r) {
    const want = x.score >= 75 ? "danger" : x.score >= 50 ? "warning" : x.score >= 25 ? "caution" : "safe";
    if (x.level !== "emergency") assert.equal(x.level, want, `level ${x.level} for score ${x.score}`);
  }
});
