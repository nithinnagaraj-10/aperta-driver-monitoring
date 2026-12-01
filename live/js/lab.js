// lab.js - the Testing & Simulation Lab (port of sim.py): scripted drivers run
// through the real decision engine, flagged as simulated, never alert anyone.
const OPEN_EAR = 0.29, CLOSED_EAR = 0.05;

const P = (seconds, label, o = {}) => ({ seconds, label, blinkPeriod: 4, blinkS: [0.15, 0.15], eyesClosed: false, yaw: 0, pitch: 0, yawnEvery: 0, face: true, person: null, phone: false, ...o });
function sc(key, title, tests, phases, expect, extra = {}) {
  const duration = phases.reduce((a, p) => a + p.seconds, 0);
  const phonePhases = [];
  let acc = 0;
  for (const p of phases) { if (p.phone) phonePhases.push([acc, acc + p.seconds]); acc += p.seconds; }
  return { key, title, tests, phases, expect, duration, phonePhases, actions: [], speed: 1, expectEmergency: null, ...extra };
}

export const SCENARIOS = [
  sc("alert", "Alert driver", "No false alarms during normal driving with natural blinks and small head movements.",
    [P(60, "Normal driving")], { PROLONGED_EYE_CLOSURE: false, LOOKING_AWAY: false, DROWSINESS_WARNING: false, FATIGUE_PREDICTED: false }),
  sc("distracted", "Distracted driver", "Brief mirror glances are ignored; a long look away and a phone are flagged.",
    [P(12, "Normal"), P(1.2, "Mirror glance", { yaw: 40 }), P(8, "Normal"), P(7, "Looking away", { yaw: 45 }), P(8, "Normal"),
      P(10, "Phone in view", { phone: true }), P(10, "Normal")], { LOOKING_AWAY: true, PHONE_DETECTED: true, PROLONGED_EYE_CLOSURE: false }),
  sc("drowsy", "Gradual drowsiness", "Blinks slowly lengthen and yawns appear: the fatigue trend should warn before the classic drowsiness thresholds (runs at 4x).",
    [P(150, "Normal (learning baseline)"), P(240, "Fatigue building", { blinkS: [0.15, 0.45], yawnEvery: 60 }),
      P(60, "Drowsy", { blinkPeriod: 3, blinkS: [0.6, 0.8], yawnEvery: 25 })], { DROWSINESS_WARNING: true }, { speed: 4 }),
  sc("microsleep", "Microsleep → emergency", "Eyes close for 7 s: critical alarm, then the emergency countdown (rehearsal - nobody is contacted). The scripted driver does not respond.",
    [P(15, "Normal"), P(7, "Eyes closed", { eyesClosed: true }), P(25, "Awake again")], { PROLONGED_EYE_CLOSURE: true }, { expectEmergency: true }),
  sc("responsive", "Responsive driver", "Eyes close for 3 s and the driver presses \"I'm alert\" after 2 s; recovery then needs a minute of normal driving.",
    [P(15, "Normal"), P(3, "Eyes closed", { eyesClosed: true }), P(70, "Recovering")], { PROLONGED_EYE_CLOSURE: true },
    { actions: [[17.6, "ack"]], expectEmergency: false }),
  sc("ignoring", "Ignoring warnings", "Repeated long distractions without response: alerts escalate to critical, then to the emergency countdown.",
    [P(10, "Normal"), P(14, "Looking away", { yaw: 45 }), P(6, "Normal"), P(14, "Looking away", { yaw: -45 }), P(6, "Normal"),
      P(10, "Looking away", { yaw: 45 }), P(10, "Normal")], { LOOKING_AWAY: true }),
  sc("camera_view", "Driver leaves the seat", "Nobody is in view for 6 s: \"Driver not detected\", not a look-away warning.",
    [P(12, "Normal"), P(6, "Out of view", { face: false }), P(12, "Normal")], { FACE_NOT_VISIBLE: true, LOOKING_AWAY: false, PROLONGED_EYE_CLOSURE: false }),
  sc("turned_away", "Head turned out of view", "The driver turns so far the face can't be tracked, but is still in the seat: \"Look at the road\", not \"Driver not detected\".",
    [P(12, "Normal"), P(1, "Turning", { yaw: 25 }), P(6, "Head turned away", { face: false, person: true }), P(10, "Normal")],
    { LOOKING_AWAY: true, FACE_NOT_VISIBLE: false, PROLONGED_EYE_CLOSURE: false }),
];

function phaseAt(s, t) {
  let acc = 0;
  for (const p of s.phases) { if (t < acc + p.seconds) return [p, t - acc]; acc += p.seconds; }
  const last = s.phases[s.phases.length - 1];
  return [last, last.seconds];
}

/** Whether a person is in the seat at scenario time t (for the person detector). */
export function scenarioPerson(s, t) {
  const [p] = phaseAt(s, t);
  return p.person === null ? p.face : p.person;
}

/** Face measurements the scripted driver produces at scenario time t (null = out of view). */
export function scenarioFace(s, t) {
  const [p, lt] = phaseAt(s, t);
  if (!p.face) return null;
  let ear;
  if (p.eyesClosed) ear = CLOSED_EAR;
  else {
    const blink = p.blinkS[0] + (p.blinkS[1] - p.blinkS[0]) * (lt / Math.max(p.seconds, 1e-6));
    ear = p.blinkPeriod && t % p.blinkPeriod < blink ? CLOSED_EAR : OPEN_EAR;
  }
  const mar = p.yawnEvery && lt % p.yawnEvery < 2.2 ? 0.85 : 0.05;
  return { ear, yaw: p.yaw + 1.5 * Math.sin(t / 3), pitch: p.pitch, mar, label: p.label };
}

export function scenarioSummary(s) {
  let acc = 0;
  const phases = s.phases.map((p) => { const r = { start: acc, end: acc + p.seconds, label: p.label }; acc += p.seconds; return r; });
  return { key: s.key, title: s.title, tests: s.tests, duration_s: s.duration, speed: s.speed, phases, expect: s.expect,
    actions: s.actions.map(([t, action]) => ({ t, action })) };
}

/** Draws the synthetic driver so the Lab is watchable on the Drive tab. */
export function drawScenarioFrame(c, spec, phone, t, s) {
  const g = c.getContext("2d"), W = c.width, H = c.height;
  const grad = g.createLinearGradient(0, 0, 0, H); grad.addColorStop(0, "#1b2a44"); grad.addColorStop(1, "#0b1120");
  g.fillStyle = grad; g.fillRect(0, 0, W, H);
  g.fillStyle = "rgba(141,180,255,.5)"; g.font = "600 15px system-ui"; g.fillText(`SIMULATION · ${s.title} · ${t.toFixed(1)} s`, 16, 26);
  if (spec) {
    const cx = W / 2 + spec.yaw * 3.2, cy = H / 2 + 10 + spec.pitch * 2;
    g.fillStyle = "#2a3550"; g.beginPath(); g.ellipse(cx, cy + 210, 190, 120, 0, Math.PI, 2 * Math.PI); g.fill();
    g.fillStyle = "#d9b08c"; g.beginPath(); g.ellipse(cx, cy, 105 - Math.abs(spec.yaw) * 0.6, 140, 0, 0, 2 * Math.PI); g.fill();
    g.fillStyle = "#2b2220"; g.beginPath(); g.ellipse(cx, cy - 95, 112, 62, 0, Math.PI, 2 * Math.PI); g.fill();
    const open = spec.ear > 0.15;
    for (const dx of [-42, 42]) {
      const ex = cx + dx + spec.yaw * 0.4, ey = cy - 22;
      if (open) {
        g.fillStyle = "#f4f4f4"; g.beginPath(); g.ellipse(ex, ey, 22, 12, 0, 0, 2 * Math.PI); g.fill();
        g.fillStyle = "#3a2a20"; g.beginPath(); g.arc(ex + spec.yaw * 0.15, ey, 7, 0, 2 * Math.PI); g.fill();
      } else { g.strokeStyle = "#5a3d30"; g.lineWidth = 3; g.beginPath(); g.ellipse(ex, ey, 22, 5, 0, 0, Math.PI); g.stroke(); }
      g.strokeStyle = open ? "#39C2A5" : "#EE4B57"; g.lineWidth = 2; g.beginPath(); g.ellipse(ex, ey, 26, 15, 0, 0, 2 * Math.PI); g.stroke();
    }
    g.fillStyle = "#7a3b3b"; g.beginPath(); g.ellipse(cx + spec.yaw * 0.3, cy + 62, 30, spec.mar > 0.5 ? 26 : 6, 0, 0, 2 * Math.PI); g.fill();
    g.fillStyle = "rgba(237,242,249,.8)"; g.font = "13px system-ui"; g.fillText(spec.label, 16, H - 16);
  } else if (s && scenarioPerson(s, t)) {           // head turned away: back of the head and shoulders
    g.fillStyle = "#2a3550"; g.beginPath(); g.ellipse(W / 2, H / 2 + 220, 190, 120, 0, Math.PI, 2 * Math.PI); g.fill();
    g.fillStyle = "#2b2220"; g.beginPath(); g.ellipse(W / 2 + 30, H / 2 + 10, 100, 135, 0, 0, 2 * Math.PI); g.fill();
    g.fillStyle = "rgba(237,242,249,.8)"; g.font = "13px system-ui"; g.fillText("Head turned away", 16, H - 16);
  } else { g.fillStyle = "rgba(237,242,249,.7)"; g.font = "600 20px system-ui"; g.fillText("Driver out of view", W / 2 - 90, H / 2); }
  if (phone) { g.fillStyle = "#11151f"; g.fillRect(420, 260, 90, 150); g.strokeStyle = "#8DB4FF"; g.lineWidth = 2; g.strokeRect(426, 268, 78, 128); }
}
