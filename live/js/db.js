// db.js - sessions (with measurements and snapshots) in the browser's IndexedDB.
// Falls back to memory if IndexedDB is unavailable (e.g. some private modes).
export class DB {
  constructor() { this.db = null; this.mem = new Map(); this.opening = null; }

  open() {
    if (this.opening) return this.opening;
    this.opening = new Promise((resolve, reject) => {
      if (!("indexedDB" in window)) return reject(new Error("IndexedDB not supported"));
      const req = indexedDB.open("aperta", 1);
      req.onupgradeneeded = () => { if (!req.result.objectStoreNames.contains("sessions")) req.result.createObjectStore("sessions", { keyPath: "id" }); };
      req.onsuccess = () => { this.db = req.result; resolve(this.db); };
      req.onerror = () => reject(req.error || new Error("could not open IndexedDB"));
      req.onblocked = () => reject(new Error("storage is blocked by another tab"));
    });
    return this.opening;
  }

  async tx(mode, fn) {
    try { await this.open(); } catch { return fn(null); }
    return new Promise((resolve, reject) => {
      const t = this.db.transaction("sessions", mode), st = t.objectStore("sessions");
      let out;
      Promise.resolve(fn(st)).then((r) => { out = r; });
      t.oncomplete = () => resolve(out);
      t.onerror = () => reject(t.error);
      t.onabort = () => reject(t.error || new Error("storage full"));
    });
  }

  req(r) { return new Promise((res, rej) => { r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); }); }

  putSession(rec) { return this.tx("readwrite", (st) => (st ? this.req(st.put(rec)) : this.mem.set(rec.id, rec))); }
  getSession(id) { return this.tx("readonly", (st) => (st ? this.req(st.get(id)) : this.mem.get(id))); }
  deleteSession(id) { return this.tx("readwrite", (st) => (st ? this.req(st.delete(id)) : this.mem.delete(id))); }
  async allSessions() {
    const all = await this.tx("readonly", (st) => (st ? this.req(st.getAll()) : [...this.mem.values()]));
    return (all || []).filter((r) => r && typeof r.id === "number" && Array.isArray(r.events) && Array.isArray(r.timeline) && Array.isArray(r.snapshots));
  }
}
