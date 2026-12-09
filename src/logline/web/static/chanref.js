// Channel references of the boat setup ("*.sog": that field from any source, core/boats.py)
// → a channel of the catalogue (GET /api/channels), for history queries, which need one.
// As core/nav.py any_source: the first source (in the configured order) with a current
// value of the field, else the first with any. No module imports: also used by the
// demo's tests.

const CURRENT_MS = 10_000; // "current": heard within this of the newest of them

const heard = (c) => Math.max(Date.parse(c.received ?? "") || 0, (c.last ?? 0) * 1000);

/** "*.field" → a channel of the catalogue (null if none has the field); ``order``: the
 * source names as configured (GET /api/sources). Other references as they are, without
 * a leading "-" (a sign for the value). */
export function resolveChannel(ref, catalog, order = []) {
  if (!ref) return null;
  const name = ref.replace(/^-/, "");
  if (!name.startsWith("*.")) return name;
  const field = name.slice(2);
  const rank = (c) => { const i = order.indexOf(c.source); return i < 0 ? order.length : i; };
  const found = [...catalog].filter((c) => c.field === field).sort((a, b) => rank(a) - rank(b));
  if (!found.length) return null;
  const newest = Math.max(...found.map(heard));
  return (found.find((c) => heard(c) >= newest - CURRENT_MS) ?? found[0]).channel;
}

/** A list of references → channels, without unknown wildcards and repeats. */
export function resolveChannels(refs, catalog, order = []) {
  const list = [...catalog]; // may be a one-pass iterator (Map.values())
  return [...new Set(refs.map((r) => resolveChannel(r, list, order)).filter(Boolean))];
}
