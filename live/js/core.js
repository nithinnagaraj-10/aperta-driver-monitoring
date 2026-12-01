// core.js - Aperta detection and alert logic, ported from the Python app
// (adaptive.py, drowsiness.py, distraction.py, alerts.py, risk.py, emergency.py).
//
// Pure logic: no DOM, no camera, no MediaPipe. Every function takes a time `t`
// in seconds, so the whole pipeline is deterministic and testable in Node.

export const CONFIG = {
  face: { lostGraceS: 1.0, notVisibleAlertS: 3.0 },
  drowsy: {
    earClosed: 0.20, earOpen: 0.23, blinkMaxS: 0.5, prolongedClosureS: 1.5,
    windowS: 60, minWindowCoverage: 0.5, perclosThreshold: 0.15, longBlinksThreshold: 3,
    marYawn: 0.6, yawnMinS: 1.5, yawnsThreshold: 3, warningRecoveryS: 10,
  },
  adaptive: {
    historyS: 90, sampleHz: 10, minSamples: 40, openPercentile: 85, closedPercentile: 3,
    closedFraction: 0.5, openFraction: 0.65, maxDrift: 0.25, blendshapeWeight: 0.35,
    pitchCompensation: 0.3, stableYawDeg: 20, stablePitchDeg: 15,
  },
  distraction: {
    yawThresholdDeg: 30, pitchThresholdDeg: 20, recoveryRatio: 0.8, lookingAwayS: 2.0,
    recoveryS: 0.7, smoothingAlpha: 0.4, autoBaselineS: 8,
  },
  phone: { scoreThreshold: 0.45, window: 8, minHits: 4, clearS: 2.0 },
  alerts: {
    cooldownS: 10, mergeGapS: 2, escalateAfterS: 5, ackSilenceS: 15,
    emergencyClosureS: 4, unresponsiveAfterS: 10, fatigueEscalateIndex: 75, rampS: 8,
    advisorySoundS: 6, advisoryRepeatS: 180,
  },
  emergency: { countdownS: 15, autoCancelRecoveryS: 5, redispatchCooldownS: 300 },
};

const MAX_SAMPLE_DT = 0.5;
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const finite = (v) => typeof v === "number" && Number.isFinite(v);

export function percentile(values, p) {
  if (!values.length) return NaN;
  const a = [...values].sort((x, y) => x - y);
  const idx = (clamp(p, 0, 100) / 100) * (a.length - 1);
  const lo = Math.floor(idx), hi = Math.ceil(idx);
  return a[lo] + (a[hi] - a[lo]) * (idx - lo);
}

// ------------------------------------------------------------ geometry
export const RIGHT_EYE = [33, 160, 158, 133, 153, 144];
export const LEFT_EYE = [362, 385, 387, 263, 373, 380];
const MOUTH_CORNERS = [61, 291];
const MOUTH_PAIRS = [[82, 87], [13, 14], [312, 317]];
const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

export function eyeAspectRatio(p) {
  const h = dist(p[0], p[3]);
  return h < 1e-6 ? 0 : (dist(p[1], p[5]) + dist(p[2], p[4])) / (2 * h);
}

/** Landmarks in pixels [[x,y],...] (>=468) -> measurement, or null if unusable. */
export function measureFace(lm) {
  if (!Array.isArray(lm) || lm.length < 468) return null;
  for (const i of [...RIGHT_EYE, ...LEFT_EYE, ...MOUTH_CORNERS, 82, 87, 13, 14, 312, 317]) {
    if (!lm[i] || !finite(lm[i][0]) || !finite(lm[i][1])) return null;
  }
  const rw = dist(lm[RIGHT_EYE[0]], lm[RIGHT_EYE[3]]), lw = dist(lm[LEFT_EYE[0]], lm[LEFT_EYE[3]]);
  if (rw < 4 || lw < 4) return null;                       // face too small to measure eyes
  const width = dist(lm[MOUTH_CORNERS[0]], lm[MOUTH_CORNERS[1]]);
  const mar = width < 1e-6 ? 0 : MOUTH_PAIRS.reduce((s, [a, b]) => s + dist(lm[a], lm[b]), 0) / MOUTH_PAIRS.length / width;
  return {
    rightEar: eyeAspectRatio(RIGHT_EYE.map((i) => lm[i])),
    leftEar: eyeAspectRatio(LEFT_EYE.map((i) => lm[i])),
    mar, leftEyeWidth: lw, rightEyeWidth: rw,
    blinkLeft: null, blinkRight: null,
  };
}

/** MediaPipe facial transformation matrix (column-major 4x4) -> {yaw, pitch, roll} in degrees. */
export function poseFromMatrix(m) {
  if (!m || m.length < 16 || !m.slice(0, 11).every(finite)) return null;
  const r = (row, col) => m[col * 4 + row];
  const deg = 180 / Math.PI;
  const pitch = Math.atan2(r(2, 1), r(2, 2)) * deg;
  const yaw = Math.atan2(-r(2, 0), Math.hypot(r(2, 1), r(2, 2))) * deg;
  const roll = Math.atan2(r(1, 0), r(0, 0)) * deg;
  return { yaw, pitch, roll };
}

// ------------------------------------------------------- adaptive eyes
class Levels {
  constructor(max) { this.max = max; this.values = []; this.cache = null; this.dirty = 0; }
  add(v) { this.values.push(v); if (this.values.length > this.max) this.values.shift(); this.dirty++; }
  levels(op, cp) {
    if (!this.cache || this.dirty >= 5) {
      this.cache = [percentile(this.values, op), percentile(this.values, cp)];
      this.dirty = 0;
    }
    return this.cache;
  }
  get length() { return this.values.length; }
}

const DEFAULT_CLOSED_EAR = 0.05, MIN_RANGE = 0.04, MIN_EYE_WIDTH_FOR_LEARNING = 10;
const PROVISIONAL_SAMPLES = 5, PLAUSIBLE_OPEN = [0.12, 0.45];

export class AdaptiveEyes {
  constructor(cfg = CONFIG) { this.c = cfg.adaptive; this.d = cfg.drowsy; this.calibrated = null; this.reset(); }
  reset() {
    const n = Math.max(10, Math.round(this.c.historyS * this.c.sampleHz));
    this.ear = { left: new Levels(n), right: new Levels(n) };
    this.bs = { left: new Levels(n), right: new Levels(n) };
    this.lastSampleT = null;
  }
  seed(openLeft, openRight) { this.calibrated = { left: openLeft, right: openRight }; }
  fallbackOpen() {
    const cf = Math.max(0.05, this.c.closedFraction);
    return DEFAULT_CLOSED_EAR + (this.d.earClosed - DEFAULT_CLOSED_EAR) / cf;
  }
  earLevels(eye) {
    const c = this.c, h = this.ear[eye], seed = this.calibrated ? this.calibrated[eye] : null;
    let open, closed, mode;
    if (h.length >= c.minSamples) {
      [open, closed] = h.levels(c.openPercentile, c.closedPercentile);
      mode = "adaptive";
      if (seed) { open = clamp(open, seed * (1 - c.maxDrift), seed * (1 + c.maxDrift)); mode = "calibrated"; }
    } else if (seed) {
      [open, closed, mode] = [seed, DEFAULT_CLOSED_EAR, "calibrated"];
    } else if (h.length >= PROVISIONAL_SAMPLES) {
      open = clamp(percentile(h.values, 90), ...PLAUSIBLE_OPEN);
      [closed, mode] = [DEFAULT_CLOSED_EAR, "learning"];
    } else {
      [open, closed, mode] = [this.fallbackOpen(), DEFAULT_CLOSED_EAR, h.length ? "learning" : "default"];
    }
    closed = Math.min(closed, open * 0.4);
    if (open - closed < MIN_RANGE) closed = Math.max(0, open - MIN_RANGE);
    return [open, closed, mode];
  }
  bsLevels(eye) {
    const h = this.bs[eye];
    let open, closed;
    if (h.length >= this.c.minSamples) [open, closed] = h.levels(this.c.openPercentile, this.c.closedPercentile);
    else [open, closed] = [0.95, 0.15];
    closed = Math.min(closed, 0.15);
    return open - closed < 0.2 ? [open, -1] : [open, closed];
  }
  update(t, m, relYaw = 0, relPitch = 0) {
    const c = this.c, yaw = Math.abs(relYaw || 0), pitch = relPitch || 0;
    const widths = { left: m.leftEyeWidth, right: m.rightEyeWidth };
    const ears = { left: m.leftEar, right: m.rightEar };
    const blinks = { left: m.blinkLeft, right: m.blinkRight };
    const stable = yaw <= c.stableYawDeg && Math.abs(pitch) <= c.stablePitchDeg;
    if (stable && (this.lastSampleT === null || t - this.lastSampleT >= 1 / Math.max(1, c.sampleHz))) {
      this.lastSampleT = t;
      for (const eye of ["left", "right"]) {
        if (widths[eye] >= MIN_EYE_WIDTH_FOR_LEARNING && finite(ears[eye])) {
          this.ear[eye].add(ears[eye]);
          if (finite(blinks[eye])) this.bs[eye].add(1 - blinks[eye]);
        }
      }
    }
    const down = Math.max(0, pitch);
    const pitchFactor = 1 - Math.min(c.pitchCompensation, (c.pitchCompensation * down) / 30);
    const open = {}, levels = {}, modes = [];
    for (const eye of ["left", "right"]) {
      const [ol, cl, mode] = this.earLevels(eye);
      modes.push(mode); levels[eye] = [ol, cl];
      let val = (ears[eye] - cl) / Math.max(MIN_RANGE, (ol - cl) * pitchFactor);
      if (finite(blinks[eye]) && c.blendshapeWeight > 0) {
        const [bo, bc] = this.bsLevels(eye);
        if (bc >= 0) {
          const bsv = ((1 - blinks[eye]) - bc) / Math.max(0.2, bo - bc);
          const w = Math.min(1, c.blendshapeWeight);
          val = (1 - w) * val + w * bsv;
        }
      }
      open[eye] = clamp(finite(val) ? val : 0, 0, 1.5);
    }
    const wl = Math.max(widths.left, 1) ** 2, wr = Math.max(widths.right, 1) ** 2;
    const openness = (open.left * wl + open.right * wr) / (wl + wr);
    let confidence = 1;
    const minW = Math.min(widths.left, widths.right);
    if (minW < 15) confidence *= Math.max(0.2, minW / 15);
    if (yaw > 35) confidence *= 0.6;
    const mode = ["calibrated", "adaptive"].find((x) => modes.includes(x)) || modes[0];
    return {
      openness, left: open.left, right: open.right, mode, confidence,
      closedThreshold: c.closedFraction, openThreshold: Math.max(c.openFraction, c.closedFraction),
      openEar: (levels.left[0] + levels.right[0]) / 2,
      samples: Math.min(this.ear.left.length, this.ear.right.length),
    };
  }
  learnedOpen() {
    if (Math.min(this.ear.left.length, this.ear.right.length) < this.c.minSamples) return null;
    return { left: this.earLevels("left")[0], right: this.earLevels("right")[0] };
  }
}

export class MouthBaseline {
  constructor(margin = 0.35) { this.margin = margin; this.v = []; this.lastT = null; }
  add(t, mar, yawning) {
    if (yawning || !finite(mar) || (this.lastT !== null && t - this.lastT < 0.5)) return;
    this.lastT = t; this.v.push(mar); if (this.v.length > 600) this.v.shift();
  }
  threshold(base) { return this.v.length >= 40 ? Math.max(base, percentile(this.v, 90) + this.margin) : base; }
}

// ------------------------------------------------------------ drowsiness
const PERCLOS_DEPTH = 0.6;   // PERCLOS: openness below 60% of the blink threshold (~70%+ closed)
const REOPEN_S = 0.25;       // half-open this long ends a closure even if not fully re-opened
export class Drowsiness {
  constructor(cfg = CONFIG) { this.c = cfg.drowsy; this.grace = cfg.face.lostGraceS; this.reset(); }
  reset() {
    Object.assign(this, {
      lastT: null, closed: false, closureStart: null, prolonged: false, samples: [], blinks: [], yawns: [],
      yawnStart: null, yawning: false, missingSince: null, warning: false, clearSince: null, firstT: null,
      blinkCount: 0, longBlinkCount: 0, yawnCount: 0, marThreshold: null,
      deep: false, lastBelowT: null, aboveSince: null, frameDt: 0,
    });
    this.state = this.build(0, false);
  }
  // `ear` here is any openness signal with matching thresholds (closedThr, openThr).
  update(t, ear, mar, closedThr = this.c.earClosed, openThr = this.c.earOpen) {
    if (this.firstT === null) this.firstT = t;
    openThr = Math.max(openThr, closedThr);
    if (ear === null || !finite(ear)) {
      if (this.missingSince === null) this.missingSince = t;
      if (t - this.missingSince >= this.grace) {
        this.closed = false; this.closureStart = null; this.prolonged = false;
        this.yawnStart = null; this.yawning = false;
      }
      this.lastT = t;
      return (this.state = this.build(t, false, closedThr, openThr));
    }
    this.missingSince = null;
    // PERCLOS counts only time the eyes are mostly shut (well below the blink
    // threshold), measured per frame - not the hysteresis "closed" state, which
    // also covers the half-open moments while the lids come back up.
    const deep = ear < closedThr * PERCLOS_DEPTH;
    if (this.lastT !== null) {
      const dt = t - this.lastT;
      if (dt > 0 && dt <= MAX_SAMPLE_DT) { this.samples.push([t, dt, this.deep]); this.frameDt = Math.min(0.1, dt); }
    }
    this.lastT = t; this.deep = deep;
    const below = ear < closedThr;
    if (!this.closed && below) { this.closed = true; this.closureStart = t; this.lastBelowT = t; this.aboveSince = null; }
    else if (this.closed) {
      if (below) { this.lastBelowT = t; this.aboveSince = null; }
      else if (ear > openThr) this.finishClosure(t);
      else {                                         // half open: eyes that rest a little narrow
        if (this.aboveSince === null) this.aboveSince = t;
        if (t - this.aboveSince >= REOPEN_S) this.finishClosure(t);
      }
    }
    if (this.closed && this.closureStart !== null && this.lastBelowT - this.closureStart >= this.c.prolongedClosureS) this.prolonged = true;
    if (finite(mar)) {
      const thr = this.marThreshold || this.c.marYawn;
      if (mar >= thr) {
        if (this.yawnStart === null) this.yawnStart = t;
        if (!this.yawning && t - this.yawnStart >= this.c.yawnMinS) {
          this.yawning = true; this.yawns.push(this.yawnStart); this.yawnCount++;
        }
      } else if (mar < thr * 0.8) { this.yawnStart = null; this.yawning = false; }
    }
    return (this.state = this.build(t, true, closedThr, openThr));
  }
  finishClosure(t) {
    // how long the lids were actually below the threshold, not until fully re-opened
    const d = this.closureStart === null ? 0 : (this.lastBelowT ?? this.closureStart) - this.closureStart + (this.frameDt || 0);
    this.closed = false; this.closureStart = null; this.prolonged = false; this.aboveSince = null;
    if (d < this.c.prolongedClosureS) {
      this.blinkCount++;
      if (d >= this.c.blinkMaxS) this.longBlinkCount++;
      this.blinks.push([t, d]);
    }
  }
  build(t, facePresent, closedThr = this.c.earClosed, openThr = this.c.earOpen) {
    const c = this.c, horizon = t - c.windowS;
    while (this.samples.length && this.samples[0][0] < horizon) this.samples.shift();
    while (this.blinks.length && this.blinks[0][0] < horizon) this.blinks.shift();
    while (this.yawns.length && this.yawns[0] < horizon) this.yawns.shift();
    let observed = 0, closedT = 0;
    for (const [, dt, cl] of this.samples) { observed += dt; if (cl) closedT += dt; }
    const coverage = Math.min(1, observed / c.windowS);
    const perclos = observed > 0 ? closedT / observed : 0;
    const span = Math.min(c.windowS, Math.max(t - (this.firstT ?? t), 1e-6));
    const blinksPerMin = span >= 5 ? (this.blinks.length * 60) / span : 0;
    const longBlinks = this.blinks.filter(([, d]) => d >= c.blinkMaxS).length;
    const yawns = this.yawns.length;
    const reasons = [];
    const enough = coverage >= c.minWindowCoverage;
    if (enough && perclos >= c.perclosThreshold) reasons.push("high_perclos");
    if (longBlinks >= c.longBlinksThreshold) reasons.push("frequent_long_blinks");
    if (yawns >= c.yawnsThreshold) reasons.push("frequent_yawning");
    if (reasons.length) { this.warning = true; this.clearSince = null; }
    else if (this.warning) {
      if (this.clearSince === null) this.clearSince = t;
      if (t - this.clearSince >= c.warningRecoveryS) { this.warning = false; this.clearSince = null; }
    }
    const ratio = (v, thr) => (thr > 0 ? Math.min(1, v / thr) : 0);
    const fatigue = 100 * (0.5 * (enough ? ratio(perclos, c.perclosThreshold) : 0)
      + 0.25 * ratio(longBlinks, c.longBlinksThreshold) + 0.25 * ratio(yawns, c.yawnsThreshold));
    return {
      facePresent, eyesClosed: this.closed,
      closureS: this.closed && this.closureStart !== null ? (this.aboveSince === null ? t : this.lastBelowT) - this.closureStart : 0,
      prolonged: this.prolonged, blinkCount: this.blinkCount, longBlinkCount: this.longBlinkCount,
      yawnCount: this.yawnCount, blinksPerMin, longBlinks, yawns, perclos, coverage,
      yawning: this.yawning, warning: this.warning, reasons, fatigue,
    };
  }
}

// ---------------------------------------------------------- looking away
export class LookingAway {
  constructor(cfg = CONFIG) { this.c = cfg.distraction; this.baseline = null; this.reset(); }
  reset() {
    Object.assign(this, { yaw: null, pitch: null, devStart: null, recStart: null, active: false, learn: [], learnStart: null });
    this.state = { reliable: false, yaw: 0, pitch: 0, deviating: false, lookingAway: false, deviationS: 0, direction: "forward" };
  }
  setBaseline(yaw, pitch) { this.baseline = { yaw, pitch }; }
  update(t, pose) {
    const c = this.c;
    if (!pose || !finite(pose.yaw) || !finite(pose.pitch)) {
      this.state = { ...this.state, reliable: false, lookingAway: this.active };
      return this.state;
    }
    const a = clamp(c.smoothingAlpha, 0.01, 1);
    this.yaw = this.yaw === null ? pose.yaw : (1 - a) * this.yaw + a * pose.yaw;
    this.pitch = this.pitch === null ? pose.pitch : (1 - a) * this.pitch + a * pose.pitch;
    if (!this.baseline) {                         // learn "forward" from the first seconds
      if (this.learnStart === null) this.learnStart = t;
      this.learn.push([this.yaw, this.pitch]);
      if (t - this.learnStart >= c.autoBaselineS && this.learn.length >= 10) {
        this.baseline = { yaw: percentile(this.learn.map((p) => p[0]), 50), pitch: percentile(this.learn.map((p) => p[1]), 50) };
        this.learn = [];
      }
    }
    const base = this.baseline || { yaw: 0, pitch: 0 };
    const dy = this.yaw - base.yaw, dp = this.pitch - base.pitch;
    const outside = Math.abs(dy) > c.yawThresholdDeg || Math.abs(dp) > c.pitchThresholdDeg;
    const inside = Math.abs(dy) < c.yawThresholdDeg * c.recoveryRatio && Math.abs(dp) < c.pitchThresholdDeg * c.recoveryRatio;
    if (outside) {
      this.recStart = null;
      if (this.devStart === null) this.devStart = t;
      if (t - this.devStart >= c.lookingAwayS) this.active = true;
    } else if (inside) {
      if (this.active) {
        if (this.recStart === null) this.recStart = t;
        if (t - this.recStart >= c.recoveryS) { this.active = false; this.devStart = null; this.recStart = null; }
      } else this.devStart = null;
    }
    let direction = "forward";
    if (outside) {
      direction = Math.abs(dy) / c.yawThresholdDeg >= Math.abs(dp) / c.pitchThresholdDeg
        ? (dy > 0 ? "left" : "right") : (dp > 0 ? "down" : "up");
    }
    this.state = {
      reliable: true, yaw: dy, pitch: dp, deviating: outside, lookingAway: this.active,
      deviationS: this.devStart !== null ? t - this.devStart : 0, direction, calibrated: !!this.baseline,
    };
    return this.state;
  }
}

export class PhoneConfirm {
  constructor(cfg = CONFIG) { this.c = cfg.phone; this.reset(); }
  reset() { this.hits = []; this.active = false; this.lastHitT = null; this.score = 0; this.peak = 0; }
  update(t, ran, score) {
    if (ran) {
      const hit = finite(score) && score >= this.c.scoreThreshold;
      this.hits.push(hit); if (this.hits.length > this.c.window) this.hits.shift();
      this.score = hit ? score : 0;
      if (hit) this.lastHitT = t;
    }
    const n = this.hits.filter(Boolean).length;
    if (!this.active && n >= this.c.minHits) { this.active = true; this.peak = 0; }
    if (this.active) {
      this.peak = Math.max(this.peak, this.score);
      if (this.lastHitT === null || t - this.lastHitT >= this.c.clearS) { this.active = false; this.hits = []; }
    }
    return { active: this.active, hits: n, score: this.score };
  }
}

// ------------------------------------------------------------------ alerts
export const PRIORITY = ["PROLONGED_EYE_CLOSURE", "LOOKING_AWAY", "PHONE_DETECTED", "DROWSINESS_WARNING", "FACE_NOT_VISIBLE", "FATIGUE_PREDICTED"];
const BASE_SEVERITY = { PROLONGED_EYE_CLOSURE: "critical", LOOKING_AWAY: "warning", PHONE_DETECTED: "warning", DROWSINESS_WARNING: "warning", FACE_NOT_VISIBLE: "warning", FATIGUE_PREDICTED: "warning" };
export const MESSAGES = {
  PROLONGED_EYE_CLOSURE: "Eyes closed too long — wake up!",
  DROWSINESS_WARNING: "Signs of fatigue — consider taking a break",
  LOOKING_AWAY: "Look at the road — concentrate on driving",
  PHONE_DETECTED: "Phone detected in view",
  FACE_NOT_VISIBLE: "Driver not detected",
  FATIGUE_PREDICTED: "Fatigue is building up — plan a break soon",
};
export const LABELS = {
  PROLONGED_EYE_CLOSURE: "Prolonged eye closure", DROWSINESS_WARNING: "Fatigue signs",
  LOOKING_AWAY: "Looking away", PHONE_DETECTED: "Phone in view", FACE_NOT_VISIBLE: "Driver not detected",
  FATIGUE_PREDICTED: "Rising fatigue trend",
};
export const LEVELS = ["advisory", "system", "warning", "critical", "emergency"];
const RANK = Object.fromEntries(LEVELS.map((l, i) => [l, i]));

export class Alerts {
  constructor(cfg = CONFIG) { this.c = cfg.alerts; this.reset(); }
  reset() {
    this.open = {}; this.lastAlarm = {}; this.mutedUntil = -Infinity; this.lastAck = -Infinity;
    this.ackLevel = null; this.topLevel = null; this.topSince = 0; this.nextId = 1;
  }
  update(now, wall, conditions) {
    const out = [];
    for (const type of PRIORITY) {
      const active = type in conditions;
      let ev = this.open[type];
      if (active) {
        const evidence = { ...conditions[type] };
        if (!ev) {
          ev = this.open[type] = { id: this.nextId++, type, start: now, startWall: wall, last: now, severity: BASE_SEVERITY[type],
            evidence, active: true, inactiveSince: null, sounding: false, level: "", peak: "", soundT: 0, nextSoundT: null };
          out.push({ kind: "started", ev });
          this.maybeSound(ev, now);
        } else {
          for (const [k, v] of Object.entries(evidence)) {
            ev.evidence[k] = finite(v) && finite(ev.evidence[k]) ? Math.max(ev.evidence[k], v) : v;
          }
          ev.last = now;
          if (!ev.active) { ev.active = true; ev.inactiveSince = null; this.maybeSound(ev, now); }
          if (ev.severity === "warning" && now - ev.start >= this.c.escalateAfterS && type !== "DROWSINESS_WARNING" && type !== "FATIGUE_PREDICTED") {
            ev.severity = "critical";
            out.push({ kind: "escalated", ev });
            this.maybeSound(ev, now, true);
          }
        }
        this.updateLevel(ev, now, out);
        this.advisoryRhythm(ev, now);
      } else if (ev) {
        if (ev.active) { ev.active = false; ev.inactiveSince = now; ev.sounding = false; }
        if (now - (ev.inactiveSince ?? now) >= this.c.mergeGapS) {
          delete this.open[type];
          out.push({ kind: "ended", ev, endWall: ev.startWall + (ev.last - ev.start) });
        }
      }
    }
    return out;
  }
  eventLevel(ev, now) {
    if (ev.type === "FATIGUE_PREDICTED") return "advisory";
    if (ev.type === "DROWSINESS_WARNING") return (ev.evidence.fatigue ?? 0) >= this.c.fatigueEscalateIndex ? "warning" : "advisory";
    if (ev.severity !== "critical") return "warning";
    if (ev.type === "PROLONGED_EYE_CLOSURE" && (ev.evidence.closureS ?? 0) >= this.c.emergencyClosureS) return "emergency";
    if (now - Math.max(ev.start, this.lastAck) >= this.c.unresponsiveAfterS) return "emergency";
    return "critical";
  }
  updateLevel(ev, now, out) {
    const lvl = this.eventLevel(ev, now);
    if (lvl !== ev.level) {
      const rose = ev.level !== "" && RANK[lvl] > (RANK[ev.level] ?? -1);
      ev.level = lvl;
      if (rose && ev.active) { ev.sounding = true; ev.soundT = now; }
      if (RANK[lvl] > (RANK[ev.peak] ?? -1)) {
        ev.peak = lvl;
        if (lvl === "emergency") { out.push({ kind: "emergency", ev }); ev.sounding = true; }
      }
    }
  }
  advisoryRhythm(ev, now) {
    if (ev.level !== "advisory") { ev.nextSoundT = null; return; }
    if (ev.sounding && now - ev.soundT >= this.c.advisorySoundS) { ev.sounding = false; ev.nextSoundT = now + this.c.advisoryRepeatS; }
    else if (!ev.sounding && ev.nextSoundT !== null && now >= ev.nextSoundT) { ev.sounding = true; ev.soundT = now; ev.nextSoundT = null; }
  }
  maybeSound(ev, now, force = false) {
    const last = this.lastAlarm[ev.type];
    if (ev.severity === "critical") force = true;      // cooldowns never silence eyes-closed alarms
    if (force || last === undefined || now - last >= this.c.cooldownS) { ev.sounding = true; ev.soundT = now; this.lastAlarm[ev.type] = now; }
  }
  acknowledge(now) { this.mutedUntil = now + this.c.ackSilenceS; this.lastAck = now; this.ackLevel = this.level(now) || "critical"; }
  muted(now) { return now < this.mutedUntil; }
  current() { for (const t of PRIORITY) { const ev = this.open[t]; if (ev && ev.active) return ev; } return null; }
  level() {
    const lv = Object.values(this.open).filter((e) => e.active).map((e) => e.level);
    return lv.length ? lv.reduce((a, b) => (RANK[b] > RANK[a] ? b : a)) : null;
  }
  alarmLevel(now) {
    const lv = Object.values(this.open).filter((e) => e.active && e.sounding).map((e) => e.level);
    if (!lv.length) return null;
    const top = lv.reduce((a, b) => (RANK[b] > RANK[a] ? b : a));
    if (this.muted(now) && RANK[top] <= (RANK[this.ackLevel] ?? RANK.critical)) return null;
    return top;
  }
  intensity(now) {
    const lvl = this.alarmLevel(now);
    if (lvl !== this.topLevel) { this.topLevel = lvl; this.topSince = now; }
    if (!lvl) return 0;
    if (lvl === "emergency") return 1;
    return Math.min(1, 0.35 + (0.65 * (now - this.topSince)) / Math.max(0.1, this.c.rampS));
  }
  closeAll(now) {
    return Object.keys(this.open).map((type) => {
      const ev = this.open[type]; delete this.open[type];
      if (ev.active) ev.last = now;
      return { kind: "ended", ev, endWall: ev.startWall + (ev.last - ev.start) };
    });
  }
}

// -------------------------------------------------------------------- risk
const ALERT_FLOOR = { advisory: 30, system: 30, warning: 55, critical: 80, emergency: 100 };
const BLINK_S = 0.4;          // closures shorter than this are ordinary blinks and add no risk
export const RISK_RECOVERY_PER_S = 5;   // how fast the score climbs back after a risk ends (points per second)
const levelFor = (score, alertLevel) => (alertLevel === "emergency" ? "emergency" : score >= 75 ? "danger" : score >= 50 ? "warning" : score >= 25 ? "caution" : "safe");

export function riskFactors({ facePresent, missingS, drowsy, dist, phone, trend = null, presence = null }) {
  const out = [];
  const add = (key, label, points, detail) => { if (points >= 0.5) out.push({ key, label, points: Math.round(Math.min(points, 100) * 10) / 10, detail }); };
  if (!facePresent) {
    if (presence === "turned_away") add("head_turned", "Looking away from the road", Math.min(50, 15 * missingS), `Head turned away from the camera for ${missingS.toFixed(1)} s`);
    else add("face_missing", "Driver not detected", Math.min(50, 15 * missingS), `No driver in view for ${missingS.toFixed(1)} s`);
    return out;
  }
  if (drowsy) {
    if (drowsy.eyesClosed && drowsy.closureS > BLINK_S) add("eyes_closed", "Eyes closed", Math.min(70, 40 * (drowsy.closureS - BLINK_S) + 8), `Eyes closed for ${drowsy.closureS.toFixed(1)} s`);
    if (drowsy.coverage >= 0.5) add("perclos", "Eye closure over the last minute", 30 * clamp((drowsy.perclos - 0.08) / 0.12, 0, 1),
      `Eyes closed ${(100 * drowsy.perclos).toFixed(0)}% of the last minute (normal < 8%)`);
    add("long_blinks", "Long blinks", 5 * Math.min(3, drowsy.longBlinks), `${drowsy.longBlinks} slow blink(s) in the last minute`);
    add("yawning", "Yawning", 4 * Math.min(3, drowsy.yawns) + (drowsy.yawning ? 6 : 0), `${drowsy.yawns} yawn(s) in the last minute`);
  }
  if (trend && trend.ready) add("fatigue_trend", "Fatigue trend", 0.25 * trend.score, `Fatigue ${trend.score.toFixed(0)}/100 vs. your normal${trend.state === "rising" ? " and rising" : ""}`);
  if (dist && dist.reliable) {
    if (dist.lookingAway) add("head_turned", "Looking away from the road", 40, `Head turned ${Math.abs(dist.yaw).toFixed(0)}° / tilted ${Math.abs(dist.pitch).toFixed(0)}°`);
    else if (dist.deviating) add("head_turned", "Head turning away", Math.min(20, 10 * dist.deviationS), `Turned away for ${dist.deviationS.toFixed(1)} s`);
  }
  if (phone) add("phone", "Phone in view", 25, "A phone is visible in the driver area");
  return out.sort((a, b) => b.points - a.points);
}

export function liveRisk(factors, alertLevel, running, recovering = false) {
  if (!running) return { score: 0, level: "idle", safety: null, factors: [] };
  let f = [...factors];
  if (f.length > 5) {
    const rest = f.slice(4);
    f = [...f.slice(0, 4), { key: "other", label: "Other indicators", detail: rest.map((x) => x.label).join(", "), points: rest.reduce((s, x) => s + x.points, 0) }];
  }
  const total = f.reduce((s, x) => s + x.points, 0);
  let score = Math.min(85, total);
  if (total > score) f.push({ key: "cap", label: "Capped (emergency needs an alarm)", detail: "", points: score - total });
  const floor = ALERT_FLOOR[alertLevel] || 0;
  if (floor > score) { f.push({ key: "alarm", label: "Active alarm", detail: `A ${alertLevel} alert is in progress`, points: floor - score }); score = floor; }
  // The colour always matches the number: the level comes from the score alone
  // (recovery has its own indicator and does not tint the gauge).
  return { score, level: levelFor(score, alertLevel), safety: Math.round(100 - score), factors: f };
}

/**
 * Steady display score. Risk shows up immediately, but once it ends the score
 * climbs back at RISK_RECOVERY_PER_S instead of snapping to 100, so it reflects
 * what just happened rather than the current frame. The fading part is listed
 * as its own factor, so the points in "Why" always add up to the score shown.
 */
export class SteadyRisk {
  constructor() { this.shown = null; this.lastT = null; }
  reset() { this.shown = null; this.lastT = null; }
  update(t, risk, alertLevel) {
    if (risk.level === "idle") { this.reset(); return risk; }
    const dt = this.lastT === null ? 0 : clamp(t - this.lastT, 0, 1);
    this.lastT = t;
    const shown = this.shown === null || risk.score >= this.shown ? risk.score : Math.max(risk.score, this.shown - RISK_RECOVERY_PER_S * dt);
    this.shown = shown;
    const fading = shown - risk.score;
    const factors = fading >= 0.5
      ? [...risk.factors, { key: "fading", label: "Recent risk, fading", detail: "Returns to normal after a few seconds of steady driving", points: Math.round(fading * 10) / 10 }]
      : risk.factors;
    return { score: shown, level: levelFor(shown, alertLevel), safety: Math.round(100 - shown), factors };
  }
}

const INCIDENT_BASE = { FATIGUE_PREDICTED: [28, 0.05], PROLONGED_EYE_CLOSURE: [65, 8], PHONE_DETECTED: [45, 3], LOOKING_AWAY: [38, 4], DROWSINESS_WARNING: [40, 0.3], FACE_NOT_VISIBLE: [25, 2] };
export function incidentRisk(type, durationS, evidence = {}, peak = "") {
  const [base, perS] = INCIDENT_BASE[type] || [30, 1];
  let s = base + perS * (durationS || 0);
  if (type === "PROLONGED_EYE_CLOSURE") s = Math.max(s, 50 + 10 * (evidence.closureS || 0));
  if (type === "DROWSINESS_WARNING") s = Math.max(s, 0.6 * (evidence.fatigue || 0) + 20);
  if (peak === "critical") s += 10;
  if (peak === "emergency") s = Math.max(s, 95);
  s = clamp(s, 0, 100);
  return { score: Math.round(s), level: s >= 80 ? "critical" : s >= 60 ? "high" : s >= 35 ? "moderate" : "low" };
}

// --------------------------------------------------------------- emergency
// IDLE -> COUNTDOWN ("Are you OK?") -> NOTIFY (contacts alerted) ; cancel / auto-cancel / all-clear
export class Emergency {
  constructor(cfg = CONFIG) { this.c = cfg.emergency; this.reset(); }
  reset() { this.state = "idle"; this.countdownStart = null; this.attentiveSince = null; this.cancelledAt = -Infinity; this.lastNotify = -Infinity; this.reason = ""; }
  /** Returns "notify" exactly once when the countdown runs out. */
  update(t, alertLevel, reason, attentive) {
    if (this.state === "idle") {
      if (alertLevel === "emergency" && t - this.cancelledAt >= 60) {
        this.state = "countdown"; this.countdownStart = t; this.reason = reason; this.attentiveSince = null;
      }
      return null;
    }
    if (this.state === "countdown") {
      if (attentive) {
        if (this.attentiveSince === null) this.attentiveSince = t;
        if (t - this.attentiveSince >= this.c.autoCancelRecoveryS) { this.cancel(t, "auto"); return "auto-cancel"; }
      } else this.attentiveSince = null;
      if (t - this.countdownStart >= this.c.countdownS) {
        if (t - this.lastNotify < this.c.redispatchCooldownS) { this.state = "notified"; return "cooldown"; }
        this.state = "notified"; this.lastNotify = t; return "notify";
      }
    }
    return null;
  }
  remaining(t) { return this.state === "countdown" ? Math.max(0, this.c.countdownS - (t - this.countdownStart)) : 0; }
  cancel(t) { this.state = "idle"; this.countdownStart = null; this.cancelledAt = t; }
  sos(t) { this.state = "notified"; this.lastNotify = t; this.reason = "the driver pressed SOS"; }
  allClear() { this.state = "idle"; }
}
