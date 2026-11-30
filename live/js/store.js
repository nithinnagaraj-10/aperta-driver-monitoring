// store.js - everything Aperta remembers, kept only in this browser (localStorage).
// Every read tolerates missing, corrupted or hand-edited data.
const KEY = { sessions: "aperta.sessions", contacts: "aperta.contacts", prefs: "aperta.prefs", log: "aperta.log", profiles: "aperta.profiles" };
const MAX_SESSIONS = 50, MAX_TIMELINE = 1200, MAX_LOG = 200, MAX_CONTACTS = 10;
const TOPIC_RE = /^[A-Za-z0-9_-]{6,64}$/;

function read(key, fallback, check) {
  try {
    const v = JSON.parse(localStorage.getItem(key));
    return check(v) ? v : fallback;
  } catch { return fallback; }
}
function write(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); return true; }
  catch (e) { console.warn("Storage full or blocked:", e); return false; }
}
const isObj = (v) => v && typeof v === "object" && !Array.isArray(v);
const num = (v) => typeof v === "number" && Number.isFinite(v);

export class Store {
  prefs() { return read(KEY.prefs, {}, isObj); }
  setPref(k, v) { write(KEY.prefs, { ...this.prefs(), [k]: v }); }

  sessions() {
    const list = read(KEY.sessions, [], Array.isArray);
    return list.filter((s) => isObj(s) && num(s.id) && num(s.start) && isObj(s.summary) && Array.isArray(s.incidents) && Array.isArray(s.timeline))
      .sort((a, b) => b.start - a.start);
  }
  session(id) { return this.sessions().find((s) => s.id === id) || null; }
  addSession(s) {
    const slim = { ...s };
    if (slim.timeline.length > MAX_TIMELINE) {                // downsample long sessions
      const step = slim.timeline.length / MAX_TIMELINE;
      slim.timeline = Array.from({ length: MAX_TIMELINE }, (_, i) => slim.timeline[Math.floor(i * step)]);
    }
    let list = [slim, ...this.sessions()].slice(0, MAX_SESSIONS);
    while (!write(KEY.sessions, list) && list.length > 1) list = list.slice(0, Math.ceil(list.length / 2));   // quota: drop oldest
  }
  deleteSession(id) { write(KEY.sessions, this.sessions().filter((s) => s.id !== id)); }

  contacts() {
    return read(KEY.contacts, [], Array.isArray).filter((c) => isObj(c) && typeof c.name === "string" && TOPIC_RE.test(c.topic || "")).slice(0, MAX_CONTACTS);
  }
  addContact(name, topic) {
    name = String(name || "").trim().slice(0, 40);
    topic = String(topic || "").trim();
    if (!name) throw new Error("Give the contact a name.");
    if (!TOPIC_RE.test(topic)) throw new Error("The ntfy topic must be 6–64 letters, digits, - or _ (make it hard to guess).");
    const cs = this.contacts();
    if (cs.length >= MAX_CONTACTS) throw new Error(`At most ${MAX_CONTACTS} contacts.`);
    if (cs.some((c) => c.topic === topic)) throw new Error("That topic is already in the list.");
    write(KEY.contacts, [...cs, { name, topic }]);
  }
  removeContact(i) { const cs = this.contacts(); cs.splice(i, 1); write(KEY.contacts, cs); }

  log() { return read(KEY.log, [], Array.isArray).filter((l) => isObj(l) && num(l.t)); }
  addLog(text, bad = false) { write(KEY.log, [...this.log(), { t: Date.now(), text: String(text).slice(0, 300), bad }].slice(-MAX_LOG)); }

  profile(driver) {
    const all = read(KEY.profiles, {}, isObj);
    const p = all[String(driver).toLowerCase()];
    if (!isObj(p)) return null;
    const eyes = isObj(p.eyes) && num(p.eyes.left) && num(p.eyes.right) && p.eyes.left > 0.05 && p.eyes.right > 0.05 && p.eyes.left < 0.6 && p.eyes.right < 0.6 ? p.eyes : null;
    const pose = isObj(p.pose) && num(p.pose.yaw) && num(p.pose.pitch) && Math.abs(p.pose.yaw) < 45 && Math.abs(p.pose.pitch) < 45 ? p.pose : null;
    return eyes || pose ? { eyes, pose } : null;
  }
  saveProfile(driver, p) {
    const all = read(KEY.profiles, {}, isObj);
    all[String(driver).toLowerCase().slice(0, 40)] = { eyes: p.eyes || null, pose: p.pose || null, updated: Date.now() };
    write(KEY.profiles, all);
  }

  clearAll() { for (const k of Object.values(KEY)) if (k !== KEY.prefs && k !== KEY.contacts) localStorage.removeItem(k); }
}
