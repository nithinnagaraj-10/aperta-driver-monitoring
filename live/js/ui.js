/* Aperta dashboard — vanilla JS, no build step, works offline.
   Live data arrives as Server-Sent Events from /api/stream; the video is an
   MJPEG stream in an <img>. Alarms are synthesised with the Web Audio API,
   spoken prompts use the Speech Synthesis API. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

const EVENT_LABELS = {
  PROLONGED_EYE_CLOSURE: "Eyes closed too long",
  DROWSINESS_WARNING: "Fatigue signs",
  FATIGUE_PREDICTED: "Fatigue building up",
  LOOKING_AWAY: "Look at the road",
  PHONE_DETECTED: "Phone in view",
  FACE_NOT_VISIBLE: "Driver not detected",
  CAMERA_UNAVAILABLE: "Camera unavailable",
};
const ADVICE = {
  PROLONGED_EYE_CLOSURE: "Open your eyes and pull over somewhere safe to rest.",
  DROWSINESS_WARNING: "You're showing signs of fatigue. Plan a break soon.",
  FATIGUE_PREDICTED: "Your blinking is drifting from your normal pattern. Plan a break in the next few minutes.",
  LOOKING_AWAY: "Concentrate on driving and don't get distracted. Drive safe.",
  PHONE_DETECTED: "Put the phone away while driving.",
  FACE_NOT_VISIBLE: "No one is in view. Sit in the driver's seat facing the camera.",
  CAMERA_UNAVAILABLE: "Monitoring paused while the camera reconnects.",
};
/* Spoken prompts: short, varied wording (the same sentence over and over is
   quickly tuned out), and never the same message twice within VOICE_GAP_MS. */
const SPOKEN = {
  advisory: { DROWSINESS_WARNING: ["You seem tired. Consider a break soon.", "Signs of fatigue. Plan a stop."],
              FATIGUE_PREDICTED: ["Fatigue is building up. Plan a break soon.", "Your alertness is dropping. Find a place to rest."] },
  warning: { LOOKING_AWAY: ["Look at the road, please.", "Concentrate on driving.", "Don't get distracted. Drive safe."],
             PHONE_DETECTED: ["Please put the phone down.", "Phone away while driving."],
             FACE_NOT_VISIBLE: ["Driver not detected.", "I can't detect the driver. Please sit in view of the camera."],
             DROWSINESS_WARNING: ["Strong signs of fatigue. Please take a break.", "You are getting drowsy. Stop and rest soon."] },
  critical: { PROLONGED_EYE_CLOSURE: ["Wake up! Open your eyes.", "Eyes open! Now!"],
              LOOKING_AWAY: ["Look at the road now!", "Eyes on the road, now!"],
              PHONE_DETECTED: ["Phone down now!"], FACE_NOT_VISIBLE: ["Driver not detected. Please respond!"] },
  emergency: { "*": ["Emergency. Are you OK? Press the button, or say I'm OK."] },
  rest: { suggest: ["You might want to plan a break in the next half hour."],
          recommend: ["Time for a break. Find a safe place to stop within fifteen minutes."],
          urgent: ["Please stop as soon as it is safe and rest."] },
  info: { RECOVERED: ["Good. You're back to normal. Keep it steady.", "Well done, alertness is back to normal."] },
};
const VOICE_GAP_MS = 60000;
const LAMP_FOR = {
  PROLONGED_EYE_CLOSURE: "lamp-closure", DROWSINESS_WARNING: "lamp-fatigue", FATIGUE_PREDICTED: "lamp-fatigue", LOOKING_AWAY: "lamp-away",
  PHONE_DETECTED: "lamp-phone", FACE_NOT_VISIBLE: "lamp-face", CAMERA_UNAVAILABLE: "lamp-camera",
};
const RISK_WORDS = {
  idle: ["Ready", "Start a drive to begin"],
  safe: ["Alert", "Driver attentive, all clear"],
  caution: ["Caution", "Early signs detected"],
  warning: ["Warning", "Attention needed"],
  danger: ["Danger", "Respond now"],
  emergency: ["Emergency", "Driver not responding"],
};

const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* storage unavailable */ } },
};

// Web version: the "server" runs inside this page (js/backend.js), so requests
// go to it directly instead of over HTTP. Responses have the same shape.
async function api(path, opts = {}) {
  return window.ApertaBackend.request(path, opts);
}
const postJSON = (path, data = {}, method = "POST") =>
  api(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = {
  n: (v, d = 2) => (v === null || v === undefined || Number.isNaN(v) ? "—" : Number(v).toFixed(d)),
  pct: (v, d = 1) => (v === null || v === undefined ? "—" : `${(v * 100).toFixed(d)}%`),
  dur(s) {
    if (s === null || s === undefined) return "—";
    if (s < 60) return `${s.toFixed(1)} s`;
    const m = Math.floor(s / 60), r = Math.round(s % 60);
    return m < 60 ? `${m} min ${r} s` : `${Math.floor(m / 60)} h ${m % 60} min`;
  },
  clock(s) { s = Math.max(0, Math.floor(s)); const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
    return (h ? `${h}:${String(m).padStart(2, "0")}` : `${m}`) + `:${String(r).padStart(2, "0")}`; },
  time: (ts) => (ts ? new Date(ts * 1000).toLocaleTimeString() : "—"),
  date: (ts) => (ts ? new Date(ts * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "—"),
};

function toast(msg, ms = 3200) {
  const t = $("#toast"); t.textContent = msg; t.hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => (t.hidden = true), ms);
}

/* ================================================================ tabs */
$$("[data-tab]").forEach((b) => b.addEventListener("click", (e) => { e.preventDefault(); showTab(b.dataset.tab); }));
function showTab(name) {
  // Safety net, Review and Settings keep their heading and left column fixed on desktop.
  document.documentElement.classList.toggle("fixed-page", ["safety", "review", "settings"].includes(name) && innerWidth > 1000);
  window.scrollTo(0, 0);
  $$(".rail [data-tab]").forEach((b) => (b.dataset.tab === name ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current")));
  window.scrollTo({ top: 0 });
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === `tab-${name}`));
  if (name === "review") loadSessions();
  if (name === "settings") loadSettings();
  if (name === "safety") loadSafety();
  if (name === "lab") loadLab();
  if (name === "insights") loadInsights();
  if (name === "drive") requestAnimationFrame(drawTrace);
}

/* =============================================================== audio
   Five distinct patterns. Loudness follows the server's `intensity` ramp so the
   first second is noticeable but not startling, and it grows if ignored. */
const alarm = {
  ctx: null, master: null, level: null, timer: null, siren: null, intensity: 0.5,
  enabled: store.get("sound", true), voice: true, lastSpoken: "",
  unlock() {
    if (!this.ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      this.ctx = new AC();
      const comp = this.ctx.createDynamicsCompressor();
      this.master = this.ctx.createGain();
      this.master.connect(comp).connect(this.ctx.destination);
    }
    if (this.ctx.state === "suspended") this.ctx.resume();
  },
  tone(freq, start, len, gain, type = "sine", to = null) {
    const c = this.ctx, o = c.createOscillator(), g = c.createGain();
    o.type = type; o.frequency.setValueAtTime(freq, start);
    if (to) o.frequency.exponentialRampToValueAtTime(to, start + len);
    g.gain.setValueAtTime(0.0001, start);
    g.gain.exponentialRampToValueAtTime(gain, start + 0.015);
    g.gain.setValueAtTime(gain, start + Math.max(0.02, len - 0.04));
    g.gain.exponentialRampToValueAtTime(0.0001, start + len);
    o.connect(g).connect(this.master); o.start(start); o.stop(start + len + 0.05);
  },
  pattern() {
    if (!this.ctx || !this.enabled) return;
    const t = this.ctx.currentTime + 0.02, k = 0.35 + 0.65 * this.intensity;
    this.master.gain.setTargetAtTime(k, this.ctx.currentTime, 0.05);
    switch (this.level) {
      case "advisory": this.tone(660, t, 0.35, 0.12); this.tone(880, t + 0.22, 0.5, 0.1); break;      // soft chime
      case "system": this.tone(392, t, 0.25, 0.1); this.tone(330, t + 0.3, 0.35, 0.1); break;
      case "warning": this.tone(784, t, 0.18, 0.18, "triangle"); this.tone(988, t + 0.22, 0.18, 0.18, "triangle"); break;
      case "critical": for (let i = 0; i < 3; i++) this.tone(1480, t + i * 0.11, 0.07, 0.24, "square"); break;
      default: break;
    }
  },
  startSiren() {
    if (!this.ctx || this.siren) return;
    const c = this.ctx, o = c.createOscillator(), lfo = c.createOscillator(), lg = c.createGain(), g = c.createGain();
    o.type = "sawtooth"; o.frequency.value = 1000;
    lfo.frequency.value = 1.6; lg.gain.value = 420; lfo.connect(lg).connect(o.frequency);
    g.gain.value = this.enabled ? 0.2 : 0;
    o.connect(g).connect(this.master); o.start(); lfo.start();
    this.master.gain.setTargetAtTime(1, c.currentTime, 0.05);
    this.siren = { o, lfo, g };
  },
  stopSiren() { if (this.siren) { try { this.siren.o.stop(); this.siren.lfo.stop(); } catch { /* already stopped */ } this.siren = null; } },
  set(level, intensity = 0.5) {
    this.intensity = intensity;
    if (this.siren) this.siren.g.gain.value = this.enabled ? 0.2 : 0;
    if (level === this.level) return;
    this.level = level;
    clearInterval(this.timer); this.timer = null; this.stopSiren();
    if (!level) return;
    if (level === "emergency") { this.startSiren(); return; }
    const every = { critical: 420, warning: 1300, system: 4000, advisory: 7000 }[level] || 1500;
    this.pattern();
    this.timer = setInterval(() => this.pattern(), every);
  },
  said: {}, variant: {},
  say(level, type, ctx = null) {
    if (!this.voice || !this.enabled || !("speechSynthesis" in window)) return;
    const options = (SPOKEN[level] || {})[type] || (SPOKEN[level] || {})["*"];
    const key = `${level}:${type}`, now = Date.now();
    if (!options || key === this.lastSpoken) return;
    // urgent levels may repeat; calmer ones respect the gap to avoid nagging
    if (!["critical", "emergency"].includes(level) && now - (this.said[key] || 0) < VOICE_GAP_MS) return;
    this.lastSpoken = key; this.said[key] = now;
    const i = this.variant[key] = ((this.variant[key] ?? -1) + 1) % options.length;
    let text = options[i];
    // context: long drives make fatigue prompts more specific
    if (ctx && ctx.elapsed_s >= 2700 && ["DROWSINESS_WARNING", "FATIGUE_PREDICTED"].includes(type))
      text = `You've been driving for ${Math.round(ctx.elapsed_s / 60)} minutes. ${text}`;
    const u = new SpeechSynthesisUtterance(text);
    u.rate = level === "critical" || level === "emergency" ? 1.15 : 1; u.volume = 1;
    u.onstart = () => listener.pause(); u.onend = () => listener.resume();   // don't hear ourselves
    speechSynthesis.cancel(); speechSynthesis.speak(u);
  },
};
/* Hands-free replies (opt-in). Listens ONLY while an alarm or the emergency
   countdown is active, pauses while the app is speaking, and understands a
   handful of phrases. Browser speech recognition may be processed by the
   browser vendor's online service - the Safety net tab says so. */
const OK_RE = /\b(i'?m|i am)\s+(ok|okay|fine|awake|alert|good|here)\b|^\s*(ok|okay|cancel|yes|awake)\s*$/i;
const HELP_RE = /\b(help|send help|emergency|call for help)\b/i;
const listener = {
  SR: window.SpeechRecognition || window.webkitSpeechRecognition,
  enabled: store.get("voiceReplies", false), rec: null, want: false, paused: false, countdown: false, heard: "", error: "",
  get supported() { return !!this.SR; },
  update(want, countdown) {
    this.countdown = countdown;
    want = want && this.enabled && this.supported;
    if (want === this.want) return;
    this.want = want;
    want ? this.start() : this.stop();
    renderListen();
  },
  start() {
    if (this.rec || this.paused || !this.want) return;
    try {
      const r = new this.SR();
      r.lang = navigator.language || "en-US"; r.continuous = true; r.interimResults = false;
      r.onresult = (e) => {
        const text = e.results[e.results.length - 1][0].transcript.trim();
        this.heard = text; renderListen();
        if (OK_RE.test(text)) { imOk("voice"); toast(`Heard “${text}”. Alarm cancelled.`); }
        else if (this.countdown && HELP_RE.test(text)) { postJSON("/api/emergency/sos").catch(() => {}); toast("Heard a request for help. Alerting your contacts."); }
      };
      r.onerror = (e) => { if (e.error === "not-allowed" || e.error === "service-not-allowed") { this.error = "Microphone permission denied"; this.enabled = false; store.set("voiceReplies", false); renderListen(); } };
      r.onend = () => { this.rec = null; if (this.want && !this.paused) setTimeout(() => this.start(), 300); };
      r.start(); this.rec = r;
    } catch (err) { this.error = err.message; this.rec = null; }
  },
  stop() { if (this.rec) { const r = this.rec; this.rec = null; try { r.abort(); } catch { /* already stopped */ } } },
  pause() { this.paused = true; this.stop(); },
  resume() { this.paused = false; if (this.want) this.start(); },
};
function renderListen() {
  const b = $("#banner-listen");
  if (b) b.hidden = !listener.want;
  const btn = $("#btn-voice"), txt = $("#voice-text"), pill = $("#voice-pill");
  if (!btn) return;
  if (!listener.supported) { btn.disabled = true; pill.textContent = "Not supported"; pill.className = "pill no";
    txt.textContent = "This browser has no speech recognition. Chrome and Edge support it."; return; }
  btn.textContent = listener.enabled ? "Turn off hands-free replies" : "Turn on hands-free replies";
  pill.textContent = listener.error ? "Blocked" : listener.enabled ? "On" : "Off";
  pill.className = `pill ${listener.error ? "warn" : listener.enabled ? "ok" : "no"}`;
  txt.textContent = listener.error ? `${listener.error}. Allow the microphone for this page to use it.`
    : "Say “I'm OK” to answer an alarm, or “help” to alert contacts. The mic listens only during an alarm.";
}

const soundBtn = $("#btn-sound");
function renderSoundBtn() { soundBtn.setAttribute("aria-pressed", String(alarm.enabled)); $("span", soundBtn).textContent = alarm.enabled ? "Sound" : "Muted"; }
soundBtn.addEventListener("click", () => {
  alarm.enabled = !alarm.enabled; store.set("sound", alarm.enabled); alarm.unlock(); renderSoundBtn();
  if (!alarm.enabled && "speechSynthesis" in window) speechSynthesis.cancel();
});
renderSoundBtn();
document.addEventListener("pointerdown", () => alarm.unlock(), { once: true });

/* ======================================================= wake lock + GPS */
let wakeLock = null;
async function keepAwake(on) {
  try {
    if (on && !wakeLock && "wakeLock" in navigator) { wakeLock = await navigator.wakeLock.request("screen"); wakeLock.addEventListener("release", () => (wakeLock = null)); }
    if (!on && wakeLock) { await wakeLock.release(); wakeLock = null; }
  } catch { /* not allowed (e.g. tab hidden) */ }
}
const geo = { watch: null, lastSent: 0, last: null, enabled: store.get("shareLocation", false), error: "" };
function startGeo() {
  if (!geo.enabled || geo.watch !== null || !("geolocation" in navigator)) return;
  geo.watch = navigator.geolocation.watchPosition((p) => {
    geo.last = p.coords; geo.error = "";
    const now = Date.now();
    if (now - geo.lastSent > 8000) {
      geo.lastSent = now;
      postJSON("/api/location", { lat: p.coords.latitude, lon: p.coords.longitude, accuracy: p.coords.accuracy,
        speed: p.coords.speed, heading: p.coords.heading }).catch(() => {});
    }
    renderLocation();
  }, (err) => { geo.error = err.message || "Location unavailable"; renderLocation(); }, { enableHighAccuracy: true, maximumAge: 5000 });
}
function stopGeo() { if (geo.watch !== null) navigator.geolocation.clearWatch(geo.watch); geo.watch = null; }
$("#btn-voice").addEventListener("click", () => {
  listener.enabled = !listener.enabled; listener.error = ""; store.set("voiceReplies", listener.enabled);
  if (!listener.enabled) listener.update(false, false);
  renderListen();
});
$("#btn-loc").addEventListener("click", () => {
  geo.enabled = !geo.enabled; store.set("shareLocation", geo.enabled);
  if (geo.enabled) startGeo(); else stopGeo();
  renderLocation();
});
function renderLocation() {
  const pill = $("#loc-pill"), txt = $("#loc-text");
  $("#btn-loc").textContent = geo.enabled ? "Stop sharing location" : "Share location during sessions";
  if (!geo.enabled) { pill.textContent = "Off"; pill.className = "pill no";
    txt.textContent = "Shared with contacts only in an emergency."; return; }
  if (geo.error) { pill.textContent = "Blocked"; pill.className = "pill warn"; txt.textContent = `Location unavailable: ${geo.error}. Allow location for this page in your browser.`; return; }
  if (geo.last) { pill.textContent = "Live"; pill.className = "pill ok";
    txt.textContent = `Fix ±${Math.round(geo.last.accuracy)} m. Sent to contacts only if an emergency alert goes out.`; return; }
  pill.textContent = "Waiting"; pill.className = "pill warn"; txt.textContent = "Waiting for a GPS fix…";
}
if (geo.enabled) startGeo();

/* ============================================================ controls */
const kind = $("#source-kind");
kind.value = store.get("sourceKind", "camera");
$("#driver").value = store.get("driver", "");
let camCount = 1;
/* Camera picker: names the cameras (names appear once camera access was granted); hidden with one camera. */
async function listCameras() {
  const sel = $("#cam-index");
  let cams = [];
  try { cams = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput"); } catch { /* no camera API */ }
  camCount = Math.max(1, cams.length);
  const want = String(store.get("camIndex", 0));
  sel.innerHTML = "";
  (cams.length ? cams : [{ label: "" }]).forEach((c, i) => {
    const o = document.createElement("option"); o.value = String(i);
    o.textContent = (c.label || (cams.length > 1 ? `Camera ${i + 1}` : "Default camera")).replace(/\s*\([0-9a-f]{4}:[0-9a-f]{4}\)$/i, "");
    sel.append(o);
  });
  sel.value = Number(want) < camCount ? want : "0";
  syncKind();
}
if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) navigator.mediaDevices.addEventListener("devicechange", listCameras);
function syncKind() { $("#cam-index-wrap").hidden = kind.value !== "camera" || camCount < 2; $("#file-wrap").hidden = kind.value !== "file"; }
kind.addEventListener("change", () => { store.set("sourceKind", kind.value); syncKind(); });
syncKind();
listCameras();

/* Idle "Last drive" card: score of the most recent real drive and the first thing to work on. */
async function loadLastDrive() {
  const body = $("#last-drive-body");
  try {
    const list = (await api("/api/sessions")).filter((x) => !x.simulated);
    if (!list.length) return;
    const r = list.sort((a, b) => b.started_at - a.started_at)[0];
    const d = await api(`/api/sessions/${r.id}/review`);
    const a = d.analysis, col = { critical: "--danger", high: "--warning", moderate: "--caution", low: "--safe" }[a.level] || "--safe";
    body.innerHTML = `<div class="ld-score"><b></b><span class="fine">/100</span> <em></em></div><p class="ld-meta"></p><p class="ld-tip"></p>
      <button type="button" class="btn small">Open review</button>`;
    $(".ld-score b", body).textContent = a.safety;
    const em = $(".ld-score em", body); em.textContent = a.grade; em.style.background = `color-mix(in srgb, var(${col}) 22%, transparent)`; em.style.color = `var(${col})`;
    $(".ld-meta", body).textContent = `${fmt.date(r.started_at)} · ${fmt.dur(r.duration_s)} · ${a.incidents} incident${a.incidents === 1 ? "" : "s"}`;
    $(".ld-tip", body).textContent = a.recommendations[0] || "";
    $("button", body).addEventListener("click", () => { showTab("review"); openSession(r.id); });
  } catch { /* keep the placeholder */ }
}
loadLastDrive();

function notice(msg, type = "error") {
  const n = $("#notice");
  if (!msg) { n.hidden = true; return; }
  n.textContent = msg; n.className = `notice ${type === "info" ? "info" : ""}`; n.hidden = false;
}

$("#session-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  alarm.unlock();
  const btn = $("#btn-start");
  btn.disabled = true; notice("");
  try {
    let source = String($("#cam-index").value || 0);
    if (kind.value === "file") {
      const f = $("#video-file").files[0];
      if (!f) throw new Error("Choose a video file first.");
      btn.textContent = "Uploading…";
      const fd = new FormData(); fd.append("video", f);
      source = (await api("/api/upload", { method: "POST", body: fd })).source;
    }
    const driver = $("#driver").value.trim();
    store.set("driver", driver); store.set("camIndex", $("#cam-index").value);
    btn.textContent = "Starting…";
    await postJSON("/api/session/start", { source, driver });
    traceBuf.length = 0; reloadFeed(); keepAwake(true); startGeo();
  } catch (err) { notice(err.message); }
  finally { btn.textContent = "Start drive"; btn.disabled = false; }
});
$("#btn-stop").addEventListener("click", async () => { try { await postJSON("/api/session/stop"); } catch (err) { notice(err.message); } });
$("#btn-calibrate").addEventListener("click", async () => { try { await postJSON("/api/calibrate"); notice(""); } catch (err) { notice(err.message); } });
async function imOk(via = "button") {
  alarm.unlock();
  try { await postJSON("/api/emergency/cancel", { via: via === "voice" ? "voice" : "button" }); } catch (err) { notice(err.message); }
}
$("#btn-ack").addEventListener("click", () => imOk());
$("#em-ok").addEventListener("click", () => imOk());
document.addEventListener("keydown", (e) => {
  if (e.code === "Space" && last && last.running && (last.alerts.alarm_level || last.emergency.state === "countdown")
      && !["INPUT", "SELECT", "TEXTAREA", "BUTTON"].includes(document.activeElement.tagName)) { e.preventDefault(); imOk(); }
});
$("#btn-sos").addEventListener("click", async () => {
  if (!confirm("Alert your emergency contacts now, with your location?")) return;
  try { await postJSON("/api/emergency/sos"); toast("Alerting your contacts…"); } catch (err) { notice(err.message); }
});

const feed = $("#feed");
function reloadFeed() { /* the backend draws every analysed frame into the #feed canvas */ }

/* gauge ticks at 25 / 50 / 75 along the eyelid arc (just outside it) */
(() => {
  const track = $(".g-track"), g = $("#dial-ticks"), len = track.getTotalLength();
  for (const f of [0.25, 0.5, 0.75]) {
    const p = track.getPointAtLength(len * f), q = track.getPointAtLength(len * f + 0.5);
    const nx = -(q.y - p.y), ny = q.x - p.x, n = Math.hypot(nx, ny) || 1;      // normal, pointing outward
    const l = document.createElementNS("http://www.w3.org/2000/svg", "line");
    l.setAttribute("x1", p.x - (nx / n) * 9); l.setAttribute("y1", p.y - (ny / n) * 9);
    l.setAttribute("x2", p.x - (nx / n) * 14); l.setAttribute("y2", p.y - (ny / n) * 14); g.append(l);
  }
})();

/* One-time welcome: what Aperta is, in three lines, and two ways in. */
function showWelcome(on) {
  const w = $("#welcome");
  w.hidden = !on;
  document.documentElement.classList.toggle("welcoming", on);
  if (on) $("#wl-start").focus();
  else store.set("welcomed", true);
}
$("#wl-start").addEventListener("click", () => { showWelcome(false); showTab("drive"); $("#driver").focus(); });
$("#wl-lab").addEventListener("click", () => { showWelcome(false); showTab("lab"); });
$("#show-welcome").addEventListener("click", () => showWelcome(true));
$("#welcome").addEventListener("keydown", (e) => { if (e.key === "Escape") showWelcome(false); });
if (!store.get("welcomed", false)) showWelcome(true);

/* settings sub-sections */
$$("[data-set]").forEach((b) => b.addEventListener("click", () => {
  const body = $("#tab-settings .set-body"); if (body) body.scrollTop = 0;     // each section starts at its top
  $$("[data-set]").forEach((x) => (x === b ? x.setAttribute("aria-current", "true") : x.removeAttribute("aria-current")));
  $$(".set-pane").forEach((p) => p.classList.toggle("active", p.dataset.pane === b.dataset.set));
}));

/* ======================================================== live status */
let last = null, lastEventVersion = -1, lastSessionId = null, wasRunning = false, wasSim = false, lastLevel = null;
const traceBuf = [];

function connect() {
  const conn = $("#conn");
  window.ApertaBackend.subscribe((s) => { try { render(s); } catch (err) { console.error(err); } },
    (state, text) => { conn.className = `conn ${state}`; $("span", conn).textContent = text; });
}

function setLamp(id, cls, blink = false) { $(`#${id}`).className = `lamp ${cls ? `on-${cls}` : ""} ${blink ? "blink" : ""}`; }

function render(s) {
  last = s;
  const running = s.running;
  document.body.dataset.risk = running ? s.risk.level : "idle";

  // ---- controls
  $("#btn-start").hidden = running;
  $("#btn-stop").hidden = !running;
  $("#btn-calibrate").hidden = !running;
  $("#btn-calibrate").disabled = !running || !s.models.face.available || s.calibration.active;
  $$("#session-form input, #session-form select").forEach((el) => (el.disabled = running));
  $("#session-clock").hidden = !running;
  const sim = running ? s.simulation : null;
  $("#sim-badge").hidden = !sim;
  if (sim) { $("#sim-sub").textContent = `${sim.title} · ${Math.round(sim.progress * 100)}% · ${sim.speed}x`; renderLabRun(sim); }
  if (running) $("#elapsed").textContent = fmt.clock(s.elapsed_s);

  // ---- risk word
  const lvl = running ? s.risk.level : "idle";
  let [word, sub] = RISK_WORDS[lvl] || RISK_WORDS.idle;
  const cur = s.alerts.current;
  if (running && cur) sub = EVENT_LABELS[cur.event_type];
  else if (running && !s.face.present && s.models.face.available) { word = "Searching"; sub = "Looking for your face…"; }
  else if (running && !s.models.face.available) { word = "Camera only"; sub = "Face model missing — run scripts/download_models.py"; }
  else if (!running && s.camera.status === "ended") sub = "Video finished. See Review for the report";
  const rec = running ? s.recovery : null, recovering = !!(rec && rec.active && !cur);
  if (recovering) {
    word = "Recovering";
    sub = rec.resets > 0 && rec.progress_s < 2 ? `Clock restarted: ${rec.last_reset_reason}`
      : `Keep it steady: ${Math.round(rec.progress_s)} of ${Math.round(rec.required_s)} s of normal driving`;
  }
  $("#recov").hidden = !recovering;
  if (recovering) $("#recov-bar").style.width = `${Math.min(100, (100 * rec.progress_s) / rec.required_s)}%`;
  $("#risk-word").textContent = word; $("#risk-sub").textContent = sub;

  // ---- lamps
  const active = Object.fromEntries((s.alerts.active || []).map((e) => [e.event_type, e]));
  const lampState = {};
  for (const [type, id] of Object.entries(LAMP_FOR)) {
    const ev = active[type];
    if (ev && ev.condition_active && running) {
      const st = [ev.severity === "critical" ? "red" : "amber", ev.level === "emergency" || ev.severity === "critical"];
      if (!lampState[id] || st[0] === "red") lampState[id] = st;
    }
  }
  for (const id of new Set(Object.values(LAMP_FOR))) setLamp(id, ...(lampState[id] || [null]));

  // ---- banner + audio + voice
  const banner = $("#banner");
  if (cur && running) {
    banner.hidden = false;
    $("#banner-text").textContent = EVENT_LABELS[cur.event_type];
    $("#banner-sub").textContent = s.alerts.muted ? `Alarm muted for ${Math.ceil(s.alerts.muted_for_s)} s`
      : ADVICE[cur.event_type] + (s.alerts.fast_escalation ? ` Alerts now escalate faster (${s.alerts.fast_reason}).` : "");
    $("#btn-ack").hidden = s.alerts.muted && s.alerts.level !== "emergency";
  } else banner.hidden = true;
  const alevel = running && s.browser_audio ? s.alerts.alarm_level : null;
  alarm.set(alevel, s.alerts.intensity || 0.5);
  if (alevel && cur && alevel !== lastLevel) alarm.say(alevel, cur.event_type, { elapsed_s: s.elapsed_s });
  if (running && s.recovery && s.recovery.recovered > (render.recovered || 0) && !alevel) alarm.say("info", "RECOVERED");
  render.recovered = running && s.recovery ? s.recovery.recovered : 0;
  listener.update(running && (["warning", "critical", "emergency"].includes(s.alerts.level) || s.emergency.state === "countdown"),
                  s.emergency.state === "countdown");
  if (!alevel) alarm.lastSpoken = "";
  lastLevel = alevel;

  // ---- emergency overlay
  renderEmergency(s);

  // ---- calibration
  const cal = s.calibration;
  $("#calib").hidden = !cal.active;
  if (cal.active) $("#calib-bar").style.width = `${Math.round(cal.progress * 100)}%`;
  if (!cal.active && cal.message && cal.message !== render.lastCalMsg) {
    render.lastCalMsg = cal.message;
    notice(cal.message === "Calibrated"
      ? `Calibrated to your eyes (left ${cal.baseline.open_ear_left ?? cal.baseline.open_ear}, right ${cal.baseline.open_ear_right ?? cal.baseline.open_ear}) and forward pose.`
      : cal.message, cal.message === "Calibrated" ? "info" : "error");
  }

  // ---- dial
  const att = s.attention, safety = running ? s.risk.safety_score : null;
  $("#attention").textContent = safety === null || safety === undefined ? "—" : safety;
  $("#dial-fill").style.strokeDasharray = `${safety || 0} 100`;
  renderWhy(running ? s.risk : null);

  // ---- eyes
  const eyes = s.eyes, d = s.drowsiness, x = s.distraction;
  const eyeBar = (id, v, thr) => {
    const w = v === null || v === undefined ? 0 : Math.min(100, v * 80);   // 1.0 openness = 80 % of the bar
    $(`#${id}`).style.width = `${w}%`; $(`#${id}`).classList.toggle("closed", !!(running && d.eyes_closed));
    $(`#${id}-v`).textContent = v === null || v === undefined ? "—" : `${Math.round(v * 100)}%`;
    $(`#eye-thr-${id.slice(-1)}`).style.left = `${(thr ?? 0.5) * 80}%`;
  };
  if (running && eyes) {
    eyeBar("eye-l", eyes.left_openness, eyes.closed_threshold); eyeBar("eye-r", eyes.right_openness, eyes.closed_threshold);
    $("#eye-mode").textContent = { default: "standard thresholds", learning: "learning your eyes…", adaptive: "adapted to you", calibrated: "calibrated", profile: "from your profile" }[eyes.mode] || eyes.mode;
  } else { eyeBar("eye-l", null); eyeBar("eye-r", null); $("#eye-mode").textContent = !running ? "—" : s.face && s.face.presence === "turned_away" ? "head turned away" : "no driver in view"; }

  const set = (id, v) => ($(`#${id}`).textContent = running ? v : "—");
  set("r-closure", d.eyes_closed ? fmt.dur(d.closure_duration) : "open");
  set("r-perclos", d.window_coverage < 0.5 ? "warming up" : fmt.pct(d.perclos));
  set("r-blinks", fmt.n(d.blinks_per_min, 0));
  set("r-long", String(d.long_blinks_in_window));
  set("r-yaw", x.pose_reliable ? `${fmt.n(x.yaw, 0)}°` : "—");
  set("r-pitch", x.pose_reliable ? `${fmt.n(x.pitch, 0)}°` : "—");
  set("r-yawns", String(d.yawns_in_window) + (d.yawning ? " ·now" : ""));
  set("r-phone", !s.models.phone.available ? "off" : s.phone.active ? "in view" : `${s.phone.hits}/${s.phone.window}`);
  set("r-light", s.lighting.label + (s.lighting.enhanced ? " +boost" : ""));
  const loc = s.emergency.location;
  set("r-speed", loc && loc.speed_kmh !== null && loc.age_s < 30 ? `${Math.round(loc.speed_kmh)} km/h` : "no GPS");

  // ---- driver response
  const rs = running ? s.responses : null, rl = $("#resp-line");
  rl.hidden = !(rs && rs.alerts);
  if (rs && rs.alerts) rl.innerHTML = `Responded in <b>${rs.median_response_s === null ? "—" : fmt.n(rs.median_response_s, 1) + " s"}</b> (median) · ignored <b>${rs.ignored}</b> of ${rs.alerts}` +
    (rs.relapsed ? ` · repeated <b>${rs.relapsed}</b>` : "") + (rs.responsiveness !== null ? ` · responsiveness <b>${rs.responsiveness}</b>` : "");

  // ---- system & reliability (summary changes once a second)
  renderSys(running ? s.perf : null);

  // ---- rest recommendation
  renderRest(running ? s.rest : null);

  // ---- fatigue trend
  renderTrend(running ? s.fatigue_trend : null);

  // ---- feed tags
  const tags = [];
  if (running) {
    tags.push(`${fmt.n(s.fps, 0)} fps`);
    if (s.lighting.enhanced) tags.push("low-light boost");
    tags.push({ calibrated: "calibrated", learned: "pose learned", default: "learning pose", profile: "pose from profile" }[s.pose_baseline] || s.pose_baseline);
    if (s.profile) tags.push(`profile · ${s.profile.sessions} session${s.profile.sessions === 1 ? "" : "s"}`);
    if (s.incidents_captured) tags.push(`${s.incidents_captured} snapshot${s.incidents_captured > 1 ? "s" : ""}`);
  }
  $("#feed-tags").innerHTML = tags.map((t) => `<span>${esc(t)}</span>`).join("");

  // ---- health
  const h = [];
  if (!s.models.face.available) h.push(["bad", `Face model: ${s.models.face.reason}`]);
  if (!s.models.phone.available) h.push(["warn", `Phone detector off: ${s.models.phone.reason}`]);
  if (!s.db.healthy) h.push(["bad", `Database error: ${s.db.error}`]);
  if (running && s.camera.status !== "ok") h.push(["bad", s.camera.message]);
  if (!s.emergency.contacts) h.push(["warn", "No emergency contacts yet. Add them under Safety net"]);
  if (running && s.perf && s.perf.degraded) h.push(["warn", `Low detection reliability: ${s.perf.reliability.advice}`]);
  if (!h.length) h.push(["", "All systems ready"]);
  $("#health").innerHTML = h.map(([c, t]) => `<li class="${c}">${esc(t)}</li>`).join("");

  // ---- traces
  if (running) {
    traceBuf.push({ t: s.server_time, open: eyes ? eyes.openness : null, att: s.risk.safety_score, yaw: x.pose_reliable ? x.yaw : null, thr: eyes ? eyes.closed_threshold : null });
    while (traceBuf.length && s.server_time - traceBuf[0].t > 60) traceBuf.shift();
    drawTrace();
  }

  // ---- events
  if (s.session_id !== lastSessionId) lastSessionId = s.session_id;
  if (s.event_version !== lastEventVersion) { lastEventVersion = s.event_version; loadEvents(); }
  else if (running) renderEvents();

  // ---- session finished -> review
  if (wasRunning && !running) {
    keepAwake(false); alarm.set(null);
    listCameras(); loadLastDrive();
    const sid = s.last_finished_session;
    if (sid && wasSim) setTimeout(() => { if (!labQueue.length) showTab("lab"); showLabResult(sid); }, 600);
    else if (sid) setTimeout(() => { showTab("review"); openSession(sid); toast("Session saved. Here's your review."); }, 600);
  }
  wasRunning = running;
  wasSim = !!(running && s.simulation);
}

const STAGE_NAMES = { read: "Waiting for camera", face: "Face model", pose: "Head pose", eyes: "Eyes & fatigue", phone: "Phone detector", decide: "Alerts & risk", overlay: "Overlay & capture" };
const REL_NAMES = { face_presence: "Face in view", tracking_stability: "Stable tracking", eye_measurement: "Eye measurement", pose_fit: "Head-pose fit", lighting: "Lighting" };
function renderSys(p) {
  const key = p ? `${p.fps}:${p.latency_ms}:${p.reliability.score}:${p.cpu_pct}` : "none";
  if (key === renderSys.last) return;
  renderSys.last = key;
  const set = (id, v) => ($(`#${id}`).textContent = v);
  if (!p) { ["sys-fps", "sys-lat", "sys-cpu", "sys-mem", "sys-cam"].forEach((id) => set(id, "—")); $("#sys-stages").innerHTML = ""; $("#sys-rel").innerHTML = "";
    $("#rel-pill").textContent = "—"; $("#rel-pill").className = "pill"; $("#degraded").hidden = true; $("#rel-score").textContent = ""; return; }
  set("sys-fps", `${fmt.n(p.fps, 1)} / ${p.target_fps}`);
  set("sys-lat", p.latency_ms === null ? "—" : `${fmt.n(p.latency_ms, 0)} ms (${fmt.n(p.latency_p95_ms, 0)})`);
  set("sys-cpu", `${fmt.n(p.cpu_pct, 0)}%`);
  set("sys-mem", p.memory.current_mb ? `${Math.round(p.memory.current_mb)} MB` : p.memory.peak_mb ? `${Math.round(p.memory.peak_mb)} MB peak` : "—");
  set("sys-cam", p.camera.status === "ok" ? (p.camera.failed_reads ? `ok · ${p.camera.failed_reads} drops` : "ok") : p.camera.status);
  // camera read is mostly *waiting* for the next frame, so it is shown apart and not used for the bar scale
  const work = Object.entries(p.stages_ms).filter(([k]) => k !== "read");
  const maxStage = Math.max(1, ...work.map(([, v]) => v));
  $("#sys-stages").innerHTML = work.map(([k, v]) => `<li><span>${STAGE_NAMES[k] || k}</span><i><b style="width:${(100 * v) / maxStage}%"></b></i><em>${fmt.n(v, 1)}</em></li>`).join("")
    + `<li class="wait"><span>Waiting for camera</span><span></span><em>${fmt.n(p.stages_ms.read, 0)}</em></li>`;
  const r = p.reliability;
  $("#sys-rel").innerHTML = Object.entries(r.components).map(([k, v]) => `<li class="${v < 40 ? "low" : v < 70 ? "mid" : ""}"><span>${REL_NAMES[k] || k}</span><i><b style="width:${v}%"></b></i><em>${v}</em></li>`).join("");
  $("#rel-score").textContent = `${r.score} / 100`;
  const pill = $("#rel-pill");
  pill.textContent = r.score >= 70 ? "Reliable" : r.score >= 45 ? "Fair" : "Low";
  pill.className = `pill ${r.score >= 70 ? "ok" : "warn"}`;
  $("#degraded").hidden = !p.degraded;
  $("#degraded").textContent = `Detection reliability is low: ${r.advice}. Eye-closure alarms stay fully active; fatigue learning is paused until it improves.`;
}

let restSnoozeUntil = 0, restTier = "none";
function renderRest(r) {
  const card = $("#rest-card");
  const tier = r ? r.tier : "none";
  if (r && r.announce) { restSnoozeUntil = 0; alarm.say("rest", tier); }        // announced once per tier
  if (tier === "urgent") restSnoozeUntil = 0;                                       // urgent cannot be snoozed
  const show = tier !== "none" && Date.now() >= restSnoozeUntil;
  card.hidden = !show;
  if (!show) { restTier = tier; return; }
  card.classList.toggle("urgent", tier === "urgent");
  $("#btn-rest-snooze").hidden = tier === "urgent";
  $("#rest-head").textContent = r.headline;
  $("#rest-advice").textContent = r.advice;
  const reasons = r.reasons.join("|");
  if (reasons !== renderRest.reasons) { renderRest.reasons = reasons; $("#rest-reasons").innerHTML = r.reasons.map((x) => `<li>${esc(x)}</li>`).join(""); }
  restTier = tier;
}
$("#btn-rest-snooze").addEventListener("click", () => { restSnoozeUntil = Date.now() + 10 * 60000; $("#rest-card").hidden = true; });
$("#btn-nearby").addEventListener("click", async () => {
  const box = $("#rest-places"), btn = $("#btn-nearby");
  box.hidden = false;
  if (!geo.enabled) { box.innerHTML = `<p class="fine">Turn on location sharing under Safety net to search nearby places.</p>`; return; }
  btn.disabled = true; btn.textContent = "Searching… (up to 20 s)";
  box.innerHTML = `<p class="fine">Asking OpenStreetMap for rest areas, fuel stations and cafes near you (your position is rounded to ~100 m).</p>`;
  try {
    const r = await api("/api/rest/nearby");
    const links = (r.links || []).map((l) => `<a class="link" href="${esc(l.url)}" target="_blank" rel="noopener">${esc(l.label)} on the map</a>`).join("");
    box.innerHTML = (r.ok && r.places.length
      ? `<ol>${r.places.map((p) => `<li><a href="${esc(p.maps_url)}" target="_blank" rel="noopener"><b>${esc(p.name)}</b>
          <small>${esc(p.kind)} · ${p.distance_km < 1 ? Math.round(p.distance_km * 1000) + " m" : p.distance_km.toFixed(1) + " km"} straight-line${p.open_24h ? " · open 24/7" : ""}</small></a></li>`).join("")}</ol>`
      : `<p class="fine">${r.ok ? "No rest areas, fuel stations or cafes found within 2.5 km." : esc(r.error) + "."} You can still search the map:</p>`)
      + `<div class="links">${links}</div><p class="fine">Only stop where it is safe and legal. Data © OpenStreetMap contributors.</p>`;
  } catch (err) { box.innerHTML = `<p class="fine"></p>`; $("p", box).textContent = err.message; }
  finally { btn.disabled = false; btn.textContent = "Find a place to stop"; }
});

function renderWhy(r) {
  const ul = $("#why-list");
  if (!r) { ul.innerHTML = `<li class="empty">Anything that lowers the score shows here.</li>`; $("#why-sum").textContent = ""; return; }
  $("#why-sum").textContent = r.score >= 1 ? `−${Math.round(r.score)} points` : "";
  if (!r.factors.length) { ul.innerHTML = `<li class="empty">Nothing is lowering the score.</li>`; return; }
  const key = r.factors.map((f) => `${f.key}:${Math.round(f.points)}`).join("|");
  if (key === renderWhy.last) return;               // avoid re-rendering the same list 10x a second
  renderWhy.last = key;
  ul.innerHTML = r.factors.map((f) => `<li class="f ${f.points < 0 ? "neg" : ""}"><b>${esc(f.label)}</b><em>${f.points > 0 ? "−" : "+"}${Math.abs(Math.round(f.points))}</em>
    ${f.detail ? `<small>${esc(f.detail)}</small>` : ""}${f.points > 0 ? `<i style="width:${Math.min(100, f.points)}%"></i>` : ""}</li>`).join("");
}

/* What-if chart: measured fatigue score for the last 5 min (solid) and the
   projection for the next 10 min if nothing changes (dashed, with band). */
function drawWhatIf(tr) {
  const cv = $("#whatif"), note = $("#whatif-note");
  const key = tr && tr.ready ? `${tr.history.length}:${tr.score}:${tr.slope_per_min}:${cv.clientWidth}` : "none";
  if (key === drawWhatIf.last) return;          // data changes once a second, render() runs ~10x
  drawWhatIf.last = key;
  if (!cv.clientWidth && tr && tr.ready) { drawWhatIf.last = ""; }
  const { ctx, w, h } = setupCanvas(cv);
  if (!tr || !tr.ready || !tr.projection.length) { cv.style.display = "none"; note.hidden = true; return; }
  cv.style.display = "";
  const pad = { l: 4, r: 4, t: 6, b: 14 }, iw = w - pad.l - pad.r, ih = h - pad.t - pad.b;
  const X = (min) => pad.l + iw * ((min + 5) / 15);        // -5 .. +10 minutes
  const Y = (v) => pad.t + ih * (1 - v / 100);
  ctx.font = "10px system-ui"; ctx.fillStyle = css("--ink-3");
  for (const [lvl, col] of [[35, css("--caution")], [70, css("--danger")]]) {
    ctx.strokeStyle = col; ctx.globalAlpha = 0.5; ctx.setLineDash([2, 3]); ctx.beginPath(); ctx.moveTo(pad.l, Y(lvl)); ctx.lineTo(w - pad.r, Y(lvl)); ctx.stroke();
  }
  ctx.setLineDash([]); ctx.globalAlpha = 1;
  ctx.strokeStyle = css("--rule"); ctx.beginPath(); ctx.moveTo(X(0), pad.t); ctx.lineTo(X(0), h - pad.b); ctx.stroke();
  ctx.fillText("−5 min", pad.l, h - 2); ctx.fillText("now", X(0) - 9, h - 2); ctx.fillText("+10 min (projected)", w - pad.r - 92, h - 2);
  // band
  const P = tr.projection;
  ctx.beginPath(); P.forEach(([m, , lo]) => ctx.lineTo(X(m), Y(lo))); [...P].reverse().forEach(([m, , , hi]) => ctx.lineTo(X(m), Y(hi)));
  ctx.closePath(); ctx.fillStyle = css("--caution"); ctx.globalAlpha = 0.14; ctx.fill(); ctx.globalAlpha = 1;
  ctx.setLineDash([5, 4]); line(ctx, P.map(([m, mid]) => [X(m), Y(mid)]), css("--caution"), 1.6); ctx.setLineDash([]);
  line(ctx, tr.history.map(([t, v]) => [X(t / 60), Y(v)]), css("--ink"), 1.8);
  const end = P[P.length - 1];
  note.hidden = false;
  note.innerHTML = tr.state === "rising"
    ? `If nothing changes: about <b>${Math.round(end[1])}/100</b> in 10 min (range ${Math.round(end[2])}–${Math.round(end[3])}). Projection, not a detection.`
    : `Trend is ${tr.state}. Dashed line is a projection, not a detection.`;
}

function renderTrend(tr) {
  drawWhatIf(tr);
  const st = $("#trend-state");
  if (!tr) { $("#trend-score").textContent = "—"; st.textContent = "—"; st.className = ""; $("#trend-fill").style.width = "0";
    $("#trend-eta").textContent = "Learns your normal blinking in the first 2 minutes"; return; }
  if (!tr.ready) {
    $("#trend-score").textContent = `${Math.round(tr.baseline_progress * 100)}%`;
    st.textContent = "learning you"; st.className = "";
    $("#trend-eta").textContent = "Learning your normal blinking pattern…";
    $("#trend-fill").style.width = "0"; return;
  }
  $("#trend-score").textContent = Math.round(tr.score);
  st.textContent = { rising: "rising ↑", falling: "improving ↓", stable: "stable" }[tr.state] || tr.state;
  st.className = tr.state;
  $("#trend-fill").style.width = `${Math.min(100, tr.score)}%`;
  $("#trend-fill").style.background = tr.score >= 70 ? "var(--danger)" : tr.score >= 35 ? "var(--warning)" : "var(--safe)";
  let eta;
  if (tr.minutes_to_drowsy === 0) eta = "At drowsy level now. Take a break.";
  else if (tr.minutes_to_drowsy !== null && tr.confidence >= 0.35) eta = `At this rate, drowsy in about ${Math.max(1, Math.round(tr.minutes_to_drowsy))} min (trend estimate)`;
  else if (tr.state === "rising") eta = "Rising, not enough data for an estimate yet";
  else eta = tr.score < 15 ? "Matches your normal pattern" : "Elevated but not rising";
  $("#trend-eta").textContent = eta;
}

function renderEmergency(s) {
  const em = s.emergency, box = $("#emergency");
  const show = s.running && (em.state === "countdown" || em.state === "dispatching");
  box.hidden = !show && !(em.state === "notified" && render.emShown);
  if (em.state === "countdown") {
    render.emShown = true; box.classList.remove("notified");
    const left = Math.ceil(em.countdown_remaining);
    $("#em-count").textContent = left;
    $("#em-ring").style.strokeDasharray = `${(100 * em.countdown_remaining) / em.countdown_s} 100`;
    $("#em-title").textContent = "Are you OK?";
    const who = !em.live ? "This is a test video, so nobody will be alerted"
      : em.contacts ? `Your ${em.contacts} emergency contact${em.contacts > 1 ? "s" : ""} will be alerted`
      : "No contacts are set up, so nobody will be alerted";
    $("#em-text").textContent = `${em.reason || "You haven't responded"}. ${who} when the countdown ends.`;
    $("#em-ok").textContent = "I'm OK"; $("#em-ok").onclick = () => imOk();
    if (box.hidden === false && document.activeElement !== $("#em-ok")) $("#em-ok").focus();
  } else if (em.state === "dispatching") {
    $("#em-count").textContent = "…"; $("#em-title").textContent = "Alerting your contacts";
    $("#em-text").textContent = "Sending your location to your emergency contacts.";
  } else if (em.state === "notified" && render.emShown) {
    box.classList.add("notified"); alarm.set(null);
    $("#em-count").textContent = "✓"; $("#em-ring").style.strokeDasharray = "100 100";
    const rehearsal = !em.results.length && em.message.startsWith("Recorded video");
    $("#em-title").textContent = rehearsal ? "Countdown ended (test video)" : "Contacts alerted";
    $("#em-text").textContent = rehearsal ? em.message : `${em.message} If you need help call ${em.emergency_number}.`;
    $("#em-ok").textContent = rehearsal ? "Close" : "I'm OK, tell my contacts";
    $("#em-ok").onclick = async () => {
      try { await postJSON("/api/emergency/all-clear"); if (!rehearsal) toast("Sent an all-clear to your contacts."); } catch (err) { toast(err.message); }
      render.emShown = false; box.hidden = true;
    };
  } else render.emShown = false;
}

/* ============================================================ events */
let sessionEvents = [];
async function loadEvents() {
  if (!last || !last.session_id) { sessionEvents = []; renderEvents(); return; }
  try { sessionEvents = await api(`/api/events?session_id=${last.session_id}&limit=100`); } catch { /* keep old */ }
  renderEvents();
}
function renderEvents() {
  const list = $("#event-list");
  const open = new Map((last && last.running ? last.alerts.active : []).map((e) => [e.db_id, e]));
  $("#inc-count").textContent = sessionEvents.length ? `${sessionEvents.length} incident${sessionEvents.length > 1 ? "s" : ""}` : "";
  if (!sessionEvents.length) {
    list.innerHTML = `<li class="empty">${last && last.running ? "No incidents so far. Keep it up." : "Incidents appear here while you drive."}</li>`;
    return;
  }
  list.innerHTML = "";
  for (const ev of sessionEvents) {
    const li = $("#tpl-event").content.firstElementChild.cloneNode(true);
    const live = open.get(ev.id);
    $(".sev", li).classList.add(live ? (live.level === "emergency" ? "emergency" : live.severity) : (ev.peak_level === "emergency" ? "emergency" : ev.risk_level || ev.severity));
    $(".et", li).textContent = EVENT_LABELS[ev.event_type] || ev.event_type;
    $(".meta", li).textContent = `${fmt.time(ev.started_at)} · ${evidenceText(ev.event_type, live ? live.evidence : ev.evidence)}`;
    $(".dur", li).textContent = live ? `${fmt.dur(live.duration_s)}` : fmt.dur(ev.duration_s);
    if (live) li.classList.add("open");
    list.append(li);
  }
}
function evidenceText(type, e = {}) {
  switch (type) {
    case "PROLONGED_EYE_CLOSURE": return `closed ${fmt.n(e.closure_s, 1)} s`;
    case "FATIGUE_PREDICTED": return `trend ${fmt.n(e.trend_score, 0)}/100, +${fmt.n(e.slope_per_min, 1)}/min`;
    case "DROWSINESS_WARNING": return `PERCLOS ${fmt.pct(e.perclos, 0)}, ${e.long_blinks ?? 0} long blinks, ${e.yawns ?? 0} yawns`;
    case "LOOKING_AWAY": return e.face_turned || e.faceTurned ? "head turned away from the camera" : `turned ${fmt.n(e.abs_yaw_deg, 0)}° / tilted ${fmt.n(e.abs_pitch_deg, 0)}°`;
    case "PHONE_DETECTED": return `confidence ${fmt.n(e.confidence, 2)}`;
    case "FACE_NOT_VISIBLE": return `no driver in view for ${fmt.n(e.missing_s, 1)} s`;
    case "CAMERA_UNAVAILABLE": return "no frames from camera";
    default: return "";
  }
}

/* ============================================================ canvas */
function setupCanvas(cv) {
  const dpr = window.devicePixelRatio || 1, w = cv.clientWidth, h = cv.clientHeight;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
  const ctx = cv.getContext("2d"); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, w, h);
  return { ctx, w, h };
}
const css = (v) => getComputedStyle(document.body).getPropertyValue(v).trim();
function line(ctx, pts, color, width = 2) {
  ctx.strokeStyle = color; ctx.lineWidth = width; ctx.lineJoin = "round"; ctx.beginPath();
  let pen = false;
  for (const p of pts) { if (p === null) { pen = false; continue; } pen ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1]); pen = true; }
  ctx.stroke();
}
function grid(ctx, pad, w, h, labels) {
  const ih = h - pad.t - pad.b;
  ctx.font = "11px system-ui"; ctx.fillStyle = css("--ink-3"); ctx.strokeStyle = css("--rule"); ctx.lineWidth = 1;
  labels.forEach((lab, i) => { const y = pad.t + (ih * i) / (labels.length - 1);
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke(); ctx.fillText(lab, 4, y + 4); });
}
function drawTrace() {
  const cv = $("#trace");
  if (!cv.clientWidth) return;
  const { ctx, w, h } = setupCanvas(cv);
  const pad = { l: 38, r: 8, t: 8, b: 18 }, iw = w - pad.l - pad.r, ih = h - pad.t - pad.b;
  grid(ctx, pad, w, h, ["100%", "75%", "50%", "25%", "0"]);
  ctx.fillText("−60 s", pad.l, h - 4); ctx.fillText("now", w - pad.r - 22, h - 4);
  if (!traceBuf.length) return;
  const tEnd = traceBuf[traceBuf.length - 1].t;
  const X = (t) => pad.l + iw * (1 - (tEnd - t) / 60);
  const Y = (v) => pad.t + ih * (1 - Math.min(1, Math.max(0, v)));
  const thr = traceBuf[traceBuf.length - 1].thr;
  if (thr) { ctx.setLineDash([4, 4]); ctx.strokeStyle = css("--danger"); ctx.beginPath(); ctx.moveTo(pad.l, Y(thr / 1.25)); ctx.lineTo(w - pad.r, Y(thr / 1.25)); ctx.stroke(); ctx.setLineDash([]); }
  line(ctx, traceBuf.map((p) => (p.yaw === null ? null : [X(p.t), Y(Math.abs(p.yaw) / 60)])), css("--caution"), 1.4);
  line(ctx, traceBuf.map((p) => (p.att === null || p.att === undefined ? null : [X(p.t), Y(p.att / 100)])), css("--safe"), 1.8);
  line(ctx, traceBuf.map((p) => (p.open === null ? null : [X(p.t), Y(p.open / 1.25)])), css("--info"), 2.2);
}
window.addEventListener("resize", () => { drawTrace(); if (currentDetail) drawTimeline(currentDetail); });

/* =========================================================== review */
let currentDetail = null;
async function loadSessions() {
  let rows = [];
  try { rows = await api("/api/sessions"); } catch (err) { notice(err.message); }
  const list = $("#session-rows");
  if (!rows.length) { list.innerHTML = `<li class="empty">No sessions yet. Start one from Drive.</li>`; return; }
  list.innerHTML = "";
  for (const r of rows) {
    const li = document.createElement("li");
    li.className = "s"; li.tabIndex = 0; li.dataset.id = r.id;
    const lvl = r.risk_level || "";
    li.innerHTML = `<span class="who"></span><span class="score ${esc(lvl)}" title="Safety score">${r.risk_score === null || r.risk_score === undefined ? "—" : Math.max(0, Math.round(100 - r.risk_score))}</span>
      <span class="when">${fmt.date(r.started_at)} · ${fmt.dur(r.duration_s)} · ${r.event_count} incident${r.event_count === 1 ? "" : "s"}</span>`;
    $(".who", li).textContent = r.driver_label || "Driver";
    if (r.simulated) $(".when", li).insertAdjacentHTML("afterbegin", `<span class="tag lab">Simulation</span> `);
    li.addEventListener("click", () => openSession(r.id));
    li.addEventListener("keydown", (e) => { if (e.key === "Enter") openSession(r.id); });
    list.append(li);
  }
}

async function openSession(id) {
  $("#session-detail").scrollTop = 0;
  $$("#session-rows li.s").forEach((r) => r.classList.toggle("sel", Number(r.dataset.id) === id));
  const box = $("#session-detail");
  let d;
  try { d = await api(`/api/sessions/${id}/review`); }
  catch (err) { box.innerHTML = `<div class="empty-state"><h2>Can't open this session</h2><p></p></div>`; $("p", box).textContent = err.message; return; }
  currentDetail = d;
  const s = d.summary.session, m = d.summary.metrics || {}, a = d.analysis;
  const snaps = d.snapshots.filter((x) => x.available);
  const evById = Object.fromEntries(d.events.map((e) => [e.id, e]));
  box.innerHTML = `
    <div class="rv-head">
      <div class="rv-score"><b class="score ${a.level}">${a.safety}</b><span>/100</span><em class="score ${a.level}">${a.grade}</em></div>
      <div class="rv-title"><h2></h2><p>${fmt.date(s.started_at)} · ${fmt.dur(d.summary.duration_s)} · ${esc(s.status)}</p></div>
      <div class="rv-actions">
        <a class="btn primary" href="/api/sessions/${s.id}/report.pdf" download>Download PDF report</a>
        <a class="btn" href="/api/sessions/${s.id}/report.pdf?inline=1" target="_blank" rel="noopener">Open report</a>
      </div>
    </div>
    <p class="rv-summary"></p>
    <div class="stats">
      <div class="stat"><b>${a.incidents}</b><span>Incidents</span></div>
      <div class="stat"><b>${a.by_level.critical} / ${a.by_level.high}</b><span>Critical / high</span></div>
      <div class="stat"><b>${a.longest_closure_s ? fmt.dur(a.longest_closure_s) : "none"}</b><span>Longest eye closure</span></div>
      <div class="stat"><b>${fmt.pct(m.face_visible_ratio, 0)}</b><span>Face visible</span></div>
    </div>
    <div class="rv-section"><h2>Timeline</h2><ul class="legend"><li class="k-att">Safety score</li><li class="k-fat">Fatigue</li><li class="k-open">Eye openness</li></ul></div>
    <div class="panel"><canvas id="timeline" height="190"></canvas></div>
    <div class="rv-section"><h2>Incident snapshots</h2><span class="count">${snaps.length ? `${snaps.length} captured` : ""}</span></div>
    <div class="gallery" id="gallery"></div>
    <div class="rv-section"><h2>How you responded to alerts</h2><span class="count" id="resp-sum"></span></div>
    <div id="resp-box"></div>
    <div class="rv-section"><h2>Risk periods</h2></div>
    <ul class="periods" id="periods"></ul>
    <div class="rv-section"><h2>Precautions for next time</h2></div>
    <ul class="recs" id="recs"></ul>
    <div class="rv-section"><h2>Black box</h2><span class="count">everything that happened, in order</span></div>
    <ol class="bbox" id="bbox"><li class="empty">Loading…</li></ol>
    <div class="detail-actions">
      <a class="btn" href="/api/export/session/${s.id}.json" download>Session JSON</a>
      <a class="btn" href="/api/export/events.csv?session_id=${s.id}" download>Incidents CSV</a>
      <a class="btn" href="/api/export/metrics.csv?session_id=${s.id}" download>Measurements CSV</a>
      <a class="btn" href="/api/export/dataset.zip?session_id=${s.id}" download>ML dataset (ZIP)</a>
      <button type="button" class="btn danger-outline" id="btn-delete">Delete session</button>
    </div>`;
  $(".rv-title h2", box).textContent = `${s.driver_label || "Driver"} · session ${s.id}`;
  $(".rv-summary", box).textContent = a.summary;

  const gal = $("#gallery", box);
  if (!snaps.length) gal.innerHTML = `<p class="empty">No snapshots for this session${a.incidents ? " (capture was off or the session predates it)" : ": nothing risky happened"}.</p>`;
  for (const sn of snaps) {
    const ev = evById[sn.event_id] || {};
    const sev = sn.kind === "emergency" ? "emergency" : ev.risk_level || sn.severity;
    const fig = document.createElement("figure"); fig.className = "shot"; fig.style.margin = 0;
    fig.innerHTML = `<button type="button" aria-label="Enlarge snapshot"><img loading="lazy" alt="" src="${sn.url}"></button>
      <figcaption><b></b><span class="row"><span>${new Date(sn.ts * 1000).toLocaleTimeString()} · ${esc(sn.kind)}</span><span class="tag ${esc(sev)}">${esc(sev)}</span></span>
      <span class="row"><span>${esc(evidenceText(sn.event_type, ev.evidence || {}))}</span></span></figcaption>`;
    $("b", fig).textContent = EVENT_LABELS[sn.event_type] || sn.event_type;
    $("img", fig).alt = `${EVENT_LABELS[sn.event_type] || sn.event_type} at ${new Date(sn.ts * 1000).toLocaleTimeString()}`;
    $("button", fig).addEventListener("click", () => lightbox(sn.url));
    gal.append(fig);
  }
  renderResponses($("#resp-box", box), $("#resp-sum", box), d.responses || [], a.responses || {});
  const recs = d.recoveries || [];
  if (recs.length) {
    const p = document.createElement("p"); p.className = "fine";
    const avg = recs.reduce((x, r) => x + r.duration_s, 0) / recs.length;
    p.textContent = `Recovered fully ${recs.length} time${recs.length > 1 ? "s" : ""} after an episode, taking ${fmt.dur(avg)} on average` +
      `${recs.some((r) => r.resets) ? ` (${recs.reduce((x, r) => x + r.resets, 0)} relapse${recs.reduce((x, r) => x + r.resets, 0) === 1 ? "" : "s"} during recovery)` : ""}.`;
    $("#resp-box", box).append(p);
  }
  const per = $("#periods", box);
  per.innerHTML = a.risk_periods.length ? a.risk_periods.map((p) => `<li class="${esc(p.level)}"><span>${fmt.time(p.start)} – ${fmt.time(p.end)}</span><span>${fmt.dur(p.end - p.start)}</span><span>${esc(p.reasons.join(", ") || "low alertness")}</span><span class="tag ${esc(p.level)}">${esc(p.level)}</span></li>`).join("")
    : `<li class="empty" style="border:0;background:none">No sustained high-risk periods.</li>`;
  $("#recs", box).innerHTML = a.recommendations.map((r) => `<li>${esc(r)}</li>`).join("");
  loadBlackBox(s.id, $("#bbox", box));
  $("#btn-delete", box).addEventListener("click", async () => {
    if (!confirm(`Delete session ${s.id}, its incidents and snapshots? This cannot be undone.`)) return;
    try { await api(`/api/sessions/${s.id}`, { method: "DELETE" });
      box.innerHTML = `<div class="empty-state"><h2>Session ${s.id} deleted</h2><p>Its measurements, incidents and snapshots were removed.</p></div>`; currentDetail = null; loadSessions();
    } catch (err) { toast(err.message); }
  });
  drawTimeline(d);
}

const OUTCOME = { acknowledged: "Pressed I'm alert", acknowledged_voice: "Answered by voice", self_corrected: "Corrected", unresolved: "Still active at end", pending: "—" };
function renderResponses(box, sum, rows, st) {
  if (!rows.length) { box.innerHTML = `<p class="empty">No alerts sounded in this session${st.alerts === 0 ? "" : " (or the session predates response tracking)"}.</p>`; return; }
  sum.textContent = st.responsiveness === null ? "" : `responsiveness ${st.responsiveness}/100`;
  box.innerHTML = `<div class="stats">
      <div class="stat"><b>${st.median_response_s === null ? "—" : fmt.n(st.median_response_s, 1) + " s"}</b><span>Median response</span></div>
      <div class="stat"><b>${st.ignored} / ${st.alerts}</b><span>Ignored (no response in 10 s)</span></div>
      <div class="stat"><b>${st.escalated}</b><span>Got worse before a response</span></div>
      <div class="stat"><b>${st.improved_pct === null ? "—" : st.improved_pct + "%"}</b><span>Improved afterwards</span></div>
      <div class="stat"><b>${st.relapsed}</b><span>Same problem within a minute</span></div>
    </div>
    <div class="panel" style="padding:6px 10px;overflow-x:auto"><table class="resp-table"><thead><tr><th>Time</th><th>Alert</th><th>Level</th><th>Response</th><th>How</th><th>Afterwards</th></tr></thead><tbody>${rows.map((r) => `<tr>
      <td>${fmt.time(r.started_at)}</td><td>${esc(EVENT_LABELS[r.event_type] || r.event_type)}</td><td>${esc(r.peak_level || r.level)}</td>
      <td class="${r.ignored ? "bad-t" : "ok-t"}">${r.response_s === null ? "—" : fmt.n(r.response_s, 1) + " s"}${r.ignored ? " · ignored" : ""}</td>
      <td>${esc(OUTCOME[r.outcome] || r.outcome)}</td>
      <td class="${r.improved === 1 ? "ok-t" : r.improved === 0 ? "bad-t" : ""}">${r.improved === 1 ? "Improved" : r.improved === 0 ? "Did not improve" : "—"}${r.relapsed ? " · repeat" : ""}</td></tr>`).join("")}</tbody></table></div>`;
}

/* ---------------------------------------------------------------- lab */
let labScenarios = [];
let labQueue = [], labAll = false;               // "Run all": scenarios still to run, and whether one is in progress
const labResults = () => store.get("labResults", {});
function saveLabResult(r) { const all = labResults(); all[r.scenario.key] = r; store.set("labResults", all); }

function labCardResult(sc, r) {
  if (!r) return `<ul class="lab-expect">${Object.entries(sc.expect).map(([k, v]) => `<li>${v ? "Expects" : "Must not raise"}: ${esc(EVENT_LABELS[k] || k)}</li>`).join("")}</ul>`;
  const ok = r.checks.filter((c) => c.passed).length;
  const state = !r.completed ? ["stopped", `Stopped at ${Math.round(r.sim_s)} of ${Math.round(sc.duration_s)} s`]
    : r.passed ? ["pass", `Passed ${ok}/${r.checks.length}`] : ["fail", `Failed ${r.checks.length - ok} of ${r.checks.length}`];
  return `<div class="lab-result ${state[0]}">
      <div class="lr-head"><b>${state[1]}</b><span>${fmt.time(r.finished_at)} · ${r.speed}x</span></div>
      <ul class="checks">${r.checks.map((c) => `<li class="${!r.completed && !c.passed ? "skip" : c.passed ? "" : "fail"}">${esc(c.check)}${c.passed ? "" : `<small>${r.completed ? `observed: ${esc(c.observed)}` : "not reached"}</small>`}</li>`).join("")}</ul>
      ${!r.completed ? `<p class="fine">The run ended before every phase played, so the checks are incomplete. Run it again and let it finish.</p>` : ""}
      <button type="button" class="link" data-review="${r.session_id}">Open review</button>
    </div>`;
}

async function loadLab() {
  try { labScenarios = await api("/api/lab/scenarios"); } catch (err) { $("#lab-grid").textContent = err.message; return; }
  const running = last && last.running, res = labResults();
  const done = labScenarios.filter((sc) => res[sc.key]);
  const passed = done.filter((sc) => res[sc.key].passed).length;
  $("#lab-summary").innerHTML = done.length
    ? `<span><b>${passed}</b> of ${labScenarios.length} scenarios passed on their last run${done.length < labScenarios.length ? ` · ${labScenarios.length - done.length} not run yet` : ""}</span>`
    : `<span>No scenarios run yet.</span>`;
  $("#lab-run-all").disabled = !!running;
  $("#lab-run-all").textContent = labAll ? `Running all… ${labScenarios.length - labQueue.length} of ${labScenarios.length}` : "Run all at 8x";
  $("#lab-grid").innerHTML = labScenarios.map((sc) => `<div class="panel lab-card" id="lab-${esc(sc.key)}">
      <h3>${esc(sc.title)}</h3><p>${esc(sc.tests)}</p>
      <span class="meta">${Math.round(sc.duration_s)} s of driving · ${sc.phases.length} phase${sc.phases.length === 1 ? "" : "s"}</span>
      ${labCardResult(sc, res[sc.key])}
      <div class="go"><select aria-label="Speed" data-k="${esc(sc.key)}">${[1, 2, 4, 8].map((x) => `<option value="${x}" ${x === sc.speed ? "selected" : ""}>${x}x speed</option>`).join("")}</select>
      <button type="button" class="btn primary" data-run="${esc(sc.key)}" ${running ? "disabled" : ""}>${res[sc.key] ? "Run again" : "Run"}</button></div></div>`).join("");
  $$("[data-run]").forEach((b) => b.addEventListener("click", () => { labQueue = []; labAll = false; startLab(b.dataset.run, Number($(`select[data-k="${b.dataset.run}"]`).value)); }));
  $$("[data-review]").forEach((b) => b.addEventListener("click", () => { showTab("review"); openSession(Number(b.dataset.review)); }));
}
async function startLab(key, speed, quiet = false) {
  alarm.unlock();
  try { await postJSON("/api/lab/run", { scenario: key, speed }); traceBuf.length = 0; reloadFeed();
    if (!quiet) { toast("Simulation started. Watch it on the Drive tab."); showTab("drive"); } else loadLab(); }
  catch (err) { labQueue = []; labAll = false; toast(err.message); loadLab(); }
}
$("#lab-run-all").addEventListener("click", () => {
  if (!labScenarios.length) return;
  labQueue = labScenarios.map((sc) => sc.key); labAll = true;
  startLab(labQueue.shift(), 8, true);
});
function renderLabRun(sim) {
  const box = $("#lab-run");
  const key = `${sim.key}:${Math.round(sim.progress * 200)}:${labScenarios.length}`;
  if (key === renderLabRun.last) return;        // re-render only on visible change (keeps the Stop button clickable)
  renderLabRun.last = key;
  const sc = labScenarios.find((x) => x.key === sim.key);
  box.hidden = false;
  const t = sim.progress * sim.duration_s;
  if (!sc) { box.innerHTML = `<b>Running: ${esc(sim.title)}</b> · ${Math.round(sim.progress * 100)}%`; return; }
  box.innerHTML = `<div class="panel-head"><h2>Running: ${esc(sc.title)}</h2><button type="button" class="btn small danger-outline" id="lab-stop">Stop</button></div>
    <div class="phases">${sc.phases.map((p) => `<span class="${t >= p.start && t < p.end ? "cur" : ""}" style="width:${(100 * (p.end - p.start)) / sc.duration_s}%">${esc(p.label)}</span>`).join("")}<i style="left:${sim.progress * 100}%"></i></div>
    <p class="fine">${fmt.n(t, 0)} s of ${Math.round(sc.duration_s)} s simulated at ${sim.speed}x. Alerts, voice and the emergency countdown behave exactly as in a real session; nobody is contacted.</p>`;
  $("#lab-stop").onclick = () => { labQueue = []; labAll = false; postJSON("/api/session/stop").catch(() => {}); };
}
/* A run finished: file the result on its card, then start the next one of a "Run all". */
async function showLabResult(sid) {
  $("#lab-run").hidden = true; renderLabRun.last = null;
  let r;
  try { r = await api(`/api/lab/result/${sid}`); } catch (err) { toast(err.message); return; }
  saveLabResult(r);
  if (labQueue.length && r.completed) { await loadLab(); setTimeout(() => startLab(labQueue.shift(), 8, true), 400); return; }
  const wasAll = labAll; labQueue = []; labAll = false;
  await loadLab();
  if (wasAll) { const all = labResults(), ok = labScenarios.filter((sc) => all[sc.key] && all[sc.key].passed).length;
    toast(`Run all finished: ${ok} of ${labScenarios.length} scenarios passed.`); window.scrollTo({ top: 0, behavior: "smooth" }); return; }
  const card = $(`#lab-${r.scenario.key}`);
  if (card) { card.scrollIntoView({ block: "center", behavior: "smooth" }); card.classList.add("flash"); setTimeout(() => card.classList.remove("flash"), 1600); }
  toast(!r.completed ? `${r.scenario.title}: stopped early` : `${r.scenario.title}: ${r.passed ? "all checks passed" : "some checks failed"}`);
}

/* ---------------------------------------------------------- black box */
const BB_ICON = { session: "◆", incident: "!", escalation: "▲", cleared: "✓", response: "↩", ignored: "✕",
                  recovered: "♥", emergency: "✱" };
async function loadBlackBox(sid, ol) {
  let d;
  try { d = await api(`/api/sessions/${sid}/blackbox`); } catch (err) { ol.innerHTML = `<li class="empty"></li>`; $("li", ol).textContent = err.message; return; }
  const clips = Object.fromEntries(d.clips.map((c) => [c.id, c]));
  ol.innerHTML = "";
  for (const x of d.timeline) {
    const li = document.createElement("li");
    li.className = `bb ${x.kind} ${x.severity || ""} ${x.ignored || x.ok === false ? "bad" : ""}`;
    li.innerHTML = `<time>${fmt.time(x.t)}</time><i aria-hidden="true">${BB_ICON[x.kind] || "•"}</i><div><b></b><span></span></div><span class="acts"></span>`;
    $("b", li).textContent = x.title;
    $("div span", li).textContent = x.kind === "incident"
      ? [x.severity, evidenceText(x.event_type, x.evidence), x.duration_s ? `lasted ${fmt.dur(x.duration_s)}` : ""].filter(Boolean).join(" · ")
      : x.detail || "";
    const acts = $(".acts", li);
    if (x.clip_id && clips[x.clip_id]) {
      const b = document.createElement("button"); b.type = "button"; b.className = "btn small"; b.textContent = "Play clip";
      b.addEventListener("click", () => clipPlayer(clips[x.clip_id], x.title)); acts.append(b);
    }
    if (x.snapshot_id) {
      const b = document.createElement("button"); b.type = "button"; b.className = "btn small ghost"; b.textContent = "Snapshot";
      b.addEventListener("click", () => lightbox(x.snapshot_url)); acts.append(b);
    }
    ol.append(li);
  }
  if (!d.timeline.length) ol.innerHTML = `<li class="empty">Nothing recorded.</li>`;
}

/* Frame-by-frame clip player: frames are plain JPEGs, preloaded, shown at their recorded rate. */
function clipPlayer(clip, title) {
  const lb = document.createElement("div"); lb.className = "lightbox player"; lb.tabIndex = 0;
  lb.innerHTML = `<div class="pl-card" role="dialog" aria-label="Black-box clip"><div class="pl-head"><b></b><button type="button" class="btn small ghost" data-a="x">Close</button></div>
    <img alt="Black-box clip frame"><div class="pl-ctl"><button type="button" class="btn small" data-a="p">Pause</button>
    <input type="range" min="0" max="${clip.frames - 1}" value="0" aria-label="Clip position"><output></output></div>
    <p class="fine">Frames ${clip.frames} at ${clip.fps} fps · 0 s marks the moment the incident was detected.</p></div>`;
  $("b", lb).textContent = title;
  const img = $("img", lb), range = $("input", lb), out = $("output", lb), pbtn = $("[data-a=p]", lb);
  const urls = clip.urls || Array.from({ length: clip.frames }, (_, i) => `${clip.url}/${i}.jpg`);
  urls.forEach((u) => { const im = new Image(); im.src = u; });           // preload
  let i = 0, playing = true;
  const show = () => { img.src = urls[i]; range.value = i; const t = clip.times[i] ?? 0; out.textContent = `${t >= 0 ? "+" : ""}${t.toFixed(1)} s`; out.className = t >= 0 ? "after" : ""; };
  const timer = setInterval(() => { if (!playing) return; i = (i + 1) % clip.frames; show(); }, 1000 / (clip.fps || 5));
  const close = () => { clearInterval(timer); lb.remove(); };
  pbtn.addEventListener("click", (e) => { e.stopPropagation(); playing = !playing; pbtn.textContent = playing ? "Pause" : "Play"; });
  range.addEventListener("input", () => { playing = false; pbtn.textContent = "Play"; i = Number(range.value); show(); });
  $("[data-a=x]", lb).addEventListener("click", close);
  lb.addEventListener("click", (e) => { if (e.target === lb) close(); });
  lb.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); if (e.key === " ") { e.preventDefault(); pbtn.click(); } });
  document.body.append(lb); lb.focus(); show();
}

function lightbox(src) {
  const lb = document.createElement("div"); lb.className = "lightbox"; lb.tabIndex = 0;
  lb.innerHTML = `<img alt="Incident snapshot" src="${src}">`;
  const close = () => lb.remove();
  lb.addEventListener("click", close); lb.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
  document.body.append(lb); lb.focus();
}

function drawTimeline(d) {
  const cv = $("#timeline");
  if (!cv || !cv.clientWidth) return;
  const { ctx, w, h } = setupCanvas(cv);
  const pts = d.timeline || [];
  const pad = { l: 34, r: 8, t: 14, b: 18 }, iw = w - pad.l - pad.r, ih = h - pad.t - pad.b;
  grid(ctx, pad, w, h, ["100", "75", "50", "25", "0"]);
  if (pts.length < 2) { ctx.fillText("Not enough measurements to draw a timeline.", pad.l + 10, pad.t + 24); return; }
  const t0 = pts[0].ts, t1 = pts[pts.length - 1].ts;
  const X = (t) => pad.l + (iw * (t - t0)) / Math.max(1, t1 - t0);
  const Y = (v) => pad.t + ih * (1 - Math.min(100, Math.max(0, v)) / 100);
  const col = { critical: css("--danger"), high: css("--warning"), moderate: css("--caution"), low: css("--safe") };
  for (const p of d.analysis.risk_periods) { ctx.fillStyle = col[p.level] || css("--danger"); ctx.fillRect(X(p.start), 2, Math.max(3, X(p.end) - X(p.start)), 6); }
  for (const ev of d.events) {
    const a = X(ev.started_at), b = X(ev.ended_at || t1);
    ctx.globalAlpha = 0.2; ctx.fillStyle = col[ev.risk_level] || css("--caution"); ctx.fillRect(a, pad.t, Math.max(2, b - a), ih); ctx.globalAlpha = 1;
  }
  const hasOpen = pts.some((p) => p.openness !== null && p.openness !== undefined);
  line(ctx, pts.map((p) => (hasOpen ? (p.openness === null ? null : [X(p.ts), Y(p.openness * 80)]) : (p.ear === null ? null : [X(p.ts), Y(p.ear * 250)]))), css("--info"), 1.1);
  line(ctx, pts.map((p) => (p.fatigue_index === null ? null : [X(p.ts), Y(p.fatigue_index)])), css("--danger"), 1.6);
  line(ctx, pts.map((p) => (p.attention === null ? null : [X(p.ts), Y(p.attention)])), css("--safe"), 2);
  ctx.fillStyle = css("--ink-3"); ctx.fillText(fmt.time(t0), pad.l, h - 4); ctx.fillText(fmt.time(t1), w - pad.r - 64, h - 4);
}

/* ======================================================== safety net */
async function loadSafety() {
  let info, contacts;
  try { [info, contacts] = await Promise.all([api("/api/emergency"), api("/api/emergency/contacts")]); }
  catch (err) { $("#contact-msg").textContent = err.message; return; }
  $("#cd-s").textContent = Math.round(info.status.countdown_s);
  $("#contact-count").textContent = contacts.length ? `${contacts.length} of 10` : "";
  const ul = $("#contacts");
  ul.innerHTML = contacts.length ? "" : `<li class="empty" style="background:none">No contacts yet. Add someone who can check on you.</li>`;
  for (const c of contacts) {
    const li = document.createElement("li");
    li.innerHTML = `<span class="avatar"></span><span class="info"><b></b><small></small></span><button type="button" data-a="edit">Edit</button><button type="button" data-a="del">Remove</button>`;
    $(".avatar", li).textContent = (c.name || "?").trim()[0].toUpperCase();
    $("b", li).textContent = c.name + (c.relation ? ` · ${c.relation}` : "");
    $("small", li).textContent = [c.ntfy_topic && `ntfy: ${c.ntfy_topic}`, c.phone && `phone ${c.phone}`, c.email].filter(Boolean).join("  ·  ");
    $("[data-a=edit]", li).addEventListener("click", () => editContact(c));
    $("[data-a=del]", li).addEventListener("click", async () => {
      if (!confirm(`Remove ${c.name} from your emergency contacts?`)) return;
      try { await api(`/api/emergency/contacts/${c.id}`, { method: "DELETE" }); loadSafety(); } catch (err) { $("#contact-msg").textContent = err.message; }
    });
    ul.append(li);
  }
  const names = { ntfy: "Push notification (ntfy)", webhook: "Webhook (Slack, Discord, Teams…)", email: "Email", sms: "SMS (Twilio, paid)", telegram: "Telegram (free)" };
  $("#channels").innerHTML = info.channels.map((ch) => `<li><span>${names[ch.channel] || esc(ch.channel)}</span>
      <span class="pill ${ch.configured ? "ok" : "no"}">${ch.configured ? "Ready" : "Not set up"}</span>
      <small>${ch.configured ? (ch.contacts === null ? "Sends one message per alert" : `${ch.contacts} contact${ch.contacts === 1 ? "" : "s"} reachable`) : esc(ch.status)}</small></li>`).join("");
  const capNames = { hazard_lights: "Hazard lights", controlled_slowdown: "Controlled slowdown", vehicle_speed: "Vehicle speed" };
  $("#vehicle-caps").innerHTML = Object.entries(info.vehicle.capabilities).map(([k, v]) => `<li><span>${capNames[k] || esc(k)}</span>
      <span class="pill ${v.available ? "ok" : "no"}">${v.available ? "Connected" : "Not available"}</span><small>${esc(v.reason || "")}</small></li>`).join("");
  const stageText = { session: "Drive", countdown: "Countdown started", cancelled: "Countdown cancelled", notify: "Alert sent", test: "Test alert",
    all_clear: "All-clear", vehicle: "Vehicle action", sos: "SOS pressed", rehearsal: "Rehearsal (test video, nothing sent)" };
  $("#elog").innerHTML = info.log.length ? info.log.map((r) => `<li><time>${new Date(r.ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</time>
      <span class="${r.ok === 0 ? "bad" : ""}">${esc(stageText[r.stage] || r.stage)}${r.channel ? ` · ${esc(r.channel)}` : ""}${r.target ? ` → ${esc(r.target)}` : ""}${r.detail ? ` · ${esc(r.detail)}` : ""}</span></li>`).join("")
    : `<li class="empty">Nothing yet.</li>`;
  renderLocation();
  renderListen();
}
function editContact(c) {
  $("#c-id").value = c.id; $("#c-name").value = c.name; $("#c-relation").value = c.relation || ""; $("#c-phone").value = c.phone || "";
  $("#c-email").value = c.email || ""; $("#c-topic").value = c.ntfy_topic || ""; $("#c-telegram").value = c.telegram_chat_id || "";
  $("#c-save").textContent = "Save contact"; $("#c-cancel").hidden = false; $("#c-name").focus();
}
function resetContactForm() { $("#contact-form").reset(); $("#c-id").value = ""; $("#c-save").textContent = "Add contact"; $("#c-cancel").hidden = true; }
$("#c-cancel").addEventListener("click", resetContactForm);
$("#contact-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = { name: $("#c-name").value, relation: $("#c-relation").value, phone: $("#c-phone").value, email: $("#c-email").value, ntfy_topic: $("#c-topic").value, telegram_chat_id: $("#c-telegram").value };
  const id = $("#c-id").value;
  try {
    await postJSON(id ? `/api/emergency/contacts/${id}` : "/api/emergency/contacts", body, id ? "PUT" : "POST");
    $("#contact-msg").textContent = id ? "Contact saved." : "Contact added."; resetContactForm(); loadSafety();
  } catch (err) { $("#contact-msg").textContent = err.message; }
});
$("#btn-test").addEventListener("click", async () => {
  const msg = $("#contact-msg"); msg.textContent = "Sending a test alert…";
  try {
    const r = await postJSON("/api/emergency/test");
    const ok = r.results.filter((x) => x.ok).length;
    msg.textContent = r.results.length ? `Test delivered on ${ok} of ${r.results.length} channel${r.results.length > 1 ? "s" : ""}.` + (ok < r.results.length ? " See recent activity for errors." : "")
      : "No channel could reach your contacts. Add an ntfy topic to a contact.";
  } catch (err) { msg.textContent = err.message; }
  loadSafety();
});

/* ========================================================== settings */
const SETTINGS_META = {
  adaptive: { title: "Adaptive eye detection", lead: "Learns each driver's own open and closed eye levels instead of one fixed threshold.", fields: {
    enabled: ["Adapt to the driver's eyes", "Off = fixed EAR thresholds below"],
    closed_fraction: ["Closed below (0–1 of own range)", "0.5 = halfway between your closed and open eye"],
    open_fraction: ["Open again above (0–1)", "Hysteresis prevents flicker"],
    blendshape_weight: ["Weight of learned blink score (0–1)", "Fused with eye geometry"],
    pitch_compensation: ["Looking-down compensation (0–1)", ""],
    history_s: ["Learn from the last (s)", ""],
    min_samples: ["Samples before adapting", "At 10 per second"],
    max_drift: ["Max drift from calibration (0–1)", "Stops drowsiness becoming 'normal'"],
    auto_pose_baseline: ["Learn forward head pose", "When not calibrated"],
    low_light_enhance: ["Low-light enhancement", "Contrast boost for dark frames"],
    low_light_luma: ["Boost below brightness (0–255)", ""],
  } },
  prediction: { title: "Fatigue prediction", lead: "Compares the last minute with your own normal pattern and fits the trend.", fields: {
    enabled: ["Predict rising fatigue", ""],
    baseline_s: ["Learn normal pattern over (s)", "Calm driving only"],
    trend_window_s: ["Trend window (s)", ""],
    rising_slope: ["Rising above (points / min)", ""],
    warn_score: ["Early warning above score", ""],
    drowsy_score: ["Drowsy level for the estimate", ""],
    min_confidence: ["Minimum trend confidence (0–1)", ""],
    confirm_s: ["Must persist for (s)", "Prevents flapping alerts"],
    nod_deg: ["Head nod threshold (°)", ""],
  } },
  drowsiness: { title: "Drowsiness", fields: {
    prolonged_closure_s: ["Eyes-closed alarm after (s)", ""],
    blink_max_s: ["Longest normal blink (s)", "Longer closures count as long blinks"],
    window_s: ["Rolling window (s)", "For PERCLOS, blinks and yawns"],
    perclos_threshold: ["PERCLOS warning level (0–1)", ""],
    long_blinks_threshold: ["Long blinks per window for warning", ""],
    mar_yawn: ["Yawn when mouth ratio above", ""],
    yawn_min_s: ["Minimum yawn length (s)", ""],
    yawns_threshold: ["Yawns per window for warning", ""],
    warning_recovery_s: ["Warning clears after calm for (s)", ""],
    ear_closed: ["Fixed: eye closed below EAR", "Used only with adaptive detection off"],
    ear_open: ["Fixed: eye open again above EAR", ""],
  } },
  alerts: { title: "Alerts", fields: {
    emergency_closure_s: ["Emergency after eyes closed (s)", "Starts the 'Are you OK?' countdown"],
    unresponsive_after_s: ["Emergency after unanswered critical alarm (s)", ""],
    escalate_after_s: ["Warning → critical after (s)", ""],
    fatigue_escalate_index: ["Fatigue advisory → warning above index", ""],
    ramp_s: ["Alarm reaches full volume after (s)", ""],
    cooldown_s: ["Repeat warning alarm no sooner than (s)", "Critical alarms are never held back"],
    merge_gap_s: ["Join interruptions shorter than (s)", ""],
    ack_silence_s: ["'I'm alert' mutes for (s)", "Emergencies are never muted"],
    browser_audio: ["Alarm sound in browser", ""],
    voice_prompts: ["Spoken prompts", ""],
    server_audio: ["Also beep on this computer", ""],
  } },
  distraction: { title: "Looking away", fields: {
    yaw_threshold_deg: ["Left/right turn limit (°)", "Relative to your forward pose"],
    pitch_threshold_deg: ["Up/down tilt limit (°)", ""],
    looking_away_s: ["Alarm after turned for (s)", "Brief glances are ignored"],
    recovery_s: ["Clears after forward for (s)", ""],
    recovery_ratio: ["Back to forward within × limit", ""],
    smoothing_alpha: ["Angle smoothing (0–1)", "1 = no smoothing"],
    max_reprojection_error_px: ["Reject pose if fit error above (px)", ""],
  } },
  recovery: { title: "Recovery", lead: "Alarms stop at once; the risk level waits for sustained normal driving.", fields: {
    fatigue_s: ["After fatigue / eye closure (s)", ""],
    emergency_s: ["After an emergency (s)", ""],
    distraction_s: ["After looking away / phone (s)", ""],
    max_blink_s: ["Closure longer than (s) restarts it", ""],
  } },
  phone: { title: "Phone detection", fields: {
    enabled: ["Phone detection", "Takes effect after restart"],
    score_threshold: ["Minimum confidence (0–1)", ""],
    detect_every_n_frames: ["Run detector every N frames", "Higher = faster, slower to react"],
    window: ["Look at last N detector runs", ""],
    min_hits: ["…phone needed in at least", ""],
    clear_s: ["Clears after no phone for (s)", ""],
  } },
  incidents: { title: "Incident snapshots", fields: {
    capture_snapshots: ["Capture incident snapshots", "One image when an incident starts or escalates"],
    save_raw_frames: ["Also keep un-annotated frames", "For ML datasets; contains your face"],
    max_per_session: ["Max snapshots per session", ""],
    jpeg_quality: ["JPEG quality (1–100)", ""],
  } },
  emergency: { title: "Emergency workflow", fields: {
    enabled: ["Emergency countdown and contact alerts", ""],
    countdown_s: ["Countdown before alerting (s)", ""],
    auto_cancel_recovery_s: ["Cancel if attentive again for (s)", ""],
    redispatch_cooldown_s: ["Don't re-alert contacts within (s)", ""],
    share_location: ["Include GPS location", "Only if the browser shares it"],
    emergency_number: ["Emergency number shown", "Never dialled automatically"],
    ntfy_server: ["ntfy server", ""],
    webhook_url: ["Webhook URL (optional)", "Slack, Discord, Teams, Home Assistant…"],
  } },
};

/* ----------------------------------------------------------- privacy */
const kb = (b) => (b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : b >= 1e6 ? `${(b / 1e6).toFixed(1)} MB` : `${Math.round(b / 1e3)} kB`);
async function loadPrivacy() {
  let o;
  try { o = await api("/api/privacy"); } catch (err) { $("#priv-msg").textContent = err.message; return; }
  const c = o.counts;
  $("#priv-local").textContent = o.local_only ? "Local only" : `Reachable on ${o.host}`;
  $("#priv-local").className = `pill ${o.local_only ? "ok" : "warn"}`;
  $("#priv-counts").innerHTML = [["Sessions", c.sessions], ["Lab sessions", c.simulated_sessions], ["Incidents", c.incidents],
    ["Snapshots / clips", `${c.snapshots} / ${c.clips}`], ["Measurements", c.measurements], ["Profiles / contacts", `${c.profiles} / ${c.contacts}`],
    ["Database", kb(o.bytes.database)], ["Images & clips", kb(o.bytes.media)], ["Uploaded videos", kb(o.bytes.uploads)]]
    .map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  $("#priv-leaves").innerHTML = o.leaves_computer.map((x) => `<li>${esc(x)}</li>`).join("");
  $("#priv-days").value = o.retention_days;
}
$("#priv-save").addEventListener("click", async () => {
  const days = Math.max(0, Math.round(Number($("#priv-days").value) || 0));
  try {
    await postJSON("/api/settings", { privacy: { retention_days: days } }, "PUT");
    const r = await postJSON("/api/privacy/apply-retention");
    $("#priv-msg").textContent = days ? `Keeping ${days} days. Deleted ${r.deleted} older session${r.deleted === 1 ? "" : "s"}.` : "Sessions are kept until you delete them.";
    loadPrivacy();
  } catch (err) { $("#priv-msg").textContent = err.message; }
});
$("#priv-sim").addEventListener("click", async () => {
  try { const r = await postJSON("/api/privacy/delete-simulated"); $("#priv-msg").textContent = `Deleted ${r.deleted} Lab session${r.deleted === 1 ? "" : "s"}.`; loadPrivacy(); }
  catch (err) { $("#priv-msg").textContent = err.message; }
});
$("#priv-all").addEventListener("click", () => { $("#priv-form").hidden = false; $("#pd-confirm").focus(); });
$("#pd-cancel").addEventListener("click", () => { $("#priv-form").hidden = true; });
$("#priv-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = { sessions: $("#pd-sessions").checked, profiles: $("#pd-profiles").checked, contacts: $("#pd-contacts").checked,
                 uploads: $("#pd-uploads").checked, confirm: $("#pd-confirm").value.trim() };
  try {
    const r = await postJSON("/api/privacy/delete-all", body);
    $("#priv-msg").textContent = "Deleted: " + Object.entries(r.deleted).map(([k, v]) => `${v} ${k}`).join(", ") + ".";
    $("#priv-form").hidden = true; $("#pd-confirm").value = ""; loadPrivacy(); loadProfiles();
  } catch (err) { $("#priv-msg").textContent = err.message; }
});

/* ---------------------------------------------------------- insights */
async function loadInsights() {
  const drv = $("#ins-driver").value, days = $("#ins-days").value;
  const qs = `?driver=${encodeURIComponent(drv)}&days=${days}`;
  $("#ins-csv").href = `/api/analytics.csv${qs}`;
  let d;
  try { d = await api(`/api/analytics${qs}`); } catch (err) { $("#ins-text").innerHTML = `<li>${esc(err.message)}</li>`; return; }
  const sel = $("#ins-driver");
  const opts = ["", ...d.drivers];
  if (sel.options.length !== opts.length) sel.innerHTML = opts.map((x) => `<option value="${esc(x)}">${x ? esc(x) : "All drivers"}</option>`).join("");
  sel.value = drv;
  const t = d.totals;
  $("#ins-kpis").innerHTML = d.sessions.length ? [
    [t.sessions, "Sessions"], [`${t.driving_hours} h`, "Monitored driving"], [t.avg_safety ?? "—", "Average safety score"],
    [t.incidents_per_hour ?? "—", "Incidents per hour"], [t.microsleeps, "Possible microsleeps"],
    [d.fatigue_onset_min === null ? "—" : `${Math.round(d.fatigue_onset_min)} min`, "Typical fatigue onset"]]
    .map(([v, k]) => `<div class="stat"><b>${v}</b><span>${k}</span></div>`).join("") : "";
  $("#ins-text").innerHTML = d.insights.map((x) => `<li>${esc(x)}</li>`).join("");
  $("#ins-trend").textContent = d.trend ? `trend: ${d.trend.direction}` : "";
  $("#ins-repeat").innerHTML = d.repeated.length ? `<table class="resp-table"><thead><tr><th>Problem</th><th>Times</th><th>Sessions</th></tr></thead><tbody>${
    d.repeated.map((r) => `<tr><td>${esc(r.label)}</td><td>${r.count}</td><td>${r.sessions} of ${d.sessions.length} (${Math.round(r.share_of_sessions * 100)}%)</td></tr>`).join("")}</tbody></table>`
    : `<p class="empty">No incidents in this period.</p>`;
  $("#ins-alerts").innerHTML = d.alert_effectiveness.length ? `<table class="resp-table"><thead><tr><th>Alert</th><th>Count</th><th>Ignored</th><th>Median response</th><th>Improved</th></tr></thead><tbody>${
    d.alert_effectiveness.map((r) => `<tr><td>${esc(r.label)}</td><td>${r.alerts}</td><td class="${r.ignored_pct >= 30 ? "bad-t" : ""}">${r.ignored_pct ?? "—"}%</td><td>${r.median_response_s === null ? "—" : r.median_response_s + " s"}</td><td>${r.improved_pct === null ? "—" : r.improved_pct + "%"}</td></tr>`).join("")}</tbody></table>`
    : `<p class="empty">Alert responses are recorded from now on.</p>`;
  insightsData = d; drawInsights(d);
}
let insightsData = null;
function drawInsights(d) {
  const col = (v) => (v >= 75 ? css("--danger") : v >= 55 ? css("--warning") : v >= 30 ? css("--caution") : css("--safe"));
  let cv = $("#ins-risk");
  if (cv.clientWidth) {
    const { ctx, w, h } = setupCanvas(cv);
    const pad = { l: 30, r: 6, t: 8, b: 20 }, iw = w - pad.l - pad.r, ih = h - pad.t - pad.b;
    grid(ctx, pad, w, h, ["100", "75", "50", "25", "0"]);
    const n = d.sessions.length, bw = n ? Math.min(28, (iw / n) * 0.7) : 0;
    d.sessions.forEach((s, i) => {
      const x = pad.l + (iw * (i + 0.5)) / n - bw / 2, y = pad.t + ih * (1 - s.safety / 100);
      ctx.fillStyle = col(s.risk_score); ctx.fillRect(x, y, bw, pad.t + ih - y);
    });
    if (n) { ctx.fillStyle = css("--ink-3"); ctx.fillText(fmt.date(d.sessions[0].started_at), pad.l, h - 4);
      if (n > 1) ctx.fillText(fmt.date(d.sessions[n - 1].started_at), w - pad.r - 110, h - 4); }
    else ctx.fillText("No sessions in this period.", pad.l + 10, pad.t + 24);
  }
  cv = $("#ins-tod");
  if (cv.clientWidth) {
    const { ctx, w, h } = setupCanvas(cv);
    const pad = { l: 30, r: 6, t: 8, b: 20 }, iw = w - pad.l - pad.r, ih = h - pad.t - pad.b;
    const max = Math.max(1, ...d.time_of_day.map((t) => t.per_hour || 0));
    grid(ctx, pad, w, h, [String(Math.round(max)), "", "", "", "0"]);
    d.time_of_day.forEach((t, i) => {
      const x = pad.l + (iw * i) / 24 + 1, bw = iw / 24 - 2;
      if (t.driving_min > 0) { ctx.fillStyle = css("--deck-2"); ctx.fillRect(x, pad.t, bw, ih); }
      if (t.per_hour) { const y = pad.t + ih * (1 - t.per_hour / max); ctx.fillStyle = css("--warning"); ctx.fillRect(x, y, bw, pad.t + ih - y); }
      if (i % 3 === 0) { ctx.fillStyle = css("--ink-3"); ctx.fillText(String(i).padStart(2, "0"), x, h - 4); }
    });
  }
}
$("#ins-driver").addEventListener("change", loadInsights);
$("#ins-days").addEventListener("change", loadInsights);
window.addEventListener("resize", () => { if (insightsData) drawInsights(insightsData); });

async function loadProfiles() {
  let rows = [];
  try { rows = await api("/api/profiles"); } catch { /* keep empty */ }
  $("#profile-count").textContent = rows.length ? `${rows.length} saved` : "";
  const ul = $("#profiles");
  ul.innerHTML = rows.length ? "" : `<li class="empty" style="background:none">No profiles yet. Enter a driver name before starting a session.</li>`;
  for (const p of rows) {
    const li = document.createElement("li");
    li.innerHTML = `<span><b></b><small></small></span><button type="button">Forget</button>`;
    $("b", li).textContent = p.name;
    $("small", li).textContent = `${p.sessions} session${p.sessions === 1 ? "" : "s"}${p.calibrated ? " · calibrated" : ""} · updated ${fmt.date(p.updated)}`;
    $("button", li).addEventListener("click", async () => {
      if (!confirm(`Forget everything learned about ${p.name}? Their sessions stay in Review.`)) return;
      try { await api(`/api/profiles/${encodeURIComponent(p.key)}`, { method: "DELETE" }); loadProfiles(); } catch (err) { toast(err.message); }
    });
    ul.append(li);
  }
}

async function loadSettings() {
  loadProfiles();
  loadPrivacy();
  const form = $("#settings-form");
  let data;
  try { data = await api("/api/settings"); } catch (err) { $("#settings-msg").textContent = err.message; return; }
  form.innerHTML = "";
  for (const [section, meta] of Object.entries(SETTINGS_META)) {
    const fs = document.createElement("fieldset");
    fs.innerHTML = `<legend></legend>`; $("legend", fs).textContent = meta.title;
    if (meta.lead) { const p = document.createElement("p"); p.className = "lead"; p.textContent = meta.lead; fs.append(p); }
    const values = data[section] || {};
    for (const [key, [label, help]] of Object.entries(meta.fields)) {
      const value = values[key];
      if (value === undefined) continue;
      const id = `set-${section}-${key}`;
      const row = document.createElement("div");
      row.className = typeof value === "string" ? "row wide" : "row";
      row.innerHTML = `<label for="${id}"></label><input id="${id}" data-section="${section}" data-key="${key}">`;
      $("label", row).textContent = label;
      if (help) { const sm = document.createElement("small"); sm.textContent = help; $("label", row).append(sm); }
      const input = $("input", row);
      if (typeof value === "boolean") { input.type = "checkbox"; input.checked = value; }
      else if (typeof value === "string") { input.type = "text"; input.value = value; }
      else { input.type = "number"; input.step = Number.isInteger(value) ? "1" : "0.01"; input.min = "0"; input.value = value; }
      fs.append(row);
    }
    form.append(fs);
  }
  renderSensitivity(data);
}

/* Sensitivity: three presets over the handful of thresholds people actually feel.
   Every other number stays under "Advanced settings". */
const PRESETS = {
  relaxed: { drowsiness: { prolonged_closure_s: 2, perclos_threshold: 0.2, long_blinks_threshold: 4, yawns_threshold: 4 },
    distraction: { yaw_threshold_deg: 35, looking_away_s: 3 }, phone: { min_hits: 5 }, prediction: { warn_score: 45 }, alerts: { cooldown_s: 15 } },
  balanced: { drowsiness: { prolonged_closure_s: 1.5, perclos_threshold: 0.15, long_blinks_threshold: 3, yawns_threshold: 3 },
    distraction: { yaw_threshold_deg: 30, looking_away_s: 2 }, phone: { min_hits: 4 }, prediction: { warn_score: 35 }, alerts: { cooldown_s: 10 } },
  strict: { drowsiness: { prolonged_closure_s: 1, perclos_threshold: 0.12, long_blinks_threshold: 2, yawns_threshold: 2 },
    distraction: { yaw_threshold_deg: 25, looking_away_s: 1.5 }, phone: { min_hits: 3 }, prediction: { warn_score: 28 }, alerts: { cooldown_s: 8 } },
};
const QUICK = [["alerts", "browser_audio", "Alarm sound"], ["alerts", "voice_prompts", "Spoken prompts"],
  ["phone", "enabled", "Phone detection", "Applies from the next drive"], ["prediction", "enabled", "Fatigue prediction", "Warns before you feel tired"]];
const presetOf = (data) => Object.keys(PRESETS).find((name) => Object.entries(PRESETS[name])
  .every(([sec, vals]) => Object.entries(vals).every(([k, v]) => Math.abs((data[sec] || {})[k] - v) < 1e-6))) || null;

function renderSensitivity(data) {
  const cur = presetOf(data);
  $$("#sens [data-preset]").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.preset === cur)));
  $("#sens-pill").hidden = !!cur;
  const d = data.drowsiness, x = data.distraction;
  $("#sens-detail").innerHTML = `<li>Eyes closed alarm after <b>${d.prolonged_closure_s} s</b></li><li>Looking away alarm after <b>${x.looking_away_s} s</b></li><li>Head turn limit <b>${x.yaw_threshold_deg}°</b></li>`;
  const box = $("#quick");
  box.innerHTML = "";
  for (const [sec, key, label, help] of QUICK) {
    const row = document.createElement("label");
    row.className = "toggle";
    row.innerHTML = `<span><b></b>${help ? "<small></small>" : ""}</span><input type="checkbox" role="switch"><i aria-hidden="true"></i>`;
    $("b", row).textContent = label;
    if (help) $("small", row).textContent = help;
    const input = $("input", row);
    input.checked = !!(data[sec] || {})[key];
    input.addEventListener("change", () => applySettingsPatch({ [sec]: { [key]: input.checked } }, `${label} ${input.checked ? "on" : "off"}.`));
    box.append(row);
  }
}
async function applySettingsPatch(body, message) {
  const msg = $("#sens-msg");
  try {
    await postJSON("/api/settings", body, "PUT");
    if (body.alerts && "voice_prompts" in body.alerts) alarm.voice = body.alerts.voice_prompts;
    msg.textContent = message;
    loadSettings();
  } catch (err) { msg.textContent = err.message; }
}
$$("#sens [data-preset]").forEach((b) => b.addEventListener("click", () =>
  applySettingsPatch(PRESETS[b.dataset.preset], `${b.querySelector("b").textContent} sensitivity applied.`)));
$("#btn-save-settings").addEventListener("click", async () => {
  const body = {};
  $$("#settings-form input").forEach((i) => {
    (body[i.dataset.section] ||= {})[i.dataset.key] = i.type === "checkbox" ? i.checked : i.type === "text" ? i.value : Number(i.value);
  });
  const msg = $("#settings-msg");
  try { await postJSON("/api/settings", body, "PUT"); msg.textContent = "Settings saved and applied."; alarm.voice = body.alerts.voice_prompts; }
  catch (err) { msg.textContent = err.message; }
});
api("/api/settings").then((d) => { alarm.voice = d.alerts.voice_prompts; }).catch(() => {});
api("/api/emergency/contacts").catch(() => {});

connect();
reloadFeed();   // started from JS so the page's load event is not held open by the stream

/* Fixed left columns (Safety net contacts, Settings menu): the wheel over them
   scrolls the right-hand column, as if the whole page were scrolling. */
for (const [l, r] of [[".safety > .panel", ".safety .side"], ["#tab-settings .subnav", "#tab-settings .set-body"]]) {
  const left = $(l), side = $(r);
  if (!left || !side) continue;
  left.addEventListener("wheel", (e) => {
    if (left.scrollHeight > left.clientHeight + 1 || getComputedStyle(side).overflowY !== "auto") return;
    side.scrollBy({ top: e.deltaY }); e.preventDefault();
  }, { passive: false });
}

addEventListener("resize", () => {
  const cur = $(".tab.active");
  document.documentElement.classList.toggle("fixed-page", !!cur && ["tab-safety", "tab-review", "tab-settings"].includes(cur.id) && innerWidth > 1000);
});
