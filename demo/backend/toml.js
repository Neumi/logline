// TOML for the demo's downloads (sources, boat setups), as config.py and
// storage/library.py write it; and a small reader for importing a boat setup.

const BARE = /^[A-Za-z0-9_-]+$/;
const key = (k) => (BARE.test(k) ? k : JSON.stringify(k));

export function value(v) {
  if (typeof v === "boolean") return v ? "true" : "false";
  if (typeof v === "number") return String(v);
  if (typeof v === "string") return JSON.stringify(v);
  if (Array.isArray(v)) return `[${v.filter((x) => x !== null).map(value).join(", ")}]`;
  const items = Object.entries(v).filter(([, x]) => x !== null).map(([k, x]) => `${key(k)} = ${value(x)}`);
  return items.length ? `{ ${items.join(", ")} }` : "{}";
}

/** [[sources]] tables; values equal to a default are left out. */
export function dumpSources(configs, defaults) {
  const out = [];
  for (const c of configs) {
    out.push("[[sources]]");
    for (const [k, v] of Object.entries(c)) {
      if (v === null || JSON.stringify(v) === JSON.stringify(defaults[k])) continue;
      out.push(`${key(k)} = ${value(v)}`);
    }
    out.push("");
  }
  return out.join("\n");
}

/** A flat document: top-level keys, then a [table] per nested object. */
export function dumpDoc(obj, heading = "") {
  const lines = heading ? [heading, ""] : [];
  const tables = [];
  for (const [k, v] of Object.entries(obj)) {
    if (v === null) continue;
    if (typeof v === "object" && !Array.isArray(v)) tables.push([k, v]);
    else lines.push(`${key(k)} = ${value(v)}`);
  }
  for (const [k, v] of tables) {
    lines.push("", `[${key(k)}]`);
    for (const [k2, v2] of Object.entries(v)) if (v2 !== null) lines.push(`${key(k2)} = ${value(v2)}`);
  }
  return lines.join("\n") + "\n";
}

/** Reads what dumpDoc writes (and simple hand-written files): key = value, [table]. */
export function parseDoc(text) {
  const out = {};
  let target = out;
  text.split(/\r?\n/).forEach((raw, i) => {
    const line = raw.replace(/^\s+|\s+$/g, "");
    if (!line || line.startsWith("#")) return;
    const table = line.match(/^\[([^\]]+)\]$/);
    if (table) { target = out[table[1].trim().replace(/^"|"$/g, "")] = {}; return; }
    const m = line.match(/^("?[^"=]+"?)\s*=\s*(.+)$/);
    if (!m) throw new Error(`line ${i + 1}: cannot read ${JSON.stringify(line.slice(0, 40))}`);
    target[m[1].trim().replace(/^"|"$/g, "")] = parseValue(m[2].replace(/\s+#[^"]*$/, ""), i);
  });
  return out;
}

function parseValue(s, i) {
  s = s.trim();
  if (s === "true" || s === "false") return s === "true";
  if (s.startsWith("'")) return s.slice(1, s.lastIndexOf("'"));
  try { return JSON.parse(s.replace(/^\{(.*)\}$/, (_, inner) => `{${inner.replace(/([A-Za-z0-9_-]+)\s*=/g, '"$1":')}}`)); }
  catch { throw new Error(`line ${i + 1}: cannot read the value ${JSON.stringify(s.slice(0, 40))}`); }
}
