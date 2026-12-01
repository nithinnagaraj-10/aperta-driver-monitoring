// backend.js - the Aperta "server", running inside the page.
//
// The dashboard (ui.js) is the same code as the desktop app's web UI. There it
// talks to a Python server over HTTP; here every request is answered by this
// module instead, with the same JSON shapes. The camera, MediaPipe, the
// decision engine, sessions, incidents, snapshots, reports and exports all
// live in this browser tab. Nothing is uploaded; the only network traffic is
// the static site itself and ntfy alerts the user sets up.
import { CONFIG, LABELS, incidentRisk, percentile } from "./core.js";
import { Monitor } from "./engine.js";
import { SCENARIOS, scenarioFace, scenarioPerson, scenarioSummary, drawScenarioFrame } from "./lab.js";
import { DB } from "./db.js";
import { analyseSession, computeAnalytics, summarizeResponses } from "./analysis.js";
import { buildReportPdf } from "./reportpdf.js";
import { zipFiles } from "./zip.js";

const now = () => Date.now() / 1000;
const finite = (v) => typeof v === "number" && Number.isFinite(v);
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const round = (v, d = 2) => (finite(v) ? Math.round(v * 10 ** d) / 10 ** d : null);
const ls = {
  get(k, d) { try { const v = JSON.parse(localStorage.getItem(k)); return v ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); return true; } catch { return false; } },
};
class HttpError extends Error { constructor(msg, status = 400) { super(msg); this.status = status; } }

// ================================================================ settings
// Same sections, keys and defaults as the Python config, so the Settings page is identical.
const DEFAULTS = {
  drowsiness: { ear_closed: 0.2, ear_open: 0.23, blink_max_s: 0.5, prolonged_closure_s: 1.5, window_s: 60, min_window_coverage: 0.5,
    perclos_threshold: 0.15, long_blinks_threshold: 3, mar_yawn: 0.6, yawn_min_s: 1.5, yawns_threshold: 3, warning_recovery_s: 10 },
  adaptive: { enabled: true, history_s: 90, sample_hz: 10, min_samples: 40, open_percentile: 85, closed_percentile: 3, closed_fraction: 0.5,
    open_fraction: 0.65, max_drift: 0.25, blendshape_weight: 0.35, pitch_compensation: 0.3, stable_yaw_deg: 20, stable_pitch_deg: 15, auto_pose_baseline: true },
  prediction: { enabled: true, baseline_s: 120, trend_window_s: 300, rising_slope: 1.5, warn_score: 35, drowsy_score: 70, min_confidence: 0.35, confirm_s: 20 },
  distraction: { yaw_threshold_deg: 30, pitch_threshold_deg: 20, recovery_ratio: 0.8, looking_away_s: 2, recovery_s: 0.7, smoothing_alpha: 0.4 },
  phone: { enabled: true, score_threshold: 0.45, detect_every_n_frames: 3, window: 8, min_hits: 4, clear_s: 2 },
  alerts: { cooldown_s: 10, merge_gap_s: 2, escalate_after_s: 5, ack_silence_s: 15, browser_audio: true, voice_prompts: true, emergency_closure_s: 4,
    unresponsive_after_s: 10, fatigue_escalate_index: 75, ramp_s: 8, advisory_sound_s: 6, advisory_repeat_s: 180 },
  recovery: { fatigue_s: 60, emergency_s: 120, distraction_s: 15, max_blink_s: 0.5 },
  incidents: { capture_snapshots: true, max_per_session: 40, jpeg_quality: 80 },
  emergency: { enabled: true, countdown_s: 15, auto_cancel_recovery_s: 5, redispatch_cooldown_s: 300, share_location: true, emergency_number: "112" },
  privacy: { retention_days: 0 },
};
const LIMITS = { jpeg_quality: [10, 100], open_percentile: [0, 100], closed_percentile: [0, 100], closed_fraction: [0, 1], open_fraction: [0, 1],
  max_drift: [0, 1], blendshape_weight: [0, 1], pitch_compensation: [0, 1], smoothing_alpha: [0.01, 1], recovery_ratio: [0.1, 1],
  score_threshold: [0.05, 1], min_confidence: [0, 1], perclos_threshold: [0.01, 1], window: [1, 50], min_hits: [1, 50], sample_hz: [1, 60],
  detect_every_n_frames: [1, 30], countdown_s: [3, 120], max_per_session: [0, 200], window_s: [10, 600], history_s: [10, 600] };

function loadSettings() {
  const saved = ls.get("aperta.settings", {});
  const out = structuredClone(DEFAULTS);
  for (const [sec, vals] of Object.entries(saved && typeof saved === "object" ? saved : {})) {
    if (!out[sec] || typeof vals !== "object" || !vals) continue;
    for (const [k, v] of Object.entries(vals)) {
      try { out[sec][k] = coerce(v, out[sec][k], `${sec}.${k}`); } catch { /* ignore a bad stored value */ }
    }
  }
  return out;
}
function coerce(value, current, name) {
  if (typeof current === "boolean") return typeof value === "string" ? ["1", "true", "yes", "on"].includes(value.trim().toLowerCase()) : !!value;
  if (typeof current === "string") {
    if (value === null || typeof value === "object") throw new HttpError(`Invalid value for ${name}`);
    return String(value).trim().slice(0, 200);
  }
  const n = typeof value === "number" ? value : typeof value === "string" && value.trim() !== "" ? Number(value) : NaN;
  if (!finite(n)) throw new HttpError(`Invalid value for ${name}: ${String(value).slice(0, 30)}`);
  if (n < 0) throw new HttpError(`${name} must not be negative`);
  if (n > 1e6) throw new HttpError(`${name} is unrealistically large`);
  const lim = LIMITS[name.split(".")[1]];
  if (lim && (n < lim[0] || n > lim[1])) throw new HttpError(`${name} must be between ${lim[0]} and ${lim[1]}`);
  return Number.isInteger(current) && !name.endsWith("_s") ? Math.round(n) : n;      // durations may be fractional
}
const camel = (k) => k.replace(/_([a-z])/g, (_, c) => c.toUpperCase());
function applySettings(st) {
  for (const sec of ["drowsiness", "adaptive", "distraction", "phone", "alerts", "emergency"]) {
    const target = CONFIG[sec === "drowsiness" ? "drowsy" : sec];
    if (!target) continue;
    for (const [k, v] of Object.entries(st[sec])) { const ck = camel(k); if (ck in target) target[ck] = v; }
  }
  if (!st.adaptive.enabled) CONFIG.adaptive.minSamples = 1e9;          // stay on the fixed thresholds
  CONFIG.distraction.autoBaselineS = st.adaptive.auto_pose_baseline ? 8 : 1e9;
}
let settings = loadSettings();
applySettings(settings);

// ================================================================ storage
const db = new DB();
const contactsKey = "aperta.contacts", profilesKey = "aperta.profiles", logKey = "aperta.elog", counterKey = "aperta.counter";
const TOPIC_RE = /^[A-Za-z0-9_-]{1,64}$/, PHONE_RE = /^\+?[0-9 ()-]{6,20}$/, EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/, TG_RE = /^-?[0-9]{5,20}$/;
const CONTACT_FIELDS = ["name", "relation", "phone", "email", "ntfy_topic", "telegram_chat_id"];
function validContact(data) {
  if (!data || typeof data !== "object") throw new HttpError("Expected a JSON object");
  const c = Object.fromEntries(CONTACT_FIELDS.map((k) => [k, (typeof data[k] === "string" || typeof data[k] === "number" ? String(data[k]) : "").trim().slice(0, 120)]));
  if (!c.name) throw new HttpError("Contact name is required");
  if (!(c.phone || c.email || c.ntfy_topic || c.telegram_chat_id)) throw new HttpError("Give at least one of: ntfy topic, phone or email");
  if (c.phone && !PHONE_RE.test(c.phone)) throw new HttpError("Phone number should look like +91 98765 43210");
  if (c.email && !EMAIL_RE.test(c.email)) throw new HttpError("Email address is not valid");
  if (c.ntfy_topic && !TOPIC_RE.test(c.ntfy_topic)) throw new HttpError("ntfy topic may only contain letters, digits, - and _");
  if (c.telegram_chat_id && !TG_RE.test(c.telegram_chat_id)) throw new HttpError("Telegram chat ID is a number, e.g. 123456789");
  return c;
}
const contacts = () => ls.get(contactsKey, []).filter((c) => c && typeof c === "object").flatMap((c) => { try { return [{ ...validContact(c), id: String(c.id || "").slice(0, 20) }]; } catch { return []; } });
const profiles = () => { const p = ls.get(profilesKey, {}); return p && typeof p === "object" && !Array.isArray(p) ? p : {}; };
const profileKey = (name) => String(name || "").trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40);
function elog(stage, channel = "", target = "", ok = null, detail = "") {
  const log = ls.get(logKey, []);
  const rows = Array.isArray(log) ? log : [];
  rows.push({ id: (rows.length ? rows[rows.length - 1].id : 0) + 1, ts: now(), session_id: session ? session.id : null, stage, channel, target, ok, detail: String(detail).slice(0, 300) });
  ls.set(logKey, rows.slice(-200));
}
function nextSessionId() { const n = (ls.get(counterKey, 0) | 0) + 1; ls.set(counterKey, n); return n; }

// ================================================================ vision
let vision = null, visionError = "", visionLoading = null;
function loadVision() {
  if (!visionLoading) {
    visionLoading = import("./vision.js").then(async ({ Vision }) => {
      const v = new Vision();
      await v.load(() => push(true));
      vision = v; visionError = ""; push(true);
      return v;
    }).catch((e) => { visionError = `could not load (${e && e.message ? e.message : e})`; visionLoading = null; push(true); throw e; });
  }
  return visionLoading;
}

// ================================================================ session
let session = null;           // the running session
let lastFinished = null, lastEndedReason = "";
let eventVersion = 0;
const uploads = new Map();    // "upload:N" -> File
let location = null;          // last GPS fix
const feedCanvas = () => document.getElementById("feed");
const camVideo = () => document.getElementById("cam");

async function openCamera(index) {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new HttpError("This browser cannot use a camera here (it needs HTTPS and a modern browser).", 409);
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 30 } }, audio: false });
  } catch (e) {
    throw new HttpError(e && e.name === "NotAllowedError" ? "Camera permission was denied. Allow the camera for this site (address bar) and try again."
      : e && e.name === "NotFoundError" ? "No camera was found on this device." : `Could not open the camera: ${e && e.message ? e.message : e}`, 409);
  }
  if (index > 0) {
    const cams = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput");
    if (!cams[index]) { stream.getTracks().forEach((t) => t.stop()); throw new HttpError(`Camera ${index} not found — this device has ${cams.length} camera${cams.length === 1 ? "" : "s"} (numbered from 0).`, 409); }
    stream.getTracks().forEach((t) => t.stop());
    stream = await navigator.mediaDevices.getUserMedia({ video: { deviceId: { exact: cams[index].deviceId }, width: { ideal: 640 }, height: { ideal: 480 } }, audio: false });
  }
  return stream;
}

async function startSession(body) {
  if (session) throw new HttpError("A session is already running", 409);
  const raw = String(body.source ?? "0").trim() || "0";
  const driver = String(body.driver || "").trim().slice(0, 60) || "Driver";
  const video = camVideo();
  let stream = null, fileUrl = null, live = true, sourceLabel;
  if (/^\d{1,2}$/.test(raw)) {
    stream = await openCamera(Number(raw));
    sourceLabel = `camera ${raw}`;
  } else if (uploads.has(raw)) {
    fileUrl = URL.createObjectURL(uploads.get(raw)); live = false; sourceLabel = uploads.get(raw).name.slice(0, 80);
  } else throw new HttpError("Unknown video source. Choose Webcam, or pick a video file.", 409);
  try { await loadVision(); } catch (e) { if (stream) stream.getTracks().forEach((t) => t.stop()); throw new HttpError(`The face model could not be loaded: ${e.message || e}`, 409); }
  video.srcObject = stream; video.src = fileUrl || "";
  if (!stream) video.removeAttribute("srcObject");
  try {
    await new Promise((res, rej) => {
      if (video.readyState >= 1) return res();
      video.onloadedmetadata = () => res();
      video.onerror = () => rej(new Error("This video can't be decoded by the browser. Try an MP4 (H.264) or WebM file."));
      setTimeout(() => rej(new Error("Timed out waiting for the video.")), 15000);
    });
    await video.play();
  } catch (e) {
    if (stream) stream.getTracks().forEach((t) => t.stop());
    if (fileUrl) URL.revokeObjectURL(fileUrl);
    throw new HttpError(e.message || String(e), 409);
  }
  return begin({ driver, live, source: sourceLabel, stream, fileUrl, kind: "video" });
}

function begin({ driver, live, source, stream = null, fileUrl = null, kind, scenario = null, speed = 1 }) {
  const monitor = new Monitor(CONFIG);
  const prof = scenario ? null : profiles()[profileKey(driver)];
  let poseBaseline = "default";
  if (prof && prof.eyes && finite(prof.eyes.open_left)) monitor.eyes.seed(prof.eyes.open_left, prof.eyes.open_right);
  if (prof && prof.pose && finite(prof.pose.yaw)) { monitor.looking.setBaseline(prof.pose.yaw, prof.pose.pitch); poseBaseline = "profile"; }
  if (prof && prof.mouth && finite(prof.mouth.rest_p90)) monitor.mouth.v = Array(40).fill(prof.mouth.rest_p90);
  session = {
    id: nextSessionId(), driver, live, source, stream, fileUrl, kind, scenario, speed, monitor,
    startedAt: now(), t0: performance.now(), frames: 0, fpsN: 0, fpsT: performance.now(), fps: 0,
    lat: [], stages: { read: 0, face: 0, pose: 0, eyes: 0, phone: 0, decide: 0, overlay: 0 }, lastFrameT: performance.now(),
    luma: 120, contrast: 40, lumaT: 0, faceHist: [], poseHist: [],
    events: new Map(), snapshots: [], responses: [], recoveries: [], timeline: [], lastSampleT: -1,
    clips: [], pendingClips: [], ring: [], clipT: -1,
    calibration: { active: false, progress: 0, message: "", baseline: null }, poseBaseline,
    profile: prof ? { sessions: prof.sessions || 0 } : null, emergency: { dispatching: false, results: [], message: "", reason: "" },
    recovery: { active: false, kind: "", required_s: 0, progress_s: 0, resets: 0, recovered: 0, last_reset_reason: "", startT: 0 },
    trend: newTrend(), rest: { tier: "none", announcedTier: "none", announce: false }, lastStatus: null, simT: 0, lastPerfKey: "",
  };
  lastEndedReason = "";
  elog("session", "", "", null, live ? `Session started (${source})` : `Session started (${source}, rehearsal)`);
  if (live && settings.emergency.share_location) startGeo();
  loop();
  push(true);
  return { session_id: session.id, source };
}

async function stopSession(reason = "stopped by user") {
  if (!session) throw new HttpError("No session is running", 409);
  const s = session;
  session = null;
  const t = s.kind === "lab" ? s.simT : mediaT(s);
  s.monitor.finish(t, Date.now());
  for (const inc of s.monitor.incidents) syncEvent(s, inc);
  for (const r of s.responses) if (r.outcome === "pending") r.outcome = "unresolved";
  for (const p of s.pendingClips) finishClip(s, p);      // session ended mid-clip: keep what we have
  s.pendingClips = [];
  if (s.stream) s.stream.getTracks().forEach((tr) => tr.stop());
  if (s.fileUrl) URL.revokeObjectURL(s.fileUrl);
  const v = camVideo(); v.pause(); v.srcObject = null; v.removeAttribute("src");
  stopGeo();
  if (s.live && s.kind !== "lab" && s.driver !== "Driver") saveProfile(s);
  // The finished record is known (and readable) at once, before the database
  // write completes, so the dashboard never asks for a session that isn't there yet.
  const rec = sessionRecord(s, reason);
  savingRecords.set(rec.id, rec);
  lastFinished = rec.id; lastEndedReason = reason;
  eventVersion++;
  push(true);
  try { await db.putSession(rec); } catch (e) { console.warn("Could not save the session:", e); dbState = { healthy: false, error: String(e.message || e) }; }
  finally { savingRecords.delete(rec.id); }
  return { session_id: rec.id };
}

function sessionRecord(s, reason) {
  const events = [...s.events.values()];
  const ended = now();
  const rec = {
    id: s.id, driver_label: s.kind === "lab" ? `Lab: ${s.scenario.title}` : s.driver, source: s.kind === "lab" ? `lab:${s.scenario.key}` : s.source,
    simulated: s.kind === "lab" ? 1 : 0, live: s.live, started_at: s.startedAt, ended_at: ended, duration_s: round(ended - s.startedAt, 1),
    status: "completed", notes: reason, frames_processed: s.frames, avg_fps: round(s.frames / Math.max(1, ended - s.startedAt), 2),
    calibration: s.calibration.baseline, events, timeline: s.timeline, snapshots: s.snapshots, responses: s.responses, recoveries: s.recoveries, clips: s.clips,
    lab: s.kind === "lab" ? { key: s.scenario.key, speed: s.speed, countdownSeen: !!s.countdownSeen, levelsSeen: [...(s.levelsSeen || [])],
      sim_s: round(s.simT, 1), completed: reason === "video source ended" } : null,
  };
  const a = analyseSession(rec);
  rec.risk_score = a.score; rec.risk_level = a.level; rec.event_count = events.length;
  return rec;
}

function saveProfile(s) {
  const all = profiles(), key = profileKey(s.driver);
  if (!key || key === "driver") return;
  const learned = s.monitor.eyes.learnedOpen();
  const old = all[key] || { name: s.driver, sessions: 0, created: now() };
  const blend = (o, n) => (o && n ? Object.fromEntries(Object.entries(n).map(([k, v]) => [k, finite(o[k]) ? round(0.7 * o[k] + 0.3 * v, 4) : v])) : n || o || null);
  const rest = s.monitor.mouth.v.length >= 40 ? { rest_p90: round(percentile(s.monitor.mouth.v, 90), 4) } : null;
  all[key] = { ...old, name: s.driver, sessions: (old.sessions || 0) + 1, updated: now(),
    eyes: blend(old.eyes, learned ? { open_left: round(learned.left, 4), open_right: round(learned.right, 4) } : null),
    pose: blend(old.pose, s.monitor.looking.baseline ? { yaw: round(s.monitor.looking.baseline.yaw, 2), pitch: round(s.monitor.looking.baseline.pitch, 2) } : null),
    mouth: blend(old.mouth, rest), blink: null, calibrated: !!old.calibrated || !!s.calibration.baseline };
  const keys = Object.keys(all);
  if (keys.length > 50) delete all[keys.sort((a, b) => (all[a].updated || 0) - (all[b].updated || 0))[0]];
  ls.set(profilesKey, all);
}

// ================================================================ frame loop
const mediaT = (s) => (s.kind === "video" && !s.live ? camVideo().currentTime : (performance.now() - s.t0) / 1000);

function loop() {
  const s = session;
  if (!s) return;
  const video = camVideo();
  const next = () => {
    if (session !== s) return;
    if (s.kind === "lab" || document.hidden || !("requestVideoFrameCallback" in video)) setTimeout(loop, s.kind === "lab" ? 33 : 15);
    else video.requestVideoFrameCallback(() => loop());
  };
  try {
    if (s.kind === "lab") labTick(s);
    else if (!s.live && video.ended) { stopSession("video source ended"); return; }
    else if (video.readyState >= 2 && !video.paused) frame(s, video);
  } catch (e) { console.error("Frame failed:", e); }
  next();
}

function frame(s, video) {
  const tRead = performance.now();
  s.stages.read = ema(s.stages.read, tRead - s.lastFrameT); s.lastFrameT = tRead;
  const ts = s.live ? performance.now() : video.currentTime * 1000;
  const a0 = performance.now();
  const a = vision.analyse(video, ts);
  const a1 = performance.now();
  s.lastFace = a.face ? (a.face.leftEar + a.face.rightEar) / 2 : null;
  if (performance.now() - s.lumaT > 500) { measureLight(s, video); s.lumaT = performance.now(); }
  step(s, mediaT(s), a, a1 - a0, video);
}

function step(s, t, a, analyseMs, source) {
  const d0 = performance.now();
  const trend = s.trend.state;
  const st = s.monitor.step(t, Date.now(), { ...a, trend, fatigueWarning: trend.early ? { trend_score: trend.score, slope_per_min: trend.slope_per_min, confidence: trend.confidence } : null,
    recovering: s.recovery.active });
  const d1 = performance.now();
  s.frames++; s.fpsN++;
  if (d1 - s.fpsT >= 1000) { s.fps = (s.fpsN * 1000) / (d1 - s.fpsT); s.fpsN = 0; s.fpsT = d1; }
  // per-frame bookkeeping
  s.faceHist.push(st.face ? 1 : 0); if (s.faceHist.length > 150) s.faceHist.shift();
  s.poseHist.push(a.pose ? 1 : 0); if (s.poseHist.length > 150) s.poseHist.shift();
  if (st.level) (s.levelsSeen ||= new Set()).add(st.level);
  if (st.emergency.state === "countdown") s.countdownSeen = true;
  handleCalibration(s, st);
  handleTransitions(s, st, t);
  handleEmergency(s, st);
  updateRecovery(s, st, t);
  updateTrend(s, st, t);
  updateRest(s, st, t);
  updateResponses(s, st, t);
  sample(s, st, t);
  const o0 = performance.now();
  drawFeed(s, source, a, st);
  const o1 = performance.now();
  s.stages.face = ema(s.stages.face, analyseMs * 0.8); s.stages.phone = ema(s.stages.phone, a.phoneRan ? analyseMs * 0.2 : 0);
  s.stages.pose = ema(s.stages.pose, 0.05); s.stages.eyes = ema(s.stages.eyes, (d1 - d0) * 0.4); s.stages.decide = ema(s.stages.decide, (d1 - d0) * 0.6);
  s.stages.overlay = ema(s.stages.overlay, o1 - o0);
  s.lat.push(analyseMs + (d1 - d0) + (o1 - o0)); if (s.lat.length > 120) s.lat.shift();
  captureClipFrame(s, t);
  s.lastStatus = st;
  push();
}

// ----- black-box clips: a rolling buffer of small JPEG frames; each incident keeps
// CLIP.pre seconds before and CLIP.post seconds after the moment it was detected.
const CLIP = { fps: 5, pre: 5, post: 4, width: 360, quality: 0.6, max: 15 };
function captureClipFrame(s, t) {
  if (!settings.incidents.capture_snapshots || t - s.clipT < 1 / CLIP.fps) return;
  const src = feedCanvas();
  if (!src || !src.width) return;
  s.clipT = t;
  let url;
  try {
    const c = captureClipFrame.c || (captureClipFrame.c = document.createElement("canvas"));
    const h = Math.round((src.height / src.width) * CLIP.width) || 270;
    if (c.width !== CLIP.width || c.height !== h) { c.width = CLIP.width; c.height = h; }
    c.getContext("2d").drawImage(src, 0, 0, c.width, c.height);
    url = c.toDataURL("image/jpeg", CLIP.quality);
  } catch { return; }
  s.ring.push([t, url]);
  while (s.ring.length && t - s.ring[0][0] > CLIP.pre) s.ring.shift();
  for (const p of s.pendingClips) { p.frames.push([t, url]); }
  const done = s.pendingClips.filter((p) => t - p.t0 >= CLIP.post);
  for (const p of done) finishClip(s, p);
  s.pendingClips = s.pendingClips.filter((p) => t - p.t0 < CLIP.post);
}
function startClip(s, ev, t) {
  if (!settings.incidents.capture_snapshots || s.clips.length + s.pendingClips.length >= CLIP.max) return;
  s.pendingClips.push({ event_id: ev.id, event_type: ev.event_type, t0: t, frames: [...s.ring] });
}
function finishClip(s, p) {
  if (p.frames.length < 3) return;
  const id = s.id * 1000 + s.clips.length + 1;
  s.clips.push({ id, session_id: s.id, event_id: p.event_id, event_type: p.event_type, fps: CLIP.fps, frames: p.frames.length,
    times: p.frames.map(([ft]) => round(ft - p.t0, 1)), urls: p.frames.map(([, u]) => u) });
}
const ema = (old, v) => (finite(old) && old > 0 ? old * 0.85 + v * 0.15 : v);

function measureLight(s, video) {
  try {
    const c = measureLight.c || (measureLight.c = Object.assign(document.createElement("canvas"), { width: 40, height: 30 }));
    const g = c.getContext("2d", { willReadFrequently: true });
    g.drawImage(video, 0, 0, 40, 30);
    const px = g.getImageData(0, 0, 40, 30).data;
    let sum = 0, sq = 0;
    for (let i = 0; i < px.length; i += 4) { const y = 0.299 * px[i] + 0.587 * px[i + 1] + 0.114 * px[i + 2]; sum += y; sq += y * y; }
    const n = px.length / 4, mean = sum / n;
    s.luma = mean; s.contrast = Math.sqrt(Math.max(0, sq / n - mean * mean));
  } catch { /* cross-origin or not ready */ }
}

function handleCalibration(s, st) {
  const c = st.calibration;
  if (!c) { if (s.calibration.active) s.calibration.active = false; return; }
  if (!c.done) { s.calibration.active = true; s.calibration.progress = clamp(1 - c.remaining / 4, 0, 1); return; }
  s.calibration.active = false; s.calibration.progress = 1;
  if (c.ok) {
    const seed = s.monitor.eyes.calibrated;
    s.calibration.baseline = { open_ear_left: round(seed.left, 3), open_ear_right: round(seed.right, 3), open_ear: round((seed.left + seed.right) / 2, 3) };
    s.calibration.message = "Calibrated"; s.poseBaseline = "calibrated";
  } else s.calibration.message = "Calibration failed: your face was not seen clearly. Face the camera in good light and try again.";
}

const EV_KEYS = { closureS: "closure_s", absYaw: "abs_yaw_deg", absPitch: "abs_pitch_deg", missingS: "missing_s", faceTurned: "face_turned", longBlinks: "long_blinks", fatigue: "fatigue_index" };
const snakeEvidence = (e = {}) => Object.fromEntries(Object.entries(e).map(([k, v]) => [EV_KEYS[k] || k, finite(v) ? round(v, 3) : v]));

function syncEvent(s, inc) {
  const id = s.id * 1000 + inc.id;
  const r = incidentRisk(inc.type, inc.durationS, inc.evidence, inc.peak);
  const ev = { id, session_id: s.id, event_type: inc.type, started_at: inc.start / 1000, ended_at: inc.end ? inc.end / 1000 : null,
    duration_s: round(inc.durationS, 2), evidence: snakeEvidence(inc.evidence), severity: inc.peak === "critical" || inc.peak === "emergency" ? "critical" : "warning",
    peak_level: inc.peak, risk_score: r.score, risk_level: r.level };
  s.events.set(id, ev);
  return ev;
}

function handleTransitions(s, st, t) {
  if (!st.transitions.length) return;
  eventVersion++;
  for (const tr of st.transitions) {
    const inc = s.monitor.incidents.find((i) => i.id === tr.id);
    if (!inc) continue;
    const ev = syncEvent(s, inc);
    if (tr.kind === "started" || tr.kind === "escalated" || tr.kind === "emergency") snapshot(s, ev, tr.kind === "emergency" ? "emergency" : tr.kind, tr.level);
    if (tr.kind === "started") startClip(s, ev, t);
    if (tr.kind === "started" && tr.type !== "FACE_NOT_VISIBLE") {
      const prev = [...s.responses].reverse().find((r) => r.event_type === tr.type && r.endT !== null);
      s.responses.push({ id: ev.id, event_id: ev.id, session_id: s.id, event_type: tr.type, started_at: ev.started_at, startT: t, endT: null,
        level: tr.level || "warning", peak_level: tr.level || "warning", response_s: null, outcome: "pending", ignored: 0, escalated: 0,
        improved: null, relapsed: prev && t - prev.endT <= 60 ? 1 : 0, safety_before: s.lastStatus ? s.lastStatus.risk.safety : 100, safety_after: null, followT: null });
    }
    if (tr.kind === "ended") {
      const r = s.responses.find((x) => x.event_id === ev.id);
      if (r && r.endT === null) {
        r.endT = t;
        if (r.outcome === "pending") { r.outcome = "self_corrected"; r.response_s = round(t - r.startT, 2); r.followT = t; }
      }
    }
  }
  for (const inc of s.monitor.incidents) if (!inc.end) syncEvent(s, inc);
}

function snapshot(s, ev, kind, level) {
  if (!settings.incidents.capture_snapshots || s.snapshots.length >= settings.incidents.max_per_session) return;
  const src = feedCanvas();
  if (!src || !src.width) return;
  try {
    const w = 480, h = Math.round((src.height / src.width) * w) || 360;
    const c = document.createElement("canvas"); c.width = w; c.height = h;
    const g = c.getContext("2d");
    g.drawImage(src, 0, 0, w, h);
    g.fillStyle = "rgba(14,15,16,.75)"; g.fillRect(0, h - 26, w, 26);
    g.fillStyle = "#fff"; g.font = "600 13px system-ui"; g.fillText(`${LABELS[ev.event_type] || ev.event_type} · ${kind} · ${new Date().toLocaleTimeString()}`, 8, h - 9);
    s.snapshots.push({ id: s.id * 1000 + s.snapshots.length + 1, session_id: s.id, event_id: ev.id, event_type: ev.event_type, kind, severity: level || ev.severity,
      ts: now(), url: c.toDataURL("image/jpeg", settings.incidents.jpeg_quality / 100), available: true });
  } catch (e) { console.warn("Snapshot failed:", e); }
}

function updateResponses(s, st, t) {
  for (const r of s.responses) {
    if (r.outcome === "pending" && !r.ignored && t - r.startT >= 10) r.ignored = 1;
    const inc = s.monitor.alerts.open[r.event_type];
    if (r.outcome === "pending" && inc) {
      const lvlRank = ["advisory", "system", "warning", "critical", "emergency"];
      if (lvlRank.indexOf(inc.level) > lvlRank.indexOf(r.peak_level)) { r.peak_level = inc.level; r.escalated = 1; }
    }
    if (r.followT !== null && r.improved === null && t - r.followT >= 30) {
      r.safety_after = st.risk.safety; r.improved = st.risk.safety >= Math.max(70, r.safety_before - 5) ? 1 : 0;
    }
  }
}
function acknowledgeResponses(s, t, via) {
  for (const r of s.responses) {
    if (r.outcome === "pending" && r.endT === null) {
      r.outcome = via === "voice" ? "acknowledged_voice" : "acknowledged"; r.response_s = round(t - r.startT, 2); r.followT = t;
    }
  }
}

// recovery: alarms stop at once, but the risk level waits for sustained normal driving (recovery.py)
function updateRecovery(s, st, t) {
  const R = s.recovery, cfg = settings.recovery;
  const cur = st.current;
  if (cur) {
    const kind = cur.type === "LOOKING_AWAY" || cur.type === "PHONE_DETECTED" || cur.type === "FACE_NOT_VISIBLE" ? "distraction" : "fatigue";
    const req = st.level === "emergency" ? cfg.emergency_s : kind === "distraction" ? cfg.distraction_s : cfg.fatigue_s;
    if (R.active && R.progress_s > 0) { R.resets++; R.last_reset_reason = "an alert is still active"; }
    R.active = true; R.kind = st.level === "emergency" ? "emergency" : kind; R.required_s = Math.max(R.active ? R.required_s : 0, req);
    R.progress_s = 0; R.lastT = t; if (!R.startT) R.startT = t;
    return;
  }
  if (!R.active) return;
  const dt = Math.max(0, Math.min(1, t - (R.lastT ?? t))); R.lastT = t;
  if (st.drowsy.eyesClosed && st.drowsy.closureS > cfg.max_blink_s) { if (R.progress_s > 2) { R.resets++; R.last_reset_reason = "eyes closed again"; } R.progress_s = 0; return; }
  if (!st.face) { R.last_reset_reason = "face not visible"; return; }
  R.progress_s += dt;
  if (R.progress_s >= R.required_s) {
    s.recoveries.push({ kind: R.kind, start: R.startT, duration_s: round(t - R.startT, 1), resets: R.resets });
    Object.assign(R, { active: false, progress_s: 0, resets: 0, recovered: R.recovered + 1, startT: 0, required_s: 0, last_reset_reason: "" });
  }
}

// fatigue trend: compares the last minute with the driver's own first minutes (predict.py, simplified)
function newTrend() {
  return { base: [], lastT: -1, hist: [], early: false, earlySince: null,
    state: { ready: false, baseline_progress: 0, score: 0, state: "learning", slope_per_min: 0, confidence: 0, minutes_to_drowsy: null, history: [], projection: [], early_warning: false } };
}
function updateTrend(s, st, t) {
  const T = s.trend, cfg = settings.prediction;
  if (!cfg.enabled || t - T.lastT < 1) return;
  T.lastT = t;
  const d = st.drowsy;
  if (!st.face) return;
  const meanBlink = s.monitor.drowsy.blinks.length ? s.monitor.drowsy.blinks.reduce((x, b) => x + b[1], 0) / s.monitor.drowsy.blinks.length : 0.15;
  const raw = { perclos: d.perclos, blink: meanBlink, long: d.longBlinks, yawns: d.yawns };
  if (T.base.length < cfg.baseline_s) {
    if (!st.level) T.base.push(raw);
    T.state = { ...T.state, ready: false, baseline_progress: round(T.base.length / cfg.baseline_s, 2), state: "learning" };
    return;
  }
  const bp = percentile(T.base.map((x) => x.perclos), 50), bb = percentile(T.base.map((x) => x.blink), 50);
  const score = clamp(45 * Math.max(0, (raw.perclos - bp) / 0.15) + 30 * Math.max(0, (raw.blink - bb) / 0.3) + 12.5 * Math.min(1, raw.long / 3) + 12.5 * Math.min(1, raw.yawns / 3), 0, 100);
  T.hist.push([t, score]);
  while (T.hist.length && t - T.hist[0][0] > cfg.trend_window_s) T.hist.shift();
  let slope = 0, conf = 0;
  if (T.hist.length >= 20) {
    const xs = T.hist.map((p) => p[0] / 60), ys = T.hist.map((p) => p[1]);
    const mx = xs.reduce((a, b) => a + b) / xs.length, my = ys.reduce((a, b) => a + b) / ys.length;
    let sxy = 0, sxx = 0, syy = 0;
    xs.forEach((x, i) => { sxy += (x - mx) * (ys[i] - my); sxx += (x - mx) ** 2; syy += (ys[i] - my) ** 2; });
    slope = sxx > 0 ? sxy / sxx : 0;
    const r2 = sxx > 0 && syy > 0 ? (sxy * sxy) / (sxx * syy) : 0;
    conf = clamp(r2 * Math.min(1, (t - T.hist[0][0]) / Math.min(120, cfg.trend_window_s)), 0, 1);
  }
  const state = conf >= cfg.min_confidence && slope >= cfg.rising_slope ? "rising" : conf >= cfg.min_confidence && slope <= -cfg.rising_slope ? "falling" : "stable";
  const toDrowsy = score >= cfg.drowsy_score ? 0 : state === "rising" && slope > 0 ? (cfg.drowsy_score - score) / slope : null;
  const projection = Array.from({ length: 11 }, (_, m) => { const mid = clamp(score + slope * m, 0, 100), w = m * (2 + 10 * (1 - conf)); return [m, mid, clamp(mid - w, 0, 100), clamp(mid + w, 0, 100)]; });
  const want = state === "rising" && score >= cfg.warn_score && conf >= cfg.min_confidence;
  if (want) { if (T.earlySince === null) T.earlySince = t; } else T.earlySince = null;
  T.early = want && t - T.earlySince >= cfg.confirm_s;
  T.state = { ready: true, baseline_progress: 1, score: round(score, 1), state, slope_per_min: round(slope, 2), confidence: round(conf, 2),
    minutes_to_drowsy: toDrowsy === null ? null : round(toDrowsy, 1), history: T.hist.map(([tt, v]) => [round(tt - t, 1), round(v, 1)]),
    projection: state === "stable" && score < 15 ? [] : projection, early_warning: T.early, factors: {} };
}

// rest recommendation (rest.py, simplified)
function updateRest(s, st, t) {
  const R = s.rest, driveMin = t / 60, cfg = settings.prediction;
  // Only advise rest on evidence that lasts: a fatigue warning held for 30 s, or
  // fatigue warnings that keep coming back - not one brief blip.
  if (st.drowsy.warning) { if (R.warnSince == null) R.warnSince = t; } else R.warnSince = null;
  const sustained = R.warnSince != null && t - R.warnSince >= 30;
  const wall = Date.now();
  const repeated = s.monitor.incidents.filter((i) => i.type === "DROWSINESS_WARNING" && wall - i.start <= 15 * 60000).length >= 2;
  const tr = s.trend.state;
  let tier = "none"; const reasons = [];
  if (st.level === "emergency" || (st.drowsy.longBlinks >= 6 && sustained)) { tier = "urgent"; reasons.push(st.level === "emergency" ? "You stopped responding to alarms" : "Many slow blinks in the last minute"); }
  else if (sustained || repeated || driveMin >= 120 || (tr.ready && tr.score >= cfg.drowsy_score)) {
    tier = "recommend";
    if (sustained) reasons.push("Fatigue signs for more than 30 seconds");
    else if (repeated) reasons.push("Fatigue signs keep coming back");
    if (driveMin >= 120) reasons.push(`Driving for ${Math.round(driveMin)} minutes`);
    if (tr.ready && tr.score >= cfg.drowsy_score) reasons.push("Fatigue trend at drowsy level");
  } else if (driveMin >= 90 || (tr.state === "rising" && tr.score >= cfg.warn_score)) {
    tier = "suggest";
    if (driveMin >= 90) reasons.push(`Driving for ${Math.round(driveMin)} minutes`);
    if (tr.state === "rising" && tr.score >= cfg.warn_score) reasons.push("Fatigue trend is rising");
  }
  const hour = new Date().getHours();
  if (tier !== "none" && (hour >= 0 && hour < 6)) reasons.push("Night-time driving (body clock low)");
  const order = ["none", "suggest", "recommend", "urgent"];
  R.announce = order.indexOf(tier) > order.indexOf(R.announcedTier);
  if (R.announce) R.announcedTier = tier;
  if (tier === "none" && t - (R.lastNoneT ?? t) > 600) R.announcedTier = "none";
  if (tier === "none") R.lastNoneT ??= t; else R.lastNoneT = null;
  Object.assign(R, { tier, reasons, drive_min: round(driveMin, 1),
    headline: { suggest: "Plan a break in the next 30 minutes", recommend: "Take a break within 15 minutes", urgent: "Stop as soon as it is safe" }[tier] || "",
    advice: { suggest: "Plan a short break: stretch and walk for 10 minutes.", recommend: "Take a 15-minute break: get out of the car, drink water, get fresh air.",
      urgent: "A 20-minute nap (coffee just before it) is the most effective fix; if you still feel sleepy, do not continue." }[tier] || "" });
}

function sample(s, st, t) {
  if (t - s.lastSampleT < 1) return;
  s.lastSampleT = t;
  const e = st.eye;
  s.timeline.push({ ts: now(), attention: st.risk.safety, risk_score: round(st.risk.score, 1), openness: e ? round(e.openness, 3) : null,
    ear: st.face && s.lastFace ? round(s.lastFace, 3) : null, fatigue_index: round(st.drowsy.fatigue, 1), perclos: round(st.drowsy.perclos, 4),
    yaw: st.dist.reliable ? round(st.dist.yaw, 1) : null, pitch: st.dist.reliable ? round(st.dist.pitch, 1) : null, face_present: st.face ? 1 : 0,
    eyes_closed: st.drowsy.eyesClosed ? 1 : 0, alert_level: st.level, brightness: round(s.luma, 1), fps: round(s.fps, 1),
    latency_ms: s.lat.length ? round(s.lat[s.lat.length - 1], 1) : null, reliability: reliability(s).score });
  if (s.timeline.length > 4 * 3600) s.timeline.shift();
}

function reliability(s) {
  const mean = (a) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : 0);
  const facePresence = Math.round(100 * mean(s.faceHist));
  const poseFit = Math.round(100 * mean(s.poseHist));
  const eye = s.lastStatus && s.lastStatus.eye ? Math.round(100 * s.lastStatus.eye.confidence) : facePresence ? 60 : 0;
  const fpsScore = Math.round(clamp((s.fps - 5) / 20, 0, 1) * 100);
  const light = Math.round(clamp(Math.min((s.luma - 25) / 60, (235 - s.luma) / 40, 1), 0, 1) * 100);
  const components = { face_presence: facePresence, tracking_stability: fpsScore, eye_measurement: eye, pose_fit: poseFit, lighting: light };
  const score = Math.round(mean(Object.values(components)));
  const ADVICE = { face_presence: "Keep your whole face in view of the camera", tracking_stability: "Close other tabs or apps to raise the frame rate",
    eye_measurement: "Move closer to the camera or face it more directly", pose_fit: "Face the camera more directly", lighting: s.luma < 60 ? "Improve the lighting on your face" : "Avoid strong light behind or on the camera" };
  const weakest = Object.entries(components).sort((a, b) => a[1] - b[1])[0][0];
  return { score, components, weakest, advice: ADVICE[weakest], jitter_pct: 0 };
}

// ================================================================ emergency
function handleEmergency(s, st) {
  const em = st.emergency;
  if (em.state === "countdown" && !s.emergency.countdownLogged) { s.emergency.countdownLogged = true; s.emergency.reason = LABELS[em.reason] || "No response to alarms"; elog("countdown", "", "", null, s.emergency.reason); }
  if (em.state !== "countdown") s.emergency.countdownLogged = false;
  if (em.event === "auto-cancel") elog("cancelled", "", "", null, "driver attentive again");
  if (em.event === "notify") {
    if (!s.live) {
      s.emergency.results = []; s.emergency.message = "Recorded video: rehearsal only - no alert was sent to your contacts.";
      elog("rehearsal", "", "", null, "countdown expired on a recorded video; nothing sent");
    } else dispatch("notify", s.emergency.reason);
  }
  if (em.event === "cooldown") s.emergency.message = "Your contacts were already alerted in the last few minutes.";
}

function compose(kind, reason) {
  const driver = session ? session.driver : "The driver";
  const when = new Date().toLocaleString();
  const loc = settings.emergency.share_location && location && now() - location.ts < 300 ? location : null;
  const url = loc ? `https://maps.google.com/?q=${loc.lat.toFixed(5)},${loc.lon.toFixed(5)}` : "";
  const where = loc ? `Last known location: ${url} (accuracy ±${Math.round(loc.accuracy || 0)} m).` : "Location not available.";
  if (kind === "test") return { title: "Aperta test alert", body: `This is a TEST of the Aperta emergency contact for ${driver}, sent at ${when}. No action is needed.\n${where}`, urgent: false, url };
  if (kind === "all_clear") return { title: "Aperta: driver is OK", body: `${driver} confirmed they are OK at ${when}. No further action is needed.`, urgent: false, url };
  const speed = loc && finite(loc.speed_kmh) ? ` Last GPS speed: ${Math.round(loc.speed_kmh)} km/h.` : "";
  return { title: "Aperta EMERGENCY: driver unresponsive", urgent: true, url,
    body: `${driver} may be unresponsive while driving. Reason: ${reason || "no response to alarms"}. Detected at ${when}; the driver did not respond to a ${settings.emergency.countdown_s}-second alarm countdown.${speed}\n${where}\nTry calling them now. If you cannot reach them and believe they are in danger, call the emergency number (${settings.emergency.emergency_number}) and give the location above.` };
}

async function sendAll(kind, reason) {
  const msg = compose(kind, reason);
  const targets = contacts().filter((c) => c.ntfy_topic);
  const results = await Promise.all(targets.map(async (c) => {
    try {
      const headers = { Title: msg.title.replace(/[^\x20-\x7E]/g, "-"), Priority: msg.urgent ? "urgent" : "default", Tags: msg.urgent ? "rotating_light,car" : "car" };
      if (msg.url) { headers.Click = msg.url; headers.Actions = `view, Open location, ${msg.url}`; }
      const ctl = new AbortController(); const timer = setTimeout(() => ctl.abort(), 10000);
      const r = await fetch(`https://ntfy.sh/${encodeURIComponent(c.ntfy_topic)}`, { method: "POST", body: msg.body, headers, signal: ctl.signal });
      clearTimeout(timer);
      return { channel: "ntfy", target: c.ntfy_topic, ok: r.ok, detail: `HTTP ${r.status}` };
    } catch (e) { return { channel: "ntfy", target: c.ntfy_topic, ok: false, detail: e.name === "AbortError" ? "timed out" : String(e.message || e) }; }
  }));
  for (const r of results) elog(kind === "notify" ? "notify" : kind, r.channel, r.target, r.ok ? 1 : 0, r.detail);
  return results;
}

async function dispatch(kind, reason) {
  const s = session;
  if (s) { s.emergency.dispatching = true; push(true); }
  let results;
  try { results = await sendAll(kind, reason); } catch (e) { results = [{ channel: "all", target: "", ok: false, detail: `dispatch error: ${e.message || e}` }]; }
  if (s) {
    s.emergency.dispatching = false; s.emergency.results = results;
    const sent = results.filter((r) => r.ok).length;
    s.emergency.message = !contacts().length ? `No emergency contacts are configured. Call ${settings.emergency.emergency_number} yourself if help is needed.`
      : !results.length ? "No contact has an ntfy topic - nobody could be notified." : `${sent} of ${results.length} notifications delivered.`;
    push(true);
  }
  return results;
}

// ================================================================ location
let geoWatch = null;
function startGeo() { /* the UI's own geolocation watch posts fixes to /api/location */ }
function stopGeo() { geoWatch = null; }

// ================================================================ drawing
function drawFeed(s, source, a, st) {
  const c = feedCanvas();
  if (!c) return;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const W = Math.round((c.clientWidth || 640) * dpr), H = Math.round((c.clientHeight || 480) * dpr);
  if (c.width !== W || c.height !== H) { c.width = W; c.height = H; }
  const g = c.getContext("2d");
  g.fillStyle = "#05080f"; g.fillRect(0, 0, W, H);
  const vw = a.w || source.videoWidth || source.width || 640, vh = a.h || source.videoHeight || source.height || 480;
  const k = Math.min(W / vw, H / vh), ox = (W - vw * k) / 2, oy = (H - vh * k) / 2;
  try { g.drawImage(source, ox, oy, vw * k, vh * k); } catch { /* not ready */ }
  const P = ([x, y]) => [ox + x * k, oy + y * k];
  if (a.landmarks) {
    const lm = a.landmarks;
    g.fillStyle = "rgba(141,180,255,.38)";
    for (let i = 0; i < 468; i += 3) { const [x, y] = P(lm[i]); g.fillRect(x - 1, y - 1, 2, 2); }
    const closed = st.drowsy.eyesClosed;
    g.lineWidth = 2 * dpr; g.strokeStyle = closed ? "#EE4B57" : "#6DB57E";
    for (const eye of [[33, 7, 163, 144, 145, 153, 154, 155, 133, 173, 157, 158, 159, 160, 161, 246], [362, 382, 381, 380, 374, 373, 390, 249, 263, 466, 388, 387, 386, 385, 384, 398]]) {
      g.beginPath(); eye.forEach((i, n) => { const [x, y] = P(lm[i]); n ? g.lineTo(x, y) : g.moveTo(x, y); }); g.closePath(); g.stroke();
    }
    g.strokeStyle = st.drowsy.yawning ? "#F0B13F" : "rgba(240,177,63,.7)";
    g.beginPath(); [78, 95, 88, 178, 87, 14, 317, 402, 318, 324, 308, 415, 310, 311, 312, 13, 82, 81, 80, 191].forEach((i, n) => { const [x, y] = P(lm[i]); n ? g.lineTo(x, y) : g.moveTo(x, y); });
    g.closePath(); g.stroke();
  }
  if (a.phoneBox) {
    const b = a.phoneBox, [x, y] = P([b.originX, b.originY]);
    g.lineWidth = 3 * dpr; g.strokeStyle = st.phone.active ? "#EE4B57" : "#F0B13F"; g.strokeRect(x, y, b.width * k, b.height * k);
    g.fillStyle = g.strokeStyle; g.font = `600 ${12 * dpr}px system-ui`; g.fillText(`phone ${Math.round((a.phoneScore || 0) * 100)}%`, x, Math.max(14 * dpr, y - 6 * dpr));
  }
}

// ================================================================ lab
function labStart(body) {
  if (session) throw new HttpError("Stop the current session before running a simulation", 409);
  const sc = SCENARIOS.find((x) => x.key === String(body.scenario || ""));
  if (!sc) throw new HttpError("Unknown scenario", 404);
  const speed = body.speed === undefined || body.speed === null || body.speed === "" ? sc.speed : Number(body.speed);
  if (!finite(speed) || speed < 0.5 || speed > 8) throw new HttpError("Speed must be between 0.5x and 8x");
  const c = labStart.canvas || (labStart.canvas = Object.assign(document.createElement("canvas"), { width: 640, height: 480 }));
  const info = begin({ driver: `Lab: ${sc.title}`, live: false, source: `lab:${sc.key}`, kind: "lab", scenario: sc, speed });
  session.labCanvas = c; session.labWall = performance.now(); session.actions = [...sc.actions];
  return info;
}
function labTick(s) {
  const sc = s.scenario, fps = 15;
  const target = Math.min(sc.duration, ((performance.now() - s.labWall) / 1000) * s.speed);
  let steps = 0;
  while (s.simT + 1 / fps <= target && steps < 60) {
    s.simT += 1 / fps; steps++;
    while (s.actions.length && s.simT >= s.actions[0][0]) { s.actions.shift(); s.monitor.acknowledge(s.simT); acknowledgeResponses(s, s.simT, "button"); }
    const spec = scenarioFace(sc, s.simT);
    const phoneOn = sc.phonePhases.some(([a, b]) => s.simT >= a && s.simT < b);
    const a = { face: spec ? { leftEar: spec.ear, rightEar: spec.ear, mar: spec.mar, leftEyeWidth: 40, rightEyeWidth: 40, blinkLeft: null, blinkRight: null } : null,
      pose: spec ? { yaw: spec.yaw, pitch: spec.pitch } : null, phoneRan: s.frames % 3 === 0, phoneScore: phoneOn ? 0.82 : 0, personScore: scenarioPerson(sc, s.simT) ? 0.9 : 0,
      phoneBox: phoneOn ? { originX: 420, originY: 260, width: 90, height: 150 } : null, w: 640, h: 480, landmarks: null };
    drawScenarioFrame(s.labCanvas, spec, phoneOn, s.simT, sc);
    s.luma = 110; s.lastFace = spec ? spec.ear : null;
    step(s, s.simT, a, 0.5, s.labCanvas);
  }
  // finished once no further whole frame fits before the end (float steps never land exactly on it)
  if (target >= sc.duration && s.simT >= sc.duration - 1 / fps - 1e-6) stopSession("video source ended");
}
function labResult(rec) {
  if (!rec || !rec.lab) throw new HttpError("Not a Lab session", 404);
  const sc = SCENARIOS.find((x) => x.key === rec.lab.key);
  if (!sc) throw new HttpError("Unknown scenario", 404);
  const seen = new Set(rec.events.map((e) => e.event_type));
  const checks = Object.entries(sc.expect).map(([type, want]) => ({
    check: `${(LABELS[type] || type).toLowerCase()} ${want ? "detected" : "not raised"}`,
    observed: seen.has(type) ? "detected" : "not detected", passed: seen.has(type) === want }));
  if (sc.expectEmergency !== null && sc.expectEmergency !== undefined) {
    checks.push({ check: sc.expectEmergency ? "emergency countdown started" : "no emergency countdown", observed: rec.lab.countdownSeen ? "countdown started" : "no countdown",
      passed: !!rec.lab.countdownSeen === sc.expectEmergency });
  }
  // Older records have no `completed` flag: treat them as finished.
  const completed = rec.lab.completed !== false;
  return { session_id: rec.id, scenario: scenarioSummary(sc), checks, passed: completed && checks.every((c) => c.passed), completed,
    sim_s: rec.lab.sim_s ?? sc.duration, speed: rec.lab.speed, finished_at: rec.ended_at, responses: summarizeResponses(rec.responses) };
}

// ================================================================ status
let dbState = { healthy: true, error: "" };
function idleStatus() {
  return {
    running: false, session_id: lastFinished, last_finished_session: lastFinished, event_version: eventVersion, server_time: now(),
    risk: { level: "idle", score: 0, safety_score: null, factors: [] }, attention: null, browser_audio: settings.alerts.browser_audio,
    models: modelStatus(), db: dbState, camera: { status: lastEndedReason === "video source ended" ? "ended" : "idle", message: "" },
    calibration: { active: false, progress: 0, message: "", baseline: null }, simulation: null, elapsed_s: 0,
    alerts: { active: [], current: null, alarm_level: null, level: null, intensity: 0, muted: false, muted_for_s: 0, fast_escalation: false, fast_reason: "" },
    face: { present: false, missing_s: 0 }, eyes: null, recovery: null, responses: null, perf: null, rest: null, fatigue_trend: null,
    drowsiness: { eyes_closed: false, closure_duration: 0, window_coverage: 0, perclos: 0, blinks_per_min: 0, long_blinks_in_window: 0, yawns_in_window: 0, yawning: false, fatigue_index: 0 },
    distraction: { pose_reliable: false, yaw: 0, pitch: 0, looking_away: false, deviating: false },
    phone: { active: false, hits: 0, window: settings.phone.window, min_hits: settings.phone.min_hits, score: 0 },
    lighting: { label: "—", enhanced: false, luma: null, contrast: null }, emergency: emergencyStatus(null),
    fps: 0, pose_baseline: "default", profile: null, incidents_captured: 0,
  };
}
function modelStatus() {
  return {
    face: vision ? { available: true, reason: "" } : { available: false, reason: visionError || "loading the face model…" },
    phone: vision && vision.phone && settings.phone.enabled ? { available: true, reason: "" }
      : { available: false, reason: !settings.phone.enabled ? "turned off in Settings" : vision ? "phone model failed to load" : "loading…" },
  };
}
function emergencyStatus(s, st = null) {
  const em = st ? st.emergency : null;
  const loc = location ? { ...location, age_s: round(now() - location.ts, 1) } : null;
  let state = em ? em.state : "idle";
  if (s && s.emergency.dispatching) state = "dispatching";
  return { enabled: settings.emergency.enabled, state, countdown_remaining: em ? round(em.remaining, 1) : 0, countdown_s: settings.emergency.countdown_s,
    live: s ? s.live : true, contacts: contacts().length, reason: s ? s.emergency.reason : "", results: s ? s.emergency.results : [],
    message: s ? s.emergency.message : "", emergency_number: settings.emergency.emergency_number, location: loc, share_location: settings.emergency.share_location, vehicle_results: [] };
}
function liveStatus(s) {
  const st = s.lastStatus;
  if (!st) return { ...idleStatus(), running: true, session_id: s.id, simulation: simInfo(s), elapsed_s: 0, models: modelStatus(), emergency: emergencyStatus(s) };
  const t = s.kind === "lab" ? s.simT : mediaT(s);
  const A = s.monitor.alerts;
  const evOf = (ev) => {
    const db = s.events.get(s.id * 1000 + ev.id);
    return { id: ev.id, db_id: db ? db.id : null, event_type: ev.type, severity: ev.severity, message: LABELS[ev.type], started_at: ev.startWall / 1000,
      duration_s: round(Math.max(0, (ev.active ? t : ev.last) - ev.start), 2), condition_active: ev.active, alarm: ev.sounding, level: ev.level, peak_level: ev.peak,
      evidence: snakeEvidence(ev.evidence) };
  };
  const cur = A.current();
  const e = st.eye, d = st.drowsy, x = st.dist;
  const rel = reliability(s);
  const lat = s.lat.length ? [...s.lat].sort((p, q) => p - q) : [];
  const mem = performance.memory ? performance.memory.usedJSHeapSize / 1e6 : null;
  const lightLabel = s.luma < 40 ? "dark" : s.luma < 85 ? "low" : s.luma > 210 ? "bright" : "good";
  const fatal = st.risk;
  return {
    running: true, session_id: s.id, last_finished_session: lastFinished, event_version: eventVersion, server_time: now(), started_at: s.startedAt,
    source: s.source, source_type: s.live ? "camera" : "file", driver: s.driver, elapsed_s: round(t, 1), frames: s.frames, fps: round(s.fps, 1),
    risk: { level: fatal.level, score: round(fatal.score, 1), safety_score: fatal.safety, factors: fatal.factors.map((f) => ({ ...f, points: round(f.points, 1) })) },
    attention: fatal.safety, browser_audio: settings.alerts.browser_audio, models: modelStatus(), db: dbState,
    camera: { status: "ok", message: "" }, calibration: { ...s.calibration }, simulation: simInfo(s),
    alerts: { active: Object.values(A.open).map(evOf), current: cur ? evOf(cur) : null, alarm_level: st.alarm, level: st.level, intensity: round(st.intensity, 2),
      muted: st.muted, muted_for_s: round(Math.max(0, A.mutedUntil - t), 1), fast_escalation: false, fast_reason: "" },
    face: { present: st.face, missing_s: round(st.missingS, 1), presence: st.presence },
    eyes: e ? { openness: round(e.openness, 3), left_openness: round(e.left, 3), right_openness: round(e.right, 3), closed_threshold: e.closedThreshold,
      open_threshold: e.openThreshold, mode: e.mode, confidence: round(e.confidence, 2), samples: e.samples } : null,
    drowsiness: { eyes_closed: d.eyesClosed, closure_duration: round(d.closureS, 2), window_coverage: round(d.coverage, 3), perclos: round(d.perclos, 4),
      blinks_per_min: round(d.blinksPerMin, 1), long_blinks_in_window: d.longBlinks, yawns_in_window: d.yawns, yawning: d.yawning, fatigue_index: round(d.fatigue, 1),
      blink_count: d.blinkCount, long_blink_count: d.longBlinkCount, yawn_count: d.yawnCount, drowsiness_warning: d.warning, prolonged_closure: d.prolonged },
    distraction: { pose_reliable: x.reliable, yaw: round(x.yaw, 1), pitch: round(x.pitch, 1), looking_away: x.lookingAway, deviating: x.deviating,
      deviation_duration: round(x.deviationS, 2), direction: x.direction },
    phone: { active: st.phone.active, hits: st.phone.hits, window: settings.phone.window, min_hits: settings.phone.min_hits, score: round(st.phone.score, 2) },
    lighting: { label: lightLabel, enhanced: false, luma: round(s.luma, 1), contrast: round(s.contrast, 1) },
    emergency: emergencyStatus(s, st),
    recovery: { ...s.recovery, progress_s: round(s.recovery.progress_s, 1), required_s: s.recovery.required_s },
    responses: summarizeResponses(s.responses),
    perf: { fps: round(s.fps, 1), target_fps: 30, latency_ms: lat.length ? round(lat[lat.length >> 1], 1) : null, latency_p95_ms: lat.length ? round(lat[Math.floor(lat.length * 0.95)], 1) : null,
      cpu_pct: null, cpu_count: navigator.hardwareConcurrency || null, memory: { current_mb: mem ? round(mem, 0) : null, peak_mb: null },
      camera: { status: "ok", failed_reads: 0, reconnects: 0 }, stages_ms: Object.fromEntries(Object.entries(s.stages).map(([k, v]) => [k, round(v, 2)])),
      reliability: rel, degraded: rel.score < 45 && s.frames > 60 },
    rest: { tier: s.rest.tier, announce: s.rest.announce, headline: s.rest.headline || "", advice: s.rest.advice || "", reasons: s.rest.reasons || [], drive_min: s.rest.drive_min || 0 },
    fatigue_trend: settings.prediction.enabled ? s.trend.state : null,
    pose_baseline: s.poseBaseline === "default" && s.monitor.looking.baseline ? "learned" : s.poseBaseline, profile: s.profile, incidents_captured: s.snapshots.length,
  };
}
const simInfo = (s) => (s.kind === "lab" ? { key: s.scenario.key, title: s.scenario.title, progress: round(Math.min(1, s.simT / s.scenario.duration), 3), speed: s.speed, duration_s: s.scenario.duration } : null);

// ================================================================ subscribers
const subs = new Set();
let lastPush = 0, pushTimer = null;
function push(force = false) {
  const t = performance.now();
  if (!force && t - lastPush < 100) return;
  lastPush = t;
  const status = session ? liveStatus(session) : idleStatus();
  if (session) session.rest.announce = false;
  for (const fn of subs) { try { fn(status); } catch (e) { console.error(e); } }
}

// ================================================================ router
function body(opts) {
  if (opts.body instanceof FormData) return opts.body;
  if (typeof opts.body !== "string" || !opts.body) return {};
  try { const v = JSON.parse(opts.body); return v && typeof v === "object" && !Array.isArray(v) ? v : {}; } catch { return {}; }
}
const sessionsList = async () => (await db.allSessions()).sort((a, b) => b.started_at - a.started_at);
const savingRecords = new Map();     // finished sessions whose database write is still in progress
async function getSession(id) {
  const r = savingRecords.get(Number(id)) || await db.getSession(Number(id));
  if (!r) throw new HttpError("Session not found", 404);
  return r;
}

const routes = [
  ["GET", /^\/api\/status$/, () => (session ? liveStatus(session) : idleStatus())],
  ["GET", /^\/api\/health$/, () => ({ ok: true, models: modelStatus(), db: dbState, running: !!session })],
  ["POST", /^\/api\/session\/start$/, (m, b) => startSession(b).then((r) => ({ ok: true, ...r }))],
  ["POST", /^\/api\/session\/stop$/, () => stopSession().then((r) => ({ ok: true, ...r }))],
  ["POST", /^\/api\/upload$/, (m, b) => {
    const f = b instanceof FormData ? b.get("video") : null;
    if (!f || typeof f === "string" || !f.size) throw new HttpError("No video file received");
    if (f.size > 2 * 1024 ** 3) throw new HttpError("File too large (max 2 GB)", 413);
    if (!/\.(mp4|mov|webm|m4v|mkv|ogv|avi)$/i.test(f.name) && !String(f.type).startsWith("video/")) throw new HttpError("Choose a video file (MP4, WebM, MOV…)");
    const key = `upload:${uploads.size + 1}`; uploads.set(key, f);
    return { ok: true, source: key, filename: f.name };
  }],
  ["POST", /^\/api\/calibrate$/, () => {
    if (!session) throw new HttpError("Start a session first", 409);
    if (session.kind === "lab") throw new HttpError("Calibration is not available in a simulation", 409);
    session.monitor.startCalibration(mediaT(session), 4); session.calibration = { ...session.calibration, active: true, progress: 0, message: "" };
    return { ok: true };
  }],
  ["POST", /^\/api\/calibrate\/clear$/, () => { if (session) { session.monitor.eyes.calibrated = null; session.calibration.baseline = null; } return { ok: true }; }],
  ["POST", /^\/api\/alarm\/ack$/, () => { if (session) { const t = mediaT(session); session.monitor.acknowledge(t); acknowledgeResponses(session, t, "button"); } return { ok: true }; }],
  ["GET", /^\/api\/events$/, async (m, b, q) => {
    const sid = Number(q.get("session_id")), limit = clamp(Number(q.get("limit")) || 50, 1, 1000);
    let evs = [];
    if (session && (!sid || sid === session.id)) evs = [...session.events.values()];
    else if (sid) { const r = await db.getSession(sid); evs = r ? r.events : []; }
    return evs.sort((a, c) => c.started_at - a.started_at).slice(0, limit);
  }],
  ["GET", /^\/api\/sessions$/, async () => (await sessionsList()).map(({ events, timeline, snapshots, responses, recoveries, clips, ...r }) => r)],
  ["GET", /^\/api\/sessions\/(\d+)$/, async (m) => { const r = await getSession(m[1]); return { session: r, events: r.events }; }],
  ["DELETE", /^\/api\/sessions\/(\d+)$/, async (m) => { await getSession(m[1]); await db.deleteSession(Number(m[1])); return { ok: true }; }],
  ["GET", /^\/api\/sessions\/(\d+)\/review$/, async (m) => review(await getSession(m[1]))],
  ["GET", /^\/api\/sessions\/(\d+)\/blackbox$/, async (m) => blackbox(await getSession(m[1]))],
  ["GET", /^\/api\/lab\/scenarios$/, () => SCENARIOS.map(scenarioSummary)],
  ["POST", /^\/api\/lab\/run$/, (m, b) => ({ ok: true, ...labStart(b) })],
  ["GET", /^\/api\/lab\/result\/(\d+)$/, async (m) => labResult(await getSession(m[1]))],
  ["GET", /^\/api\/analytics$/, async (m, b, q) => computeAnalytics(await sessionsList(), q.get("driver") || "", Number(q.get("days")) || 0)],
  ["GET", /^\/api\/privacy$/, () => privacyOverview()],
  ["POST", /^\/api\/privacy\/apply-retention$/, async () => ({ ok: true, deleted: await applyRetention() })],
  ["POST", /^\/api\/privacy\/delete-simulated$/, async () => {
    const lab = (await sessionsList()).filter((r) => r.simulated);
    for (const r of lab) await db.deleteSession(r.id);
    return { ok: true, deleted: lab.length };
  }],
  ["POST", /^\/api\/privacy\/delete-all$/, async (m, b) => {
    if (b.confirm !== "DELETE") throw new HttpError("Type DELETE to confirm");
    if (session) throw new HttpError("Stop the session first", 409);
    const out = {};
    if (b.sessions) { const all = await sessionsList(); for (const r of all) await db.deleteSession(r.id); out.sessions = all.length; ls.set(logKey, []); }
    if (b.profiles) { out.profiles = Object.keys(profiles()).length; ls.set(profilesKey, {}); }
    if (b.contacts) { out.contacts = contacts().length; ls.set(contactsKey, []); }
    if (b.uploads) { out.uploads = uploads.size; uploads.clear(); }
    return { ok: true, deleted: out };
  }],
  ["GET", /^\/api\/profiles$/, () => Object.entries(profiles()).map(([key, p]) => ({ key, ...p })).sort((a, b) => (b.updated || 0) - (a.updated || 0))],
  ["DELETE", /^\/api\/profiles\/(.+)$/, (m) => {
    const all = profiles(), key = decodeURIComponent(m[1]);
    if (!all[key]) throw new HttpError("Profile not found", 404);
    delete all[key]; ls.set(profilesKey, all); return { ok: true };
  }],
  ["GET", /^\/api\/emergency$/, () => ({ status: emergencyStatus(session, session && session.lastStatus), channels: channels(),
    vehicle: { adapter: "none", capabilities: Object.fromEntries(["hazard_lights", "controlled_slowdown", "vehicle_speed"].map((k) => [k, { available: false, reason: "No vehicle connection in the web version" }])) },
    log: [...ls.get(logKey, [])].reverse().slice(0, 30) })],
  ["GET", /^\/api\/emergency\/contacts$/, () => contacts()],
  ["POST", /^\/api\/emergency\/contacts$/, (m, b) => {
    const all = contacts();
    if (all.length >= 10) throw new HttpError("At most 10 contacts");
    const c = { ...validContact(b), id: Math.random().toString(16).slice(2, 12) };
    ls.set(contactsKey, [...all, c]); return { ok: true, contact: c };
  }],
  ["PUT", /^\/api\/emergency\/contacts\/([^/]+)$/, (m, b) => {
    const all = contacts(), i = all.findIndex((c) => c.id === decodeURIComponent(m[1]));
    if (i < 0) throw new HttpError("Contact not found", 404);
    all[i] = { ...validContact(b), id: all[i].id }; ls.set(contactsKey, all); return { ok: true, contact: all[i] };
  }],
  ["DELETE", /^\/api\/emergency\/contacts\/([^/]+)$/, (m) => {
    const all = contacts(), id = decodeURIComponent(m[1]);
    if (!all.some((c) => c.id === id)) throw new HttpError("Contact not found", 404);
    ls.set(contactsKey, all.filter((c) => c.id !== id)); return { ok: true };
  }],
  ["POST", /^\/api\/emergency\/cancel$/, (m, b) => {
    if (session) {
      const t = mediaT(session), wasCountdown = session.monitor.emergency.state === "countdown";
      session.monitor.acknowledge(t); acknowledgeResponses(session, t, b.via === "voice" ? "voice" : "button");
      if (wasCountdown) elog("cancelled", "", "", null, b.via === "voice" ? "driver answered by voice" : "driver pressed I'm OK");
      push(true);
    }
    return { ok: true };
  }],
  ["POST", /^\/api\/emergency\/sos$/, async () => {
    elog("sos", "", "", null, "manual SOS");
    if (session) { session.monitor.emergency.sos(session.kind === "lab" ? session.simT : mediaT(session)); session.emergency.reason = "the driver pressed the SOS button"; }
    const results = await dispatch("notify", "the driver pressed the SOS button");
    return { ok: true, results };
  }],
  ["POST", /^\/api\/emergency\/all-clear$/, async () => {
    const s = session, wasSent = s && s.emergency.results.some((r) => r.ok);
    if (s) { s.monitor.emergency.allClear(); s.emergency.results = []; s.emergency.message = ""; }
    if (wasSent || !s) await sendAll("all_clear", "");
    push(true); return { ok: true };
  }],
  ["POST", /^\/api\/emergency\/test$/, async () => ({ ok: true, results: await sendAll("test", "") })],
  ["GET", /^\/api\/rest\/nearby$/, () => {
    const loc = location;
    const q = (term) => loc ? `https://www.google.com/maps/search/${encodeURIComponent(term)}/@${loc.lat.toFixed(3)},${loc.lon.toFixed(3)},14z` : `https://www.google.com/maps/search/${encodeURIComponent(term)}`;
    return { ok: false, error: "Nearby search is part of the desktop app", places: [],
      links: [{ label: "Rest areas", url: q("rest area") }, { label: "Fuel stations", url: q("fuel station") }, { label: "Cafes", url: q("cafe") }] };
  }],
  ["POST", /^\/api\/location$/, (m, b) => {
    const lat = Number(b.lat), lon = Number(b.lon);
    if (!finite(lat) || !finite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) throw new HttpError("Invalid position");
    const sp = Number(b.speed);
    location = { lat, lon, accuracy: finite(Number(b.accuracy)) ? Number(b.accuracy) : null, speed_kmh: finite(sp) && sp >= 0 ? round(sp * 3.6, 1) : null, ts: now() };
    return { ok: true };
  }],
  ["GET", /^\/api\/settings$/, () => structuredClone(settings)],
  ["PUT", /^\/api\/settings$/, (m, b) => {
    if (!b || typeof b !== "object") throw new HttpError("Expected a JSON object");
    const next = structuredClone(settings);
    for (const [sec, vals] of Object.entries(b)) {
      if (!next[sec]) throw new HttpError(`Unknown config section '${String(sec).slice(0, 40)}'`);
      if (!vals || typeof vals !== "object" || Array.isArray(vals)) throw new HttpError(`Section '${sec}' must be an object`);
      for (const [k, v] of Object.entries(vals)) {
        if (!(k in next[sec])) throw new HttpError(`Unknown setting '${sec}.${String(k).slice(0, 40)}'`);
        next[sec][k] = coerce(v, DEFAULTS[sec][k], `${sec}.${k}`);
      }
    }
    settings = next; applySettings(settings); ls.set("aperta.settings", settings);
    return { ok: true, applied: b };
  }],
  ["POST", /^\/api\/models\/reload$/, async () => { if (session) throw new HttpError("Stop the session before reloading models", 409); vision = null; visionLoading = null; await loadVision(); return { ok: true, models: modelStatus() }; }],
];

function channels() {
  const cs = contacts();
  const n = (f) => cs.filter((c) => c[f]).length;
  return [
    { channel: "ntfy", configured: true, contacts: n("ntfy_topic"), status: "ready" },
    { channel: "email", configured: false, contacts: n("email"), status: "desktop app only (needs an email server)" },
    { channel: "sms", configured: false, contacts: n("phone"), status: "desktop app only (paid SMS service)" },
    { channel: "telegram", configured: false, contacts: n("telegram_chat_id"), status: "desktop app only (needs a bot token)" },
  ];
}

async function privacyOverview() {
  const all = await sessionsList();
  const bytes = new Blob([JSON.stringify(all)]).size;
  const media = all.reduce((x, r) => x + r.snapshots.reduce((y, sn) => y + (sn.url ? sn.url.length * 0.75 : 0), 0)
    + (r.clips || []).reduce((y, c) => y + c.urls.reduce((z, u) => z + u.length * 0.75, 0), 0), 0);
  return {
    local_only: true, host: "this browser", retention_days: settings.privacy.retention_days,
    counts: { sessions: all.filter((r) => !r.simulated).length, simulated_sessions: all.filter((r) => r.simulated).length, incidents: all.reduce((x, r) => x + r.events.length, 0),
      snapshots: all.reduce((x, r) => x + r.snapshots.length, 0), clips: all.reduce((x, r) => x + (r.clips || []).length, 0), measurements: all.reduce((x, r) => x + r.timeline.length, 0),
      profiles: Object.keys(profiles()).length, contacts: contacts().length },
    bytes: { database: Math.round(bytes - media), media: Math.round(media), uploads: [...uploads.values()].reduce((x, f) => x + f.size, 0) },
    capture: { snapshots: settings.incidents.capture_snapshots, clips: settings.incidents.capture_snapshots, raw_frames: false },
    leaves_computer: ["Emergency and test alerts to your own contacts' ntfy topics (with location only if you share it)",
      "Hands-free replies (if turned on): audio processed by your browser's speech service",
      "Nothing else: video, images and measurements stay in this browser"],
  };
}
async function applyRetention() {
  const days = settings.privacy.retention_days;
  if (!days) return 0;
  const cutoff = now() - days * 86400;
  const old = (await sessionsList()).filter((r) => r.started_at < cutoff);
  for (const r of old) await db.deleteSession(r.id);
  return old.length;
}

function review(rec) {
  const analysis = analyseSession(rec);
  const tl = rec.timeline;
  const avg = (k) => { const v = tl.map((p) => p[k]).filter(finite); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null; };
  const metrics = { samples: tl.length, avg_attention: avg("attention"), avg_perclos: avg("perclos"), avg_openness: avg("openness"), avg_fps: avg("fps"),
    avg_latency_ms: avg("latency_ms"), avg_brightness: avg("brightness"), avg_reliability: avg("reliability"),
    face_visible_ratio: tl.length ? tl.filter((p) => p.face_present).length / tl.length : null, max_fatigue: tl.length ? Math.max(...tl.map((p) => p.fatigue_index || 0)) : null,
    min_attention: tl.length ? Math.min(...tl.map((p) => p.attention ?? 100)) : null };
  const { events, timeline, snapshots, responses, recoveries, clips, ...session } = rec;
  return {
    summary: { session, duration_s: rec.duration_s, metrics, total_events: events.length, snapshot_count: snapshots.length,
      events_by_type: Object.entries(analysis.by_type).map(([event_type, count]) => ({ event_type, count })) },
    events, timeline, snapshots, responses: responses.map(({ startT, endT, followT, ...r }) => r), recoveries, analysis,
  };
}

function blackbox(rec) {
  const items = [{ t: rec.started_at, kind: "session", title: "Session started", detail: rec.driver_label }];
  for (const e of rec.events) {
    const sn = rec.snapshots.find((x) => x.event_id === e.id);
    const clip = (rec.clips || []).find((x) => x.event_id === e.id);
    items.push({ t: e.started_at, kind: "incident", title: LABELS[e.event_type] || e.event_type, severity: e.risk_level, event_type: e.event_type,
      evidence: e.evidence, duration_s: e.duration_s, snapshot_url: sn ? sn.url : null, snapshot_id: sn ? sn.id : null, clip_id: clip ? clip.id : null });
    if (e.peak_level === "emergency") items.push({ t: e.started_at + Math.min(e.duration_s, settings.alerts.emergency_closure_s), kind: "emergency", title: "Emergency level reached", detail: "\"Are you OK?\" countdown" });
    if (e.ended_at) items.push({ t: e.ended_at, kind: "cleared", title: `${LABELS[e.event_type] || e.event_type} cleared`, detail: `after ${Math.round(e.duration_s * 10) / 10} s` });
  }
  for (const r of rec.responses) {
    if (r.response_s !== null && r.outcome !== "unresolved") items.push({ t: r.started_at + r.response_s, kind: "response", title: r.outcome.startsWith("acknowledged") ? "Driver responded" : "Driver corrected", detail: `${r.response_s} s after the alert` });
    if (r.ignored) items.push({ t: r.started_at + 10, kind: "ignored", title: "Alert ignored for 10 s", detail: LABELS[r.event_type] || r.event_type, ignored: 1 });
  }
  for (const r of rec.recoveries) items.push({ t: rec.started_at + r.start + r.duration_s, kind: "recovered", title: "Back to normal", detail: `recovery took ${r.duration_s} s` });
  items.push({ t: rec.ended_at, kind: "session", title: "Session ended", detail: rec.notes });
  return { timeline: items.sort((a, b) => a.t - b.t), clips: rec.clips || [] };
}

// ----- downloads (links in the dashboard point at /api/... paths)
const csvCell = (v) => { const s = v === null || v === undefined ? "" : String(v); return /[",\n]/.test(s) || /^[=+\-@]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
const csv = (rows) => rows.map((r) => r.map(csvCell).join(",")).join("\n");
const iso = (ts) => (ts ? new Date(ts * 1000).toISOString() : "");
function metricsCsv(rec) {
  const keys = ["attention", "risk_score", "openness", "fatigue_index", "perclos", "yaw", "pitch", "face_present", "eyes_closed", "alert_level", "brightness", "fps", "latency_ms", "reliability"];
  return csv([["timestamp", "unix_ts", ...keys], ...rec.timeline.map((p) => [iso(p.ts), p.ts, ...keys.map((k) => p[k])])]);
}
function eventsCsv(evs) {
  return csv([["id", "session_id", "event_type", "started_at", "ended_at", "duration_s", "severity", "peak_level", "risk_score", "risk_level", "evidence"],
    ...evs.map((e) => [e.id, e.session_id, e.event_type, iso(e.started_at), iso(e.ended_at), e.duration_s, e.severity, e.peak_level, e.risk_score, e.risk_level, JSON.stringify(e.evidence)])]);
}
async function download(path) {
  const u = new URL(path, location_origin());
  const q = u.searchParams;
  let m;
  const save = (name, data, type) => { const a = document.createElement("a"); a.href = URL.createObjectURL(data instanceof Blob ? data : new Blob([data], { type })); a.download = name; document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 4000); };
  if ((m = u.pathname.match(/^\/api\/sessions\/(\d+)\/report\.pdf$/))) {
    // A real PDF file, built in the browser: "Download" saves it, "Open" shows it in the browser's PDF viewer.
    const rec = await getSession(m[1]);
    const pdf = buildReportPdf(review(rec), LABELS), name = `aperta_report_session_${rec.id}.pdf`;
    if (q.get("inline")) {
      const url = URL.createObjectURL(pdf);
      if (window.open(url, "_blank")) { setTimeout(() => URL.revokeObjectURL(url), 120000); return; }
      URL.revokeObjectURL(url);                          // pop-up blocked: download instead
    }
    return save(name, pdf);
  }
  if ((m = u.pathname.match(/^\/api\/export\/session\/(\d+)\.json$/))) { const rec = await getSession(m[1]); return save(`session_${rec.id}.json`, JSON.stringify(rec, null, 2), "application/json"); }
  if (u.pathname === "/api/export/events.csv") {
    const sid = Number(q.get("session_id"));
    const evs = sid ? (await getSession(sid)).events : (await sessionsList()).flatMap((r) => r.events);
    return save(sid ? `session_${sid}_incidents.csv` : "incidents.csv", eventsCsv(evs), "text/csv");
  }
  if (u.pathname === "/api/export/metrics.csv") { const rec = await getSession(q.get("session_id")); return save(`session_${rec.id}_measurements.csv`, metricsCsv(rec), "text/csv"); }
  if (u.pathname === "/api/export/dataset.zip") {
    const sid = Number(q.get("session_id"));
    const recs = sid ? [await getSession(sid)] : (await sessionsList()).filter((r) => !r.simulated);
    const files = [{ name: "README.md", data: "# Aperta dataset export\n\nOne folder per session: metrics.csv (1 sample/s), events.csv, session.json, snapshots/*.jpg.\nExported from the Aperta web app; all data was recorded in this browser.\n" },
      { name: "sessions.csv", data: csv([["id", "driver", "started_at", "duration_s", "risk_score", "risk_level", "incidents", "simulated"], ...recs.map((r) => [r.id, r.driver_label, iso(r.started_at), r.duration_s, r.risk_score, r.risk_level, r.event_count, r.simulated])]) }];
    for (const r of recs) {
      const base = `sessions/session_${r.id}`;
      files.push({ name: `${base}/metrics.csv`, data: metricsCsv(r) }, { name: `${base}/events.csv`, data: eventsCsv(r.events) },
        { name: `${base}/session.json`, data: JSON.stringify({ ...r, snapshots: r.snapshots.map(({ url, ...x }) => x), clips: (r.clips || []).map(({ urls, ...x }) => x) }, null, 2) });
      for (const sn of r.snapshots) if (sn.url && sn.url.startsWith("data:image/jpeg;base64,")) files.push({ name: `${base}/snapshots/${sn.id}_${sn.kind}.jpg`, data: Uint8Array.from(atob(sn.url.split(",")[1]), (ch) => ch.charCodeAt(0)) });
    }
    return save(sid ? `aperta_session_${sid}_dataset.zip` : "aperta_dataset.zip", zipFiles(files), "application/zip");
  }
  if (u.pathname === "/api/analytics.csv") {
    const d = computeAnalytics(await sessionsList(), q.get("driver") || "", Number(q.get("days")) || 0);
    return save("aperta_insights.csv", csv([["session_id", "driver", "started_at", "duration_min", "risk_score", "incidents", "microsleeps", "alerts", "ignored", "median_response_s", "avg_alertness", "avg_perclos"],
      ...d.sessions.map((s) => [s.session_id, s.driver, iso(s.started_at), s.duration_min, s.risk_score, s.incidents, s.microsleeps, s.alerts, s.ignored, s.median_response_s, s.avg_alertness, s.avg_perclos])]), "text/csv");
  }
  throw new HttpError("Not found", 404);
}
const location_origin = () => window.location.origin;

document.addEventListener("click", (e) => {
  const a = e.target.closest && e.target.closest("a[href^='/api/']");
  if (!a) return;
  e.preventDefault();
  download(a.getAttribute("href")).catch((err) => { const t = document.getElementById("toast"); if (t) { t.textContent = err.message; t.hidden = false; setTimeout(() => (t.hidden = true), 4000); } });
});

// ================================================================ public API
window.ApertaBackend = {
  async request(path, opts = {}) {
    const method = String(opts.method || "GET").toUpperCase();
    const u = new URL(path, location_origin());
    for (const [m, re, fn] of routes) {
      if (m !== method) continue;
      const match = u.pathname.match(re);
      if (!match) continue;
      try { return await fn(match, body(opts), u.searchParams); }
      catch (e) { if (e instanceof HttpError) throw e; console.error(e); throw new Error(e.message || "Something went wrong"); }
    }
    throw new HttpError(`Not found: ${u.pathname}`, 404);
  },
  subscribe(fn, onState = () => {}) {
    subs.add(fn);
    onState("ok", "Running in your browser");
    fn(session ? liveStatus(session) : idleStatus());
    if (!pushTimer) pushTimer = setInterval(() => { if (!session) push(true); }, 1000);
    return () => subs.delete(fn);
  },
};

// start downloading the models in the background so the first session starts fast
loadVision().catch(() => {});
// stop cleanly if the tab is closed mid-session (the session is still saved)
window.addEventListener("pagehide", () => { if (session) stopSession("page closed").catch(() => {}); });
db.open().catch((e) => { dbState = { healthy: false, error: `browser storage unavailable (${e.message || e})` }; });
