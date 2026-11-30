// app.js - Aperta live: camera, frame loop, UI, alarms, history, safety net.
import { LABELS, LEFT_EYE, MESSAGES, RIGHT_EYE } from "./core.js";
import { Monitor } from "./engine.js";
import { Store } from "./store.js";

const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtDur = (s) => (s < 60 ? `${Math.round(s)} s` : s < 3600 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`);
const clock = (ms) => new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const LEVEL_TEXT = { advisory: "Early signs of fatigue", warning: "Attention needed", critical: "Danger — respond now", emergency: "Driver unresponsive" };

const store = new Store();
const ui = {
  video: $("#video"), overlay: $("#overlay"), wrap: $("#video-wrap"), loadMsg: $("#load-msg"),
};
let vision = null;
let session = null;          // { monitor, live, source, driver, startWall, stream, fileUrl, ... }

// ------------------------------------------------------------------ tabs
for (const tab of document.querySelectorAll(".tab")) {
  tab.addEventListener("click", () => showTab(tab.dataset.tab));
}
function showTab(name) {
  for (const t of document.querySelectorAll(".tab")) { const on = t.dataset.tab === name; t.classList.toggle("active", on); t.setAttribute("aria-selected", on); }
  for (const p of document.querySelectorAll(".tab-panel")) p.hidden = p.id !== `tab-${name}`;
  if (name === "history") renderHistory();
  if (name === "safety") renderSafety();
}

// ------------------------------------------------------------- loading
async function ensureVision() {
  if (vision) return vision;
  const { Vision } = await import("./vision.js");
  const v = new Vision();
  await v.load((msg) => { ui.loadMsg.textContent = msg; });
  vision = v;
  return vision;
}

function setBusy(on, msg = "") {
  for (const b of [$("#btn-camera"), $(".file-btn")]) { b.toggleAttribute("disabled", on); b.style.pointerEvents = on ? "none" : ""; }
  ui.loadMsg.classList.remove("err");
  ui.loadMsg.textContent = msg;
}
function fail(msg) { setBusy(false); ui.loadMsg.classList.add("err"); ui.loadMsg.textContent = msg; }

$("#driver").value = store.prefs().driver || "";
$("#btn-camera").addEventListener("click", async () => {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return fail("This browser cannot access a camera (needs HTTPS and a modern browser).");
  setBusy(true, "Asking for camera permission…");
  Audio.unlock();
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 30 } }, audio: false });
  } catch (e) {
    const why = e && e.name === "NotAllowedError" ? "Camera permission was denied. Allow it in the address bar and try again."
      : e && e.name === "NotFoundError" ? "No camera was found on this device." : `Camera error: ${e && e.message ? e.message : e}`;
    return fail(why);
  }
  try {
    await ensureVision();
  } catch (e) {
    stream.getTracks().forEach((t) => t.stop());
    return fail(`Could not load the vision models: ${e && e.message ? e.message : e}`);
  }
  ui.video.srcObject = stream;
  ui.video.removeAttribute("src");
  await start({ live: true, stream, source: "camera" });
});

$("#file").addEventListener("change", async (e) => {
  const f = e.target.files && e.target.files[0];
  e.target.value = "";
  if (!f) return;
  if (f.size > 2 * 1024 ** 3) return fail("That file is larger than 2 GB.");
  setBusy(true, "Loading video…");
  Audio.unlock();
  try { await ensureVision(); } catch (err) { return fail(`Could not load the vision models: ${err.message || err}`); }
  const url = URL.createObjectURL(f);
  ui.video.srcObject = null;
  ui.video.src = url;
  ui.video.loop = false;
  await start({ live: false, fileUrl: url, source: f.name.slice(0, 80) });
});

// --------------------------------------------------------------- session
async function start(opts) {
  try {
    await new Promise((res, rej) => {
      if (ui.video.readyState >= 1) return res();
      ui.video.onloadedmetadata = () => res();
      ui.video.onerror = () => rej(new Error("This video could not be decoded by the browser."));
      setTimeout(() => rej(new Error("Timed out waiting for video.")), 15000);
    });
    await ui.video.play();
  } catch (e) {
    stopMedia(opts);
    return fail(e.message || String(e));
  }
  const driver = ($("#driver").value || "Driver").trim().slice(0, 40) || "Driver";
  store.setPref("driver", driver === "Driver" ? "" : driver);
  const monitor = new Monitor();
  const profile = store.profile(driver);
  if (profile && profile.eyes) monitor.eyes.seed(profile.eyes.left, profile.eyes.right);
  if (profile && profile.pose) monitor.looking.setBaseline(profile.pose.yaw, profile.pose.pitch);
  session = { ...opts, driver, monitor, startWall: Date.now(), frames: 0, fpsT: performance.now(), fpsN: 0, fps: 0,
    lastUi: 0, lastVoice: {}, lastLevel: null, notifySent: false, ended: false };
  ui.wrap.classList.toggle("mirror", opts.live);
  $("#start").hidden = true;
  $("#live").hidden = false;
  setBusy(false);
  $("#chip-mode").textContent = opts.live ? "Live camera" : "Recorded video · rehearsal";
  WakeLock.on();
  if (opts.live && store.prefs().shareLocation) Geo.watch();
  logSafety(opts.live ? "Session started (camera)" : `Session started (video: ${opts.source})`);
  loop();
}

function stopMedia(opts) {
  if (opts && opts.stream) opts.stream.getTracks().forEach((t) => t.stop());
  if (opts && opts.fileUrl) URL.revokeObjectURL(opts.fileUrl);
  ui.video.pause();
  ui.video.srcObject = null;
  ui.video.removeAttribute("src");
}

function stop(reason = "stopped") {
  if (!session || session.ended) return;
  session.ended = true;
  const s = session;
  const t = mediaTime();
  const summary = s.monitor.finish(t, Date.now());
  const learned = s.monitor.eyes.learnedOpen();
  if (s.live && s.driver !== "Driver" && learned) {
    store.saveProfile(s.driver, { eyes: learned, pose: s.monitor.looking.baseline });
  }
  const durationS = (Date.now() - s.startWall) / 1000;
  if (durationS >= 3) {
    store.addSession({
      id: s.startWall, driver: s.driver, source: s.live ? "camera" : s.source, live: s.live,
      start: s.startWall, end: Date.now(), durationS, summary, incidents: s.monitor.incidents, timeline: s.monitor.timeline,
    });
  }
  stopMedia(s);
  Audio.set(null, 0);
  WakeLock.off();
  Geo.stop();
  session = null;
  document.body.dataset.risk = "idle";
  $("#emergency").hidden = true;
  $("#live").hidden = true;
  $("#start").hidden = false;
  ui.loadMsg.classList.remove("err");
  ui.loadMsg.textContent = durationS >= 3 ? `Session saved (${reason}). See History for the report.` : "";
  logSafety(`Session ${reason}`);
}

$("#btn-stop").addEventListener("click", () => stop("stopped"));
$("#btn-calibrate").addEventListener("click", () => { if (session) session.monitor.startCalibration(mediaTime(), 4); });
$("#btn-ack").addEventListener("click", acknowledge);
$("#btn-ok").addEventListener("click", acknowledge);
$("#btn-sos").addEventListener("click", () => sos());
$("#btn-allclear").addEventListener("click", allClear);
window.addEventListener("keydown", (e) => {
  if (e.code === "Space" && session && !/INPUT|TEXTAREA|BUTTON/.test(document.activeElement.tagName)) { e.preventDefault(); acknowledge(); }
});
window.addEventListener("beforeunload", () => { if (session) stop("page closed"); });
document.addEventListener("visibilitychange", () => {
  if (document.hidden && session && session.live) Voice.say("Aperta can't watch you while this tab is hidden.", "hidden", 30);
});

function acknowledge() {
  if (!session) return;
  session.monitor.acknowledge(mediaTime());
  logSafety("Driver responded (I'm alert)");
}

function mediaTime() {
  if (!session) return 0;
  return session.live ? performance.now() / 1000 : ui.video.currentTime;
}

// ------------------------------------------------------------- frame loop
function loop() {
  if (!session || session.ended) return;
  const s = session;
  const v = ui.video;
  const schedule = () => {
    if (!session || session.ended) return;
    if ("requestVideoFrameCallback" in v) v.requestVideoFrameCallback(() => loop());
    else requestAnimationFrame(() => loop());
  };
  if (!s.live && v.ended) { stop("video ended"); return; }
  if (v.readyState >= 2 && !v.paused) {
    let a;
    try {
      a = vision.analyse(v, s.live ? performance.now() : v.currentTime * 1000);
    } catch (e) {
      console.error(e);
      a = { face: null, pose: null };
    }
    const t = mediaTime();
    const st = s.monitor.step(t, Date.now(), a);
    s.frames++; s.fpsN++;
    const now = performance.now();
    if (now - s.fpsT >= 1000) { s.fps = (s.fpsN * 1000) / (now - s.fpsT); s.fpsN = 0; s.fpsT = now; }
    draw(a, st);
    react(st);
    if (now - s.lastUi >= 100) { s.lastUi = now; render(st); }
  }
  schedule();
}

// ------------------------------------------------------------- overlay
function draw(a, st) {
  const c = ui.overlay, v = ui.video;
  if (c.width !== v.videoWidth || c.height !== v.videoHeight) { c.width = v.videoWidth || 640; c.height = v.videoHeight || 480; }
  const g = c.getContext("2d");
  g.clearRect(0, 0, c.width, c.height);
  if (a.landmarks) {
    const lm = a.landmarks;
    g.fillStyle = "rgba(141,180,255,.35)";
    for (let i = 0; i < 468; i += 4) g.fillRect(lm[i][0] - 1, lm[i][1] - 1, 2, 2);
    const closed = st.drowsy.eyesClosed;
    g.lineWidth = 2;
    g.strokeStyle = closed ? "#EE4B57" : "#39C2A5";
    for (const eye of [RIGHT_EYE, LEFT_EYE]) {
      g.beginPath();
      eye.forEach((i, k) => (k ? g.lineTo(lm[i][0], lm[i][1]) : g.moveTo(lm[i][0], lm[i][1])));
      g.closePath(); g.stroke();
    }
    g.strokeStyle = st.drowsy.yawning ? "#F0B13F" : "rgba(240,177,63,.6)";
    g.beginPath();
    [61, 82, 13, 312, 291, 317, 14, 87].forEach((i, k) => (k ? g.lineTo(lm[i][0], lm[i][1]) : g.moveTo(lm[i][0], lm[i][1])));
    g.closePath(); g.stroke();
  }
  if (a.phoneBox) {
    const b = a.phoneBox;
    g.strokeStyle = st.phone.active ? "#EE4B57" : "#F0B13F";
    g.lineWidth = 3;
    g.strokeRect(b.originX, b.originY, b.width, b.height);
  }
}

// ------------------------------------------------------- alarms & voice
function react(st) {
  const s = session;
  Audio.set(store.prefs().sound === false ? null : st.alarm, st.intensity);
  for (const tr of st.transitions) {
    if (tr.kind === "started" || tr.kind === "escalated") {
      const phrase = { PROLONGED_EYE_CLOSURE: "Wake up! Open your eyes.", LOOKING_AWAY: "Eyes on the road.",
        PHONE_DETECTED: "Put the phone down.", DROWSINESS_WARNING: "You seem tired. Please plan a break.",
        FACE_NOT_VISIBLE: "I can't see your face." }[tr.type];
      Voice.say(phrase, tr.type, tr.type === "PROLONGED_EYE_CLOSURE" ? 4 : 20);
    }
  }
  // emergency workflow
  const em = st.emergency;
  const box = $("#emergency");
  if (em.state === "countdown") {
    if (box.hidden) { Voice.say("Are you OK? Press the button or say nothing and your contacts will be alerted.", "em", 30); logSafety(`Emergency countdown started: ${LABELS[em.reason] || em.reason}`); }
    box.hidden = false;
    $("#em-title").textContent = "Are you OK?";
    $("#em-count").textContent = Math.ceil(em.remaining);
    $("#em-reason").textContent = `${LABELS[em.reason] || "No response to alarms"}.`;
    $("#em-msg").textContent = s.live ? "Your emergency contacts will be alerted when the countdown ends." : "Recorded video: this is a rehearsal — nobody will be alerted.";
    $("#btn-ok").hidden = false; $("#btn-allclear").hidden = true;
  } else if (em.state === "notified") {
    box.hidden = false;
    $("#em-count").textContent = "!";
    $("#btn-ok").hidden = true; $("#btn-allclear").hidden = false;
  } else if (!box.hidden) {
    box.hidden = true;
    if (em.event === "auto-cancel") logSafety("Countdown cancelled: driver attentive again");
  }
  if (em.event === "notify" || em.event === "cooldown") {
    if (!s.live) {
      $("#em-title").textContent = "Rehearsal";
      $("#em-msg").textContent = "Recorded video: in a live session your contacts would have been alerted now.";
      logSafety("Countdown expired on recorded video — rehearsal, nothing sent");
    } else if (em.event === "cooldown") {
      $("#em-title").textContent = "Contacts already alerted";
      $("#em-msg").textContent = "Your contacts were alerted less than 5 minutes ago.";
    } else {
      $("#em-title").textContent = "Alerting your contacts…";
      notifyContacts("emergency", LABELS[em.reason] || "no response to alarms");
    }
  }
}

function sos() {
  if (!session) return notifyContacts("sos", "the driver pressed SOS");
  session.monitor.emergency.sos(mediaTime());
  $("#emergency").hidden = false;
  $("#em-title").textContent = "Alerting your contacts…";
  $("#em-count").textContent = "SOS";
  if (session.live) notifyContacts("sos", "the driver pressed SOS");
  else $("#em-msg").textContent = "Recorded video: rehearsal — nobody was alerted.";
}

async function allClear() {
  if (session) session.monitor.emergency.allClear();
  $("#emergency").hidden = true;
  if (session && session.live) await notifyContacts("all_clear", "");
}

async function notifyContacts(kind, reason) {
  const contacts = store.contacts();
  const msgEl = $("#em-msg");
  if (!contacts.length) {
    const text = "No emergency contacts are set up. Call 112 yourself if help is needed.";
    if (msgEl) msgEl.textContent = text;
    logSafety(`${kind}: no contacts configured`);
    return [];
  }
  const driver = session ? session.driver : (store.prefs().driver || "The driver");
  const when = new Date().toLocaleString();
  const loc = Geo.last;
  const where = loc ? `Last known location: https://maps.google.com/?q=${loc.lat.toFixed(5)},${loc.lon.toFixed(5)} (±${Math.round(loc.acc)} m)` : "Location not shared.";
  const msg = kind === "test"
    ? { title: "Aperta test alert", body: `This is a TEST of the Aperta emergency contact for ${driver}, sent ${when}. No action is needed.`, urgent: false }
    : kind === "all_clear"
      ? { title: "Aperta: driver is OK", body: `${driver} confirmed they are OK at ${when}. No further action is needed.`, urgent: false }
      : { title: "Aperta EMERGENCY: driver unresponsive", urgent: true,
          body: `${driver} may be unresponsive while driving. Reason: ${reason}. Detected at ${when}.\n${where}\nTry calling them now. If you cannot reach them and believe they are in danger, call the emergency number (112) and give the location above.` };
  const results = await Promise.all(contacts.map(async (c) => {
    try {
      const r = await fetch(`https://ntfy.sh/${encodeURIComponent(c.topic)}`, {
        method: "POST", body: msg.body,
        headers: { Title: msg.title.replace(/[^\x20-\x7E]/g, "-"), Priority: msg.urgent ? "urgent" : "default", Tags: msg.urgent ? "rotating_light,car" : "car",
          ...(loc && msg.urgent ? { Click: `https://maps.google.com/?q=${loc.lat},${loc.lon}` } : {}) },
      });
      return { c, ok: r.ok, detail: `HTTP ${r.status}` };
    } catch (e) { return { c, ok: false, detail: e.message || "network error" }; }
  }));
  const sent = results.filter((r) => r.ok).length;
  for (const r of results) logSafety(`${kind} → ${r.c.name}: ${r.ok ? "delivered" : "FAILED"} (${r.detail})`, !r.ok);
  if (msgEl && kind !== "test") msgEl.textContent = `${sent} of ${results.length} contacts alerted.${sent < results.length ? " Some failed — call 112 if help is needed." : ""}`;
  return results;
}

// ------------------------------------------------------------------ render
function render(st) {
  const s = session;
  document.body.dataset.risk = st.risk.level;
  $("#safety").textContent = st.risk.safety ?? "—";
  $("#risk-level").textContent = st.risk.level;
  $("#risk-msg").textContent = st.current ? MESSAGES[st.current.type] : st.face ? "Monitoring — all clear" : "Looking for your face…";
  $("#chip-fps").textContent = `${s.fps.toFixed(0)} fps · ${vision.delegate}`;
  const why = $("#why");
  why.innerHTML = st.risk.factors.length
    ? st.risk.factors.filter((f) => f.points >= 0.5 || f.points < 0).map((f) => `<li><b>${f.points > 0 ? "+" : ""}${Math.round(f.points)}</b><span>${esc(f.label)}<small>${esc(f.detail)}</small></span></li>`).join("")
    : `<li class="muted">Nothing raising the risk right now.</li>`;
  const d = st.drowsy, e = st.eye;
  set("#m-open", e ? `${Math.round(100 * Math.min(1.2, e.openness))}%` : "—", d.eyesClosed);
  set("#m-closed", d.eyesClosed ? `${d.closureS.toFixed(1)} s` : "—", d.closureS >= 1);
  set("#m-perclos", d.coverage >= 0.5 ? `${(100 * d.perclos).toFixed(0)}%` : `${Math.round(d.coverage * 100)}% data`, d.perclos >= 0.15 && d.coverage >= 0.5);
  set("#m-bpm", d.blinksPerMin ? d.blinksPerMin.toFixed(0) : "—");
  set("#m-long", String(d.longBlinks), d.longBlinks >= 3);
  set("#m-yawns", String(d.yawns), d.yawns >= 3);
  set("#m-yaw", st.dist.reliable ? `${st.dist.yaw.toFixed(0)}°` : "—", Math.abs(st.dist.yaw) > 30);
  set("#m-pitch", st.dist.reliable ? `${st.dist.pitch.toFixed(0)}°` : "—", Math.abs(st.dist.pitch) > 20);
  set("#m-phone", st.phone.active ? "In view" : vision.phone ? "No" : "Off", st.phone.active);
  set("#m-fatigue", d.fatigue.toFixed(0), d.fatigue >= 75);
  const banner = $("#banner");
  if (st.level && st.level !== "emergency") {
    banner.hidden = false;
    $("#banner-text").textContent = `${LEVEL_TEXT[st.level] || ""}: ${st.current ? MESSAGES[st.current.type] : ""}${st.muted ? " (muted)" : ""}`;
  } else banner.hidden = true;
  const cal = st.calibration, calEl = $("#calib");
  if (cal && !cal.done) { calEl.hidden = false; $("#calib-s").textContent = `${Math.ceil(cal.remaining)} s`; }
  else if (cal && cal.done) { calEl.hidden = false; $("#calib-s").textContent = cal.ok ? "done ✓" : "failed — face not seen"; setTimeout(() => (calEl.hidden = true), 1800); }
  sparkline(s.monitor.timeline.slice(-60));
  const inc = s.monitor.incidents.slice(-8).reverse();
  $("#incidents").innerHTML = inc.length ? inc.map((i) => `<li><span class="lvl ${esc(i.peak)}">${esc(i.peak || "info")}</span><span>${esc(LABELS[i.type])} · ${i.durationS.toFixed(1)} s<small class="muted"> ${clock(i.start)}</small></span></li>`).join("")
    : `<li class="muted">Incidents appear here.</li>`;
}
function set(sel, text, hot = false) { const el = $(sel); el.textContent = text; el.parentElement.classList.toggle("hot", !!hot); }

function sparkline(points) {
  const svg = $("#spark");
  if (points.length < 2) { svg.innerHTML = ""; return; }
  const w = 300, h = 70;
  const path = points.map((p, i) => `${i ? "L" : "M"}${(i / (points.length - 1)) * w},${h - (p.risk / 100) * h}`).join(" ");
  svg.innerHTML = `<line x1="0" x2="${w}" y1="${h * 0.5}" y2="${h * 0.5}" stroke="#26334D" stroke-dasharray="3 3"/><path d="${path}" fill="none" stroke="var(--risk)" stroke-width="2"/>`;
}

// ---------------------------------------------------------------- history
function renderHistory() {
  const list = store.sessions();
  $("#sessions").innerHTML = list.length ? list.map((s) => `<li>
      <span class="lvl ${esc(s.summary.overall)}">${esc(s.summary.overall)} risk</span>
      <span class="meta"><b>${esc(s.driver)}</b> · ${new Date(s.start).toLocaleString()}
        <small>${fmtDur(s.durationS)} · ${s.summary.incidents} incident(s) · ${s.live ? "camera" : "video: " + esc(s.source)}</small></span>
      <button class="btn" data-a="report" data-id="${s.id}">Report</button>
      <button class="btn" data-a="json" data-id="${s.id}">JSON</button>
      <button class="btn" data-a="csv" data-id="${s.id}">CSV</button>
      <button class="btn ghost" data-a="del" data-id="${s.id}">Delete</button></li>`).join("")
    : `<li class="muted">No sessions yet. Start one on the Drive tab.</li>`;
}
$("#sessions").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-a]");
  if (!b) return;
  const s = store.session(Number(b.dataset.id));
  if (!s) return;
  if (b.dataset.a === "report") showReport(s);
  if (b.dataset.a === "json") download(`aperta_session_${s.id}.json`, JSON.stringify(s, null, 2), "application/json");
  if (b.dataset.a === "csv") download(`aperta_session_${s.id}.csv`, toCsv(s), "text/csv");
  if (b.dataset.a === "del" && confirm("Delete this session permanently?")) { store.deleteSession(s.id); $("#report").hidden = true; renderHistory(); }
});
$("#btn-export-all").addEventListener("click", () => download("aperta_all_sessions.json", JSON.stringify(store.sessions(), null, 2), "application/json"));
$("#btn-delete-all").addEventListener("click", () => {
  if (confirm("Delete ALL sessions, driver profiles and the safety log from this browser? This cannot be undone.")) { store.clearAll(); $("#report").hidden = true; renderHistory(); }
});

function toCsv(s) {
  const rows = [["time", "risk", "eye_openness", "perclos", "head_yaw", "fatigue", "face_visible", "alert_level"]];
  for (const p of s.timeline) rows.push([new Date(p.t).toISOString(), p.risk, p.openness ?? "", p.perclos, p.yaw ?? "", p.fatigue, p.face ? 1 : 0, p.level]);
  return rows.map((r) => r.map((x) => `"${String(x).replace(/"/g, '""')}"`).join(",")).join("\n");
}
function download(name, text, type) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type }));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

function showReport(s) {
  const r = $("#report");
  const m = s.summary;
  const tl = s.timeline;
  let chart = "";
  if (tl.length > 1) {
    const w = 1000, h = 160, t0 = tl[0].t, span = Math.max(1, tl[tl.length - 1].t - t0);
    const pts = tl.map((p) => `${((p.t - t0) / span) * w},${h - (p.risk / 100) * h}`).join(" ");
    const marks = s.incidents.map((i) => `<line x1="${((i.start - t0) / span) * w}" x2="${((i.start - t0) / span) * w}" y1="0" y2="${h}" stroke="#EE4B57" stroke-opacity=".5"/>`).join("");
    chart = `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">${marks}<polyline points="${pts}" fill="none" stroke="#8DB4FF" stroke-width="2"/></svg>
      <p class="muted">Risk score (0–100) over the session; red lines mark incidents.</p>`;
  }
  const recs = [];
  if (m.byType.PROLONGED_EYE_CLOSURE) recs.push("Eyes closed for 1.5 s or more was detected. Stop somewhere safe and rest — microsleeps are a strong sign of dangerous fatigue.");
  if (m.byType.DROWSINESS_WARNING) recs.push("Fatigue signs (PERCLOS, slow blinks or yawning) appeared. Take a 15–20 minute break; caffeine only helps briefly.");
  if (m.byType.LOOKING_AWAY) recs.push("Your head was turned away from the road repeatedly. Set navigation and music before you start.");
  if (m.byType.PHONE_DETECTED) recs.push("A phone was visible. Put it out of reach or in a mount with do-not-disturb on.");
  if (m.byType.FACE_NOT_VISIBLE) recs.push("Your face was often out of view. Re-position the camera so your whole face is visible.");
  if (!recs.length) recs.push("No incidents were recorded. Keep taking regular breaks — at least every 2 hours.");
  r.innerHTML = `<div class="row-head"><h2>Session report — ${esc(s.driver)}</h2><span class="spacer"></span>
      <button class="btn no-print" id="btn-print">Print / save as PDF</button></div>
    <p class="muted">${new Date(s.start).toLocaleString()} · ${fmtDur(s.durationS)} · ${s.live ? "live camera" : "recorded video: " + esc(s.source)}</p>
    <div class="stats">
      <div><small>Session risk</small><b>${m.sessionScore}</b><span class="lvl ${esc(m.overall)}">${esc(m.overall)}</span></div>
      <div><small>Incidents</small><b>${m.incidents}</b></div>
      <div><small>Average risk</small><b>${m.avgRisk}</b></div>
      <div><small>Blinks</small><b>${m.blinks}</b></div>
      <div><small>Long blinks</small><b>${m.longBlinks}</b></div>
      <div><small>Yawns</small><b>${m.yawns}</b></div>
    </div>
    ${chart}
    <h3>Incidents</h3>
    ${s.incidents.length ? `<table><thead><tr><th>Time</th><th>Type</th><th>Duration</th><th>Peak level</th><th>Severity</th></tr></thead><tbody>
      ${s.incidents.map((i) => `<tr><td>${clock(i.start)}</td><td>${esc(LABELS[i.type] || i.type)}</td><td>${i.durationS.toFixed(1)} s</td><td>${esc(i.peak)}</td><td><span class="lvl ${esc(i.risk ? i.risk.level : "")}">${i.risk ? i.risk.score : "—"}</span></td></tr>`).join("")}
      </tbody></table>` : `<p class="muted">No incidents.</p>`}
    <h3>Recommendations</h3><ul>${recs.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
    <p class="muted">Scores are transparent heuristics from visual indicators, not a validated crash-risk model. Aperta is a student prototype.</p>`;
  r.hidden = false;
  $("#btn-print").addEventListener("click", () => window.print());
  r.scrollIntoView({ behavior: "smooth" });
}

// ------------------------------------------------------------- safety net
function renderSafety() {
  const cs = store.contacts();
  $("#contacts").innerHTML = cs.length ? cs.map((c, i) => `<li><span><b>${esc(c.name)}</b> · ntfy: <code>${esc(c.topic)}</code></span><button class="btn ghost" data-i="${i}">Remove</button></li>`).join("")
    : `<li class="muted">No contacts yet.</li>`;
  const p = store.prefs();
  $("#share-loc").checked = !!p.shareLocation;
  $("#opt-voice").checked = p.voice !== false;
  $("#opt-sound").checked = p.sound !== false;
  const log = store.log();
  $("#elog").innerHTML = log.length ? log.slice(-30).reverse().map((l) => `<li><span class="muted">${clock(l.t)}</span><span class="${l.bad ? "lvl critical" : ""}">${esc(l.text)}</span></li>`).join("")
    : `<li class="muted">Nothing yet.</li>`;
}
$("#contacts").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-i]");
  if (b) { store.removeContact(Number(b.dataset.i)); renderSafety(); }
});
$("#contact-form").addEventListener("submit", (e) => {
  e.preventDefault();
  try {
    store.addContact($("#c-name").value, $("#c-topic").value);
    e.target.reset();
    $("#contact-msg").textContent = "Contact added. Send a test alert to check it arrives.";
  } catch (err) { $("#contact-msg").textContent = err.message; }
  renderSafety();
});
$("#btn-test").addEventListener("click", async () => {
  $("#contact-msg").textContent = "Sending test alert…";
  const res = await notifyContacts("test", "");
  $("#contact-msg").textContent = res.length ? `${res.filter((r) => r.ok).length} of ${res.length} test alerts delivered.` : "Add a contact first.";
  renderSafety();
});
$("#share-loc").addEventListener("change", (e) => { store.setPref("shareLocation", e.target.checked); if (e.target.checked) Geo.once(); });
$("#opt-voice").addEventListener("change", (e) => store.setPref("voice", e.target.checked));
$("#opt-sound").addEventListener("change", (e) => store.setPref("sound", e.target.checked));

function logSafety(text, bad = false) { store.addLog(text, bad); if (!$("#tab-safety").hidden) renderSafety(); }

// ------------------------------------------------------------ audio alarm
const Audio = {
  ctx: null, gain: null, level: null, timer: null, intensity: 0,
  unlock() {
    try {
      if (!this.ctx) { this.ctx = new (window.AudioContext || window.webkitAudioContext)(); this.gain = this.ctx.createGain(); this.gain.connect(this.ctx.destination); }
      if (this.ctx.state === "suspended") this.ctx.resume();
    } catch { /* no audio */ }
  },
  set(level, intensity) {
    this.intensity = intensity;
    if (level === this.level) return;
    this.level = level;
    clearInterval(this.timer);
    this.timer = null;
    if (!level || !this.ctx) return;
    const pattern = { advisory: [660, 1800, 0.25], warning: [880, 900, 0.3], critical: [1100, 450, 0.25], emergency: [1400, 220, 0.15] }[level] || [880, 900, 0.3];
    const [freq, every, len] = pattern;
    const beep = () => {
      try {
        const o = this.ctx.createOscillator(), g = this.ctx.createGain();
        o.type = level === "emergency" || level === "critical" ? "square" : "sine";
        o.frequency.value = level === "emergency" ? (this._alt = !this._alt) ? 1400 : 950 : freq;
        const vol = 0.08 + 0.5 * this.intensity;
        g.gain.setValueAtTime(0.0001, this.ctx.currentTime);
        g.gain.exponentialRampToValueAtTime(vol, this.ctx.currentTime + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, this.ctx.currentTime + len);
        o.connect(g); g.connect(this.gain); o.start(); o.stop(this.ctx.currentTime + len + 0.05);
      } catch { /* ignore */ }
    };
    beep();
    this.timer = setInterval(beep, every);
  },
};

const Voice = {
  last: {},
  say(text, key, gapS = 20) {
    if (!text || store.prefs().voice === false || !("speechSynthesis" in window)) return;
    const now = Date.now();
    if (this.last[key] && now - this.last[key] < gapS * 1000) return;
    this.last[key] = now;
    try { speechSynthesis.cancel(); const u = new SpeechSynthesisUtterance(text); u.rate = 1.05; speechSynthesis.speak(u); } catch { /* ignore */ }
  },
};

const WakeLock = {
  lock: null,
  async on() { try { if ("wakeLock" in navigator) this.lock = await navigator.wakeLock.request("screen"); } catch { /* not allowed */ } },
  off() { try { this.lock && this.lock.release(); } catch { /* ignore */ } this.lock = null; },
};
document.addEventListener("visibilitychange", () => { if (!document.hidden && session) WakeLock.on(); });

const Geo = {
  id: null, last: null,
  watch() {
    if (!("geolocation" in navigator) || this.id !== null) return;
    this.id = navigator.geolocation.watchPosition((p) => { this.last = { lat: p.coords.latitude, lon: p.coords.longitude, acc: p.coords.accuracy }; },
      () => {}, { enableHighAccuracy: true, maximumAge: 10000 });
  },
  once() { if ("geolocation" in navigator) navigator.geolocation.getCurrentPosition((p) => { this.last = { lat: p.coords.latitude, lon: p.coords.longitude, acc: p.coords.accuracy }; }, () => {}); },
  stop() { if (this.id !== null) navigator.geolocation.clearWatch(this.id); this.id = null; },
};

// expose a tiny hook for automated browser tests
window.__aperta = { get session() { return session; }, store };
