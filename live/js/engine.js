// engine.js - one frame in, one status out. Mirrors engine.py's decision step.
// Input per frame: { face: measurement|null, pose: {yaw,pitch}|null, phoneRan, phoneScore }.
import {
  AdaptiveEyes, Alerts, CONFIG, Drowsiness, Emergency, LookingAway, MouthBaseline, PhoneConfirm,
  incidentRisk, liveRisk, riskFactors, SteadyRisk,
} from "./core.js";

const PERSON_MIN = 0.4;   // object-detector score that counts as someone in the seat

export class Monitor {
  constructor(cfg = CONFIG) {
    this.cfg = cfg;
    this.eyes = new AdaptiveEyes(cfg);
    this.mouth = new MouthBaseline();
    this.drowsy = new Drowsiness(cfg);
    this.looking = new LookingAway(cfg);
    this.phone = new PhoneConfirm(cfg);
    this.alerts = new Alerts(cfg);
    this.emergency = new Emergency(cfg);
    this.steady = new SteadyRisk();
    this.reset();
  }

  reset() {
    this.eyes.reset(); this.drowsy.reset(); this.looking.reset(); this.phone.reset();
    this.alerts.reset(); this.emergency.reset(); if (this.steady) this.steady.reset();
    this.mouth = new MouthBaseline();
    this.missingSince = null;
    this.lastTurn = { t: -Infinity, turned: false };   // head pose just before the face was lost
    this.personSeenT = -Infinity; this.personCheckedT = -Infinity;
    this.incidents = [];          // finished + open incidents for this session
    this.timeline = [];           // 1 Hz samples for charts / export
    this.lastSampleT = -Infinity;
    this.calib = null;            // { until, ears:[], poses:[] } while calibrating
    this.status = null;
  }

  startCalibration(t, seconds = 4) { this.calib = { until: t + seconds, left: [], right: [], yaw: [], pitch: [] }; }

  step(t, wall, input) {
    const { face, pose } = input;
    // ---- calibration: look at the road, eyes open, for a few seconds
    let calibration = null;
    if (this.calib) {
      if (face && pose) {
        this.calib.left.push(face.leftEar); this.calib.right.push(face.rightEar);
        this.calib.yaw.push(pose.yaw); this.calib.pitch.push(pose.pitch);
      }
      calibration = { remaining: Math.max(0, this.calib.until - t), samples: this.calib.left.length };
      if (t >= this.calib.until) {
        const med = (a) => [...a].sort((x, y) => x - y)[Math.floor(a.length / 2)];
        const ok = this.calib.left.length >= 10;
        if (ok) {
          this.eyes.seed(med(this.calib.left), med(this.calib.right));
          this.looking.setBaseline(med(this.calib.yaw), med(this.calib.pitch));
        }
        calibration = { done: true, ok };
        this.calib = null;
      }
    }

    // ---- measurements -> detector states
    let eye = null;
    const relYaw = pose && this.looking.baseline ? pose.yaw - this.looking.baseline.yaw : 0;
    const relPitch = pose && this.looking.baseline ? pose.pitch - this.looking.baseline.pitch : 0;
    if (face) eye = this.eyes.update(t, face, relYaw, relPitch);
    if (face) this.mouth.add(t, face.mar, this.drowsy.yawning);
    this.drowsy.marThreshold = this.mouth.threshold(this.cfg.drowsy.marYawn);
    const drowsy = this.drowsy.update(t, eye ? eye.openness : null, face ? face.mar : null,
      eye ? eye.closedThreshold : undefined, eye ? eye.openThreshold : undefined);
    const dist = this.looking.update(t, face ? pose : null);
    const ph = this.phone.update(t, !!input.phoneRan, input.phoneScore);

    if (face) this.missingSince = null;
    else if (this.missingSince === null) this.missingSince = t;
    const missingS = this.missingSince === null ? 0 : t - this.missingSince;

    // ---- face lost: head turned away, or nobody in the seat?
    // A face turned far to the side (or down) is no longer tracked, so "no face"
    // alone does not mean the driver left. The object detector also reports a
    // person; without it, the head pose just before the face vanished decides.
    const dc = this.cfg.distraction;
    if (face && pose && this.looking.baseline) {
      const ry = Math.abs(pose.yaw - this.looking.baseline.yaw), rp = Math.abs(pose.pitch - this.looking.baseline.pitch);
      this.lastTurn = { t, turned: ry >= 0.5 * dc.yawThresholdDeg || rp >= 0.5 * dc.pitchThresholdDeg, yaw: ry, pitch: rp };
    }
    if (input.phoneRan && Number.isFinite(input.personScore)) {
      this.personCheckedT = t;
      if (input.personScore >= PERSON_MIN) this.personSeenT = t;
    }
    let presence = "present";
    if (!face) {
      const checked = t - this.personCheckedT <= 1.5;            // detector ran recently
      const person = checked ? t - this.personSeenT <= 1.5 : null;
      const turnedBefore = this.lastTurn.turned && this.missingSince - this.lastTurn.t <= 1.5;
      presence = person === true || (person === null && turnedBefore) ? "turned_away" : "not_detected";
    }
    const awayNoFace = presence === "turned_away" && missingS >= dc.lookingAwayS;

    // ---- conditions -> alerts
    const cond = {};
    if (drowsy.prolonged) cond.PROLONGED_EYE_CLOSURE = { closureS: drowsy.closureS, openness: eye ? eye.openness : 0 };
    if (drowsy.warning) cond.DROWSINESS_WARNING = { perclos: drowsy.perclos, longBlinks: drowsy.longBlinks, yawns: drowsy.yawns, fatigue: drowsy.fatigue };
    if (dist.lookingAway || awayNoFace) cond.LOOKING_AWAY = awayNoFace && !dist.lookingAway
      ? { absYaw: this.lastTurn.yaw || 0, absPitch: this.lastTurn.pitch || 0, faceTurned: 1 }
      : { absYaw: Math.abs(dist.yaw), absPitch: Math.abs(dist.pitch) };
    if (ph.active) cond.PHONE_DETECTED = { confidence: this.phone.peak };
    if (presence === "not_detected" && missingS >= this.cfg.face.notVisibleAlertS) cond.FACE_NOT_VISIBLE = { missingS };
    if (input.fatigueWarning && !drowsy.warning) cond.FATIGUE_PREDICTED = input.fatigueWarning;

    const transitions = this.alerts.update(t, wall, cond);
    for (const tr of transitions) this.record(tr, wall);
    const level = this.alerts.level();
    const alarm = this.alerts.alarmLevel(t);
    const current = this.alerts.current();

    // ---- emergency workflow
    const attentive = !!face && !drowsy.eyesClosed && !dist.lookingAway && !awayNoFace;
    const emergencyEvent = this.emergency.update(t, level, current ? current.type : "", attentive);

    const factors = riskFactors({ facePresent: !!face, missingS, drowsy, dist, phone: ph.active, trend: input.trend, presence });
    const risk = this.steady.update(t, liveRisk(factors, level, true, !!input.recovering), level);

    if (t - this.lastSampleT >= 1) {
      this.lastSampleT = t;
      this.timeline.push({ t: wall, risk: risk.score, openness: eye ? +eye.openness.toFixed(3) : null,
        perclos: +drowsy.perclos.toFixed(3), yaw: dist.reliable ? +dist.yaw.toFixed(1) : null,
        fatigue: +drowsy.fatigue.toFixed(1), face: !!face, level: level || "" });
      if (this.timeline.length > 4 * 3600) this.timeline.shift();      // cap at 4 h
    }

    this.status = {
      t, face: !!face, missingS, presence, eye, drowsy, dist, phone: ph, risk, level, alarm,
      intensity: this.alerts.intensity(t), muted: this.alerts.muted(t),
      current: current ? { type: current.type, level: current.level, durationS: t - current.start } : null,
      emergency: { state: this.emergency.state, remaining: this.emergency.remaining(t), event: emergencyEvent, reason: this.emergency.reason },
      calibration, transitions: transitions.map((x) => ({ kind: x.kind, type: x.ev.type, level: x.ev.level, id: x.ev.id })),
    };
    return this.status;
  }

  record(tr, wall) {
    const ev = tr.ev;
    let inc = this.incidents.find((i) => i.id === ev.id);
    if (!inc) {
      inc = { id: ev.id, type: ev.type, start: ev.startWall, end: null, durationS: 0, peak: ev.level, evidence: {} };
      this.incidents.push(inc);
    }
    inc.peak = ev.peak || ev.level || inc.peak;
    inc.evidence = { ...ev.evidence };
    inc.durationS = Math.max(0, ev.last - ev.start);
    if (tr.kind === "ended") inc.end = tr.endWall;
    inc.risk = incidentRisk(inc.type, inc.durationS, inc.evidence, inc.peak);
  }

  acknowledge(t) { this.alerts.acknowledge(t); if (this.emergency.state === "countdown") this.emergency.cancel(t); }

  finish(t, wall) {
    for (const tr of this.alerts.closeAll(t)) this.record(tr, wall);
    return this.summary();
  }

  summary() {
    const byType = {};
    for (const i of this.incidents) byType[i.type] = (byType[i.type] || 0) + 1;
    const scores = this.timeline.map((x) => x.risk);
    const peak = this.incidents.reduce((m, i) => Math.max(m, i.risk ? i.risk.score : 0), 0);
    const avg = scores.length ? scores.reduce((a, b) => a + b, 0) / scores.length : 0;
    const sessionScore = Math.round(Math.min(100, 0.6 * peak + 0.4 * avg + 3 * Math.min(10, this.incidents.length)));
    return {
      incidents: this.incidents.length, byType, peakIncident: peak, avgRisk: Math.round(avg),
      sessionScore, overall: sessionScore >= 70 ? "high" : sessionScore >= 40 ? "moderate" : "low",
      blinks: this.drowsy.blinkCount, longBlinks: this.drowsy.longBlinkCount, yawns: this.drowsy.yawnCount,
    };
  }
}
