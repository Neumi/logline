// What the demo keeps between page loads, in this browser's localStorage only: the data
// sources, boats, navigation settings, what is active, and the waypoints, routes,
// drawings and tracks (versioned records, as storage/records.py keeps them).
// Nothing is sent anywhere. "Reset demo" in the banner clears it.
import { isoformat } from "./route.js";

const PREFIX = "logline-demo:";
export const AUTHOR = "demo";

export class Store {
  constructor(storage = globalThis.localStorage) { this.storage = storage; }
  get(key, fallback) {
    try {
      const raw = this.storage.getItem(PREFIX + key);
      return raw === null ? structuredClone(fallback) : JSON.parse(raw);
    } catch { return structuredClone(fallback); }
  }
  set(key, value) {
    try { this.storage.setItem(PREFIX + key, JSON.stringify(value)); }
    catch (e) { throw new Error(`could not save in this browser (${e.name}): storage full?`); }
  }
  clear() {
    for (let i = this.storage.length - 1; i >= 0; i--) {
      const k = this.storage.key(i);
      if (k?.startsWith(PREFIX)) this.storage.removeItem(k);
    }
  }
}

export class NotFound extends Error {}

/** Versioned records: every change is a new revision; delete only voids. */
export class Records {
  constructor(store) { this.store = store; }
  all() { return this.store.get("records", {}); }
  save(all) { this.store.set("records", all); }

  query(kind, includeVoid = false) {
    return Object.values(this.all()).map(current).filter((r) => r.kind === kind && (includeVoid || !r.void));
  }
  get(id) {
    const r = this.all()[id];
    if (!r) throw new NotFound(id);
    return current(r);
  }
  revisions(id) {
    const r = this.all()[id];
    if (!r) throw new NotFound(id);
    return r.revisions.map((rev) => ({ ...rev, id, kind: r.kind }));
  }
  write(id, kind, data, voided = false, reason = null) {
    const all = this.all();
    const now = isoformat(new Date());
    const r = all[id] || { id, kind, revisions: [] };
    const first = r.revisions[0];
    r.revisions.push({ data, void: voided, void_reason: reason, revision: r.revisions.length + 1,
      created: first?.created ?? now, created_by: first?.created_by ?? AUTHOR, modified: now, modified_by: AUTHOR });
    all[id] = r;
    this.save(all);
    return current(r);
  }
  create(kind, data) { return this.write(crypto.randomUUID().replace(/-/g, "").slice(0, 16), kind, data); }
  update(id, data) { const r = this.get(id); return this.write(id, r.kind, data); }
  void(id, reason) { const r = this.get(id); return this.write(id, r.kind, r.data, true, reason); }
  restore(id, revision) {
    const old = this.revisions(id).find((x) => x.revision === revision);
    if (!old) throw new NotFound(`${id} revision ${revision}`);
    return this.write(id, old.kind, old.data);
  }
}

function current(r) {
  return { ...r.revisions[r.revisions.length - 1], id: r.id, kind: r.kind };
}
