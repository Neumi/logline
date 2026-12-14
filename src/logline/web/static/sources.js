// Sources page: overview + diagnosis, settings (forms from plugin schemas),
// live raw message monitor, produced channels.
import { $, api, fmt, h, initPage, onLive, serverNow, toast } from "/static/common.js";
import { schemaForm } from "/static/forms.js";

// ---------- serial ports (the port pickers: fields marked "x-choices": "serial-ports") ----------
let serialPorts = [];
let serialScan = null;

/** Scan the server's serial ports again (one scan at a time); [] if it cannot. */
function scanSerialPorts() {
  serialScan ??= api("/api/serial-ports")
    .then((ports) => { serialPorts = ports; })
    .catch(() => { serialPorts = []; })
    .finally(() => { serialScan = null; });
  return serialScan;
}

/** Each port as a choice: its stable /dev/serial/by-id name first (Linux), then the device.
 * An entry {action, label} is a step that finds a port (the demo: the browser asks for
 * one): POST /api/serial-ports/<action>, and the port it answers with ({device}) goes
 * in the field. */
function serialChoices() {
  return serialPorts.flatMap((p) => {
    if (p.action) {
      return [{ label: p.label, run: () => api(`/api/serial-ports/${encodeURIComponent(p.action)}`, { method: "POST" })
        .then((r) => scanSerialPorts().then(() => r.device))
        .catch((e) => { toast(e.message, "bad"); return null; }) }];
    }
    const what = p.description ? ` — ${p.description}` : "";
    return [
      ...(p.by_id ? [{ value: p.by_id, label: `${p.by_id}${what} (stays the same when replugged)` }] : []),
      { value: p.device, label: `${p.device}${what}` },
    ];
  });
}

const CHOICES = {
  "serial-ports": {
    options: serialChoices,
    empty: "No serial ports found on the computer running Logline",
    onopen: (box) => scanSerialPorts().then(box.refresh),
  },
};

const st = {
  plugins: null,
  sources: [],          // [{config, status}]
  selected: null,
  creating: false,
  tab: "overview",
  paused: false,
  errorsOnly: false,
  filter: "",
};

const TABS = [["overview", "Overview"], ["settings", "Settings"], ["messages", "Messages"], ["channels", "Channels"]];
const enc = encodeURIComponent;
const current = () => st.sources.find((s) => s.config.name === st.selected);

// ---------- loading ----------
async function loadSources() {
  st.sources = await api("/api/sources");
  if (!st.creating && !current()) st.selected = st.sources[0]?.config.name ?? null;
  renderList();
}

function select(name) {
  st.selected = name;
  st.creating = false;
  updateHash();
  renderList();
  renderDetail();
}

// URL hash = "#<source>/<tab>", so a link can point straight at e.g. the message monitor.
function updateHash() {
  if (st.selected) history.replaceState(null, "", `#${enc(st.selected)}/${st.tab}`);
}

// ---------- list ----------
function endpoint(c) {
  const o = c.options || {};
  if (c.kind === "serial") return ` ${o.port}`;
  if (c.kind === "tcp-client") return ` ${o.host}:${o.port}`;
  if (c.kind === "aisstream") return ` ${o.radius_nm ?? 25} nm around the boat`;
  if (c.kind === "signalk" || c.kind === "gpsd") return ` ${o.host ?? "localhost"}:${o.port ?? (c.kind === "gpsd" ? 2947 : 3000)}`;
  return o.port ? ` :${o.port}` : "";
}

function renderList() {
  $("list").replaceChildren(...st.sources.map(({ config: c, status: s }) =>
    h("div", { class: "source-card" + (c.name === st.selected && !st.creating ? " selected" : ""), style: { "--src": s.color }, onclick: () => select(c.name) },
      h("div", { class: "title" },
        h("span", { class: `dot state-${s.state}` }), h("span", { class: "src-name" }, c.name),
        h("span", { class: "spacer" }),
        h("span", { class: `state-${s.state}`, style: { fontWeight: "normal", fontSize: ".85em" } }, s.state)),
      h("div", { class: "meta" }, `${c.kind}${endpoint(c)} · ${c.parser || "raw only"}`),
      h("div", { class: "meta" },
        `${s.rate_hz.toFixed(1)} msg/s · ${s.messages} msgs` + (s.parse_errors ? ` · ${s.parse_errors} errors` : "")))));
}

// ---------- detail ----------
function renderDetail() {
  const d = $("detail");
  if (st.creating) {
    d.replaceChildren(h("h2", {}, "New source"), settingsForm(null));
    return;
  }
  const src = current();
  if (!src) {
    d.replaceChildren(h("p", { class: "muted" }, st.sources.length ? "Select a source." : "No sources yet — add one."));
    return;
  }
  const { config: c, status: s } = src;
  d.replaceChildren(
    h("div", { class: "row" },
      h("h2", { style: { margin: 0, flex: 1, fontSize: "1.1rem", color: s.color, textTransform: "none" } },
        c.name, " ", h("span", { id: "detail-state" })),
      h("button", { onclick: restart, disabled: !c.enabled }, "Restart"),
      h("button", { onclick: toggleEnabled }, c.enabled ? "Disable" : "Enable"),
      h("button", { class: "danger", onclick: remove }, "Delete")),
    h("div", { class: "tabs" }, TABS.map(([id, label]) =>
      h("button", { class: st.tab === id ? "on" : null, onclick: () => { st.tab = id; updateHash(); renderDetail(); } }, label))),
    h("div", { id: "tab-body" }));
  renderState();
  renderTab();
}

function renderState() {
  const el = $("detail-state");
  const s = current()?.status;
  if (el && s) { el.className = `badge state-${s.state}`; el.textContent = s.state; }
}

function renderTab() {
  const body = $("tab-body");
  if (!body) return;
  const src = current();
  if (st.tab === "overview") body.replaceChildren(...overview(src).filter(Boolean));
  else if (st.tab === "settings") body.replaceChildren(settingsForm(src.config));
  else if (st.tab === "messages") { body.replaceChildren(...messagesView()); refreshMessages(); }
  else if (st.tab === "channels") { body.replaceChildren(channelsView()); refreshChannels(); }
}

// ---------- overview ----------
function kv(rows) {
  return h("dl", { class: "kv" }, rows.flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)]));
}

function fmtAge(sec) {
  if (sec < 60) return `${sec.toFixed(1)} s`;
  if (sec < 3600) return `${(sec / 60).toFixed(1)} min`;
  return `${(sec / 3600).toFixed(1)} h`;
}

function transportValue(v) {
  if (v === null || v === undefined) return "—";
  if (typeof v === "boolean") return v ? "yes" : "no";
  if (typeof v === "object") {
    const entries = Object.entries(v);
    return entries.length ? entries.map(([k, n]) => `${k} (${n} msgs)`).join("\n") : "none";
  }
  return String(v);
}

/** Plain-language hints for the most common problems. */
function diagnose(c, s) {
  const out = [];
  const err = s.last_error || "";
  const senders = s.transport?.senders;
  if (!c.enabled) out.push("This source is disabled. Enable it to start receiving.");
  if (/address already in use/i.test(err)) {
    out.push(`Port ${c.options.port} is already in use by another program or source on this computer. ` +
      "Stop the other program or choose a different port.");
  }
  if (c.kind === "udp" && c.enabled && s.state !== "ok" && senders && !Object.keys(senders).length) {
    out.push(`Nothing has arrived on UDP port ${c.options.port}. Check that the sender targets this computer ` +
      "(or the broadcast address of this subnet), that this computer is on the right network, " +
      "and that no firewall blocks the port.");
  }
  if (c.kind === "tcp-client" && s.state === "failed") {
    out.push(`Cannot connect to ${c.options.host}:${c.options.port}. Check that the device is reachable ` +
      "(ping) and accepts connections on this port.");
  }
  if (c.kind === "serial" && /no such file|could not open|missing/i.test(err)) {
    out.push(`Problem opening serial port ${c.options.port}: check cable, adapter and device name.`);
  }
  if (s.parse_errors > 0) {
    out.push(`${s.parse_errors} of ${s.messages} messages could not be parsed. ` +
      "The Messages tab shows the raw data and the error for each message.");
  }
  if (!c.parser) out.push("No parser selected: data is logged raw but produces no live values.");
  return out;
}

function overview({ config: c, status: s }) {
  const age = s.last_received ? (serverNow() - Date.parse(s.last_received)) / 1000 : null;
  const hints = diagnose(c, s);
  const transport = Object.entries(s.transport || {});
  return [
    hints.length ? h("div", { class: "panel", style: { borderColor: "var(--warn)", marginBottom: ".5rem" } },
      hints.map((t) => h("p", { style: { margin: ".2rem 0" } }, "⚠ ", t))) : null,
    h("h3", {}, "Status"),
    kv([
      ["State", h("span", { class: `state-${s.state}` }, s.state)],
      ["Rate", `${s.rate_hz.toFixed(2)} msg/s`],
      ["Messages", s.messages],
      ["Parse errors", s.parse_errors],
      ["Restarts", s.restarts],
      ["Last message", age === null ? "never" : `${fmtAge(Math.max(0, age))} ago · ${s.last_received}`],
      ["Last error", s.last_error || "—"],
      ...(c.checks?.some((x) => x.enabled) ? [
        ["Rejected values", `${s.rejected ?? 0} (value checks)`],
        ["Last rejected", s.last_rejected || "—"],
      ] : []),
    ]),
    h("h3", {}, "Connection"),
    transport.length
      ? kv(transport.map(([k, v]) => [k.replaceAll("_", " "), h("span", { style: { whiteSpace: "pre-line" } }, transportValue(v))]))
      : h("p", { class: "muted" }, "No connection details for this kind of source."),
    h("h3", {}, "Configuration"),
    kv([
      ["Kind", c.kind],
      ["Parser", c.parser || "none (raw only)"],
      ["Stale after", `${c.stale_after} s`],
      ...Object.entries(c.options).map(([k, v]) => [k, JSON.stringify(v)]),
      ...Object.entries(c.parser_options).map(([k, v]) => [`parser · ${k}`, JSON.stringify(v)]),
      ...Object.entries(c.limits).map(([k, [a, b]]) => [`limit · ${k}`, `${a} … ${b}`]),
      ...(c.checks || []).map((x) => [`check · ${x.field}`, checkText(x)]),
    ]),
  ];
}

// ---------- actions ----------
async function restart() {
  try { await api(`/api/sources/${enc(st.selected)}/restart`, { method: "POST" }); toast(`${st.selected} restarted.`); }
  catch (e) { toast(e.message, "bad"); }
}

async function toggleEnabled() {
  const { config } = current();
  try {
    await api(`/api/sources/${enc(config.name)}`, { method: "PUT", body: { ...config, enabled: !config.enabled } });
    await loadSources();
    renderDetail();
  } catch (e) { toast(e.message, "bad"); }
}

async function remove() {
  const name = st.selected;
  if (!confirm(`Delete source "${name}"?\n\nIt stops immediately. Raw logs already on disk are kept.`)) return;
  try {
    await api(`/api/sources/${enc(name)}`, { method: "DELETE" });
    toast(`Source ${name} deleted.`);
    st.selected = null;
    await loadSources();
    renderDetail();
  } catch (e) { toast(e.message, "bad"); }
}

// ---------- settings form ----------
function settingsForm(config) {
  const isNew = !config;
  const c = config || {
    name: "", kind: "udp", parser: "nmea", enabled: true, stale_after: 5,
    options: {}, parser_options: {}, limits: {}, checks: [],
  };
  const name = h("input", { type: "text", value: c.name, disabled: !isNew, placeholder: "e.g. nmea, ais, wind" });
  // real connections first, then the simulated devices on board (in the server's order)
  const kindOpt = (k) => {
    const t = st.plugins.sources[k].title;
    return h("option", { value: k, selected: k === c.kind }, t ? `${k} — ${t}` : k);
  };
  const kinds = Object.keys(st.plugins.sources);
  const sims = kinds.filter((k) => k.startsWith("sim-"));
  const kind = h("select", {}, [
    ...kinds.filter((k) => !k.startsWith("sim-")).map(kindOpt),
    ...(sims.length ? [h("optgroup", { label: "Simulated devices (for testing)" }, sims.map(kindOpt))] : []),
  ]);
  const parser = h("select", {}, h("option", { value: "" }, "— none (raw only) —"),
    Object.keys(st.plugins.parsers).map((p) => h("option", { value: p, selected: p === c.parser }, p)));
  const enabled = h("input", { type: "checkbox" });
  const rawLog = h("input", { type: "checkbox" });
  rawLog.checked = c.raw_log !== false;
  enabled.checked = c.enabled;
  const stale = h("input", { type: "number", step: "any", min: "0.1", value: c.stale_after });
  // Colour: explicit, or automatic (palette by position — shown as the current colour).
  const autoColor = h("input", { type: "checkbox" });
  autoColor.checked = !c.color;
  const color = h("input", { type: "color", value: c.color || current()?.status.color || "#4ea1ff", disabled: !c.color });
  autoColor.addEventListener("change", () => { color.disabled = autoColor.checked; });
  const kindDoc = h("div", { class: "help" });
  const parserDoc = h("div", { class: "help" });
  const optBox = h("fieldset");
  const parserBox = h("fieldset");
  let optForm;
  let parserForm;

  const buildOptions = (values) => {
    const p = st.plugins.sources[kind.value];
    kindDoc.textContent = p.doc;
    if (Object.values(p.schema.properties || {}).some((d) => d["x-choices"] === "serial-ports")) scanSerialPorts();
    optForm = schemaForm(p.schema, values, CHOICES);
    optBox.replaceChildren(h("legend", {}, `Connection options · ${kind.value}`), optForm.el);
  };
  const buildParser = (values) => {
    if (!parser.value) {
      parserDoc.textContent = "Messages are stored raw; no live values are produced.";
      parserForm = null;
      parserBox.hidden = true;
      return;
    }
    const p = st.plugins.parsers[parser.value];
    parserDoc.textContent = p.doc;
    parserForm = schemaForm(p.schema, values);
    parserBox.hidden = false;
    parserBox.replaceChildren(h("legend", {}, `Parser options · ${parser.value}`), parserForm.el);
  };
  buildOptions(c.options);
  buildParser(c.parser_options);
  let lastAuto = "";  // the name filled in from the kind: replaced when the kind changes
  kind.addEventListener("change", () => {
    let keep = {}; try { keep = optForm.read(); } catch {}
    buildOptions(keep);
    // the parser that goes with the kind (Signal K deltas, gpsd JSON, NMEA for the simulator)
    const sim = kind.value.startsWith("sim-");
    const sonar = kind.value === "openecho" || kind.value === "sim-openecho";
    const fits = sonar ? "openecho" : sim ? "nmea" : { signalk: "signalk", gpsd: "gpsd", aisstream: "aisstream" }[kind.value];
    if (isNew) rawLog.checked = !sonar;
    if (fits && st.plugins.parsers[fits] && parser.value !== fits) { parser.value = fits; buildParser({}); }
    const names = { signalk: "signalk", gpsd: "gps", aisstream: "ais-internet", openecho: "sonar" };
    const simName = sim ? `${kind.value.slice(4)}-sim` : "";  // sim-gps → gps-sim
    if (isNew && (!name.value || name.value === lastAuto)) name.value = lastAuto = names[kind.value] || simName;
    // AIS from the internet: quiet areas send little; not "stale" after a few seconds
    if (isNew && kind.value === "aisstream" && Number(stale.value) < 120) stale.value = 120;
  });
  parser.addEventListener("change", () => buildParser({}));

  const limits = limitsEditor(c.limits);
  const checks = checksEditor(c.checks);
  const errors = h("div", { class: "error-box" });

  const read = () => ({
    name: name.value.trim(),
    kind: kind.value,
    parser: parser.value || null,
    enabled: enabled.checked,
    stale_after: Number(stale.value),
    raw_log: rawLog.checked,
    color: autoColor.checked ? null : color.value,
    options: optForm.read(),
    parser_options: parserForm ? parserForm.read() : {},
    limits: limits.read(),
    checks: checks.read(),
  });

  async function submit(validateOnly) {
    errors.textContent = "";
    let body;
    try { body = read(); } catch (e) { errors.textContent = e.message; return; }
    try {
      if (validateOnly) {
        await api("/api/sources/validate", { method: "POST", body });
        toast("Configuration is valid.");
        return;
      }
      if (isNew) await api("/api/sources", { method: "POST", body });
      else await api(`/api/sources/${enc(c.name)}`, { method: "PUT", body });
      toast(isNew ? `Source ${body.name} added and started.` : `Source ${body.name} saved and restarted.`);
      st.creating = false;
      st.tab = "overview";
      await loadSources();
      select(body.name);
    } catch (e) { errors.textContent = e.message; }
  }

  return h("div", {},
    h("div", { class: "form" },
      h("label", {}, "Name *"), name,
      h("div", { class: "help" }, isNew
        ? "Lowercase letters, digits, - and _. Used for channel names (name.field) and the raw log folder; cannot be changed later."
        : "Names cannot be changed (raw logs are stored by name)."),
      h("label", {}, "Kind"), kind, kindDoc,
      h("label", {}, "Enabled"), enabled,
      h("label", {}, "Stale after (s)"), stale,
      h("div", { class: "help" }, "Shown as stale when no message arrives for this long."),
      h("label", {}, "Raw log"), h("label", {}, rawLog, " keep every message on disk"),
      h("div", { class: "help" }, "For replays and finding faults. A sonar's echoes take about 100 MB an hour: off for sonars."),
      h("label", {}, "Colour"), h("div", { class: "row" }, color, h("label", {}, autoColor, " automatic")),
      h("div", { class: "help" }, "Identifies this source's values on the dashboard, in charts and on the Data page."),
      optBox,
      h("label", {}, "Parser"), parser, parserDoc,
      parserBox,
      h("fieldset", {}, h("legend", {}, "Plausibility limits"), limits.el),
      h("fieldset", {}, h("legend", {}, "Value checks"), checks.el)),
    errors,
    h("div", { class: "row", style: { marginTop: ".75rem" } },
      h("button", { class: "primary", onclick: () => submit(false) }, isNew ? "Add source" : "Save & restart"),
      h("button", { onclick: () => submit(true), title: "Validate without saving" }, "Check"),
      h("button", { onclick: () => { st.creating = false; st.tab = "overview"; renderList(); renderDetail(); } }, "Cancel")));
}

function limitsEditor(limits) {
  const rows = h("div", {});
  const entries = [];
  const add = (field = "", lo = "", hi = "") => {
    const entry = {
      f: h("input", { type: "text", value: field, placeholder: "field, e.g. depth" }),
      a: h("input", { type: "number", step: "any", value: lo, placeholder: "min", style: { width: "7rem" } }),
      b: h("input", { type: "number", step: "any", value: hi, placeholder: "max", style: { width: "7rem" } }),
    };
    const row = h("div", { class: "row" }, entry.f, entry.a, "…", entry.b,
      h("button", { class: "danger", onclick: () => { entries.splice(entries.indexOf(entry), 1); row.remove(); } }, "✕"));
    entries.push(entry);
    rows.append(row);
  };
  for (const [k, [lo, hi]] of Object.entries(limits || {})) add(k, lo, hi);
  return {
    el: h("div", {},
      h("p", { class: "hint" }, "Values outside the range are flagged as suspect, never dropped. Use field names without the source prefix."),
      rows, h("button", { onclick: () => add() }, "+ limit")),
    read() {
      const out = {};
      for (const { f, a, b } of entries) {
        const k = f.value.trim();
        if (!k) continue;
        const lo = Number(a.value), hi = Number(b.value);
        if (a.value === "" || b.value === "" || !(lo <= hi)) throw new Error(`limit ${k}: need min ≤ max`);
        out[k] = [lo, hi];
      }
      return out;
    },
  };
}

// ---------- value checks (core/quality.py ValueCheck) ----------
// Typical checks for boat instruments.
const PRESETS = [
  ["Depth", { field: "depth_below_transducer", min: 0, max: 1000, max_rate: 10, action: "drop_value" }],
  ["SOG", { field: "sog", min: 0, max: 60, action: "drop_value" }],
];
const CHECK_DEFAULTS = { enabled: true, min: null, max: null, max_rate: null, ref_field: null, ref_factor: 1, ref_tolerance: 10, ref_tolerance_pct: 2, action: "drop_message" };
const ACTIONS = { drop_message: "drop the message", drop_value: "drop the value", flag: "flag as suspect" };

function checkText(x) {
  return [
    x.enabled ? null : "off",
    x.min != null || x.max != null ? `${x.min ?? "−∞"} … ${x.max ?? "∞"}` : null,
    x.max_rate != null ? `≤ ${x.max_rate}/s` : null,
    x.ref_field ? `≈ ${x.ref_field} × ${x.ref_factor} ± ${x.ref_tolerance} + ${x.ref_tolerance_pct} %` : null,
    ACTIONS[x.action],
  ].filter(Boolean).join(" · ");
}

function checksEditor(checks) {
  const rows = h("div", { class: "checks" });
  const entries = [];
  const num = (v, placeholder, title) => h("input", { type: "number", step: "any", value: v ?? "", placeholder, title, style: { width: "6.5rem" } });
  const add = (c0) => {
    const c = { ...CHECK_DEFAULTS, ...c0 };
    const e = {
      enabled: h("input", { type: "checkbox", title: "On" }),
      field: h("input", { type: "text", value: c.field || "", placeholder: "field, e.g. depth_below_transducer", style: { width: "11rem" } }),
      min: num(c.min, "min"), max: num(c.max, "max"),
      max_rate: num(c.max_rate, "max change/s", "Largest believable change per second (5 s extra allowed for bursts; after 60 s without data anything goes)"),
      ref_field: h("input", { type: "text", value: c.ref_field || "", placeholder: "other field", style: { width: "10rem" },
        title: "Must agree with this field of the same message, e.g. depth_below_keel" }),
      ref_factor: num(c.ref_factor, "×", "expected = other field × this"),
      ref_tolerance: num(c.ref_tolerance, "± abs"),
      ref_tolerance_pct: num(c.ref_tolerance_pct, "± %"),
      action: h("select", {}, Object.entries(ACTIONS).map(([k, label]) => h("option", { value: k, selected: k === c.action }, label))),
    };
    e.enabled.checked = c.enabled;
    const row = h("div", { class: "check" },
      h("div", { class: "row" }, e.enabled, e.field, h("span", { class: "muted" }, "range"), e.min, "…", e.max,
        h("span", { class: "muted" }, "max change"), e.max_rate,
        h("button", { class: "danger", onclick: () => { entries.splice(entries.indexOf(e), 1); row.remove(); } }, "✕")),
      h("div", { class: "row" }, h("span", { class: "muted" }, "matches"), e.ref_field, "×", e.ref_factor, "±", e.ref_tolerance, "+", e.ref_tolerance_pct, "%",
        h("span", { class: "muted" }, "else"), e.action));
    entries.push(e);
    rows.append(row);
  };
  for (const c of checks || []) add(c);
  const opt = (input) => (input.value === "" ? null : Number(input.value));
  return {
    el: h("div", {},
      h("p", { class: "hint" }, "Implausible values never reach the live values, history and charts (the raw log keeps everything). "
        + "Field names without the source prefix. Rejected values are counted on the Overview tab."),
      rows,
      h("div", { class: "row" }, h("button", { onclick: () => add({}) }, "+ check"),
        ...PRESETS.map(([label, c]) => h("button", { onclick: () => add(c), title: checkText({ ...CHECK_DEFAULTS, ...c }) }, `+ ${label}`)))),
    read() {
      return entries.filter((e) => e.field.value.trim()).map((e) => {
        const out = {
          field: e.field.value.trim(), enabled: e.enabled.checked, min: opt(e.min), max: opt(e.max), max_rate: opt(e.max_rate),
          ref_field: e.ref_field.value.trim() || null, ref_factor: opt(e.ref_factor) ?? 1,
          ref_tolerance: opt(e.ref_tolerance) ?? 0, ref_tolerance_pct: opt(e.ref_tolerance_pct) ?? 0, action: e.action.value,
        };
        if (out.min != null && out.max != null && out.min > out.max) throw new Error(`check ${out.field}: need min ≤ max`);
        return out;
      });
    },
  };
}

// ---------- messages (live raw monitor) ----------
function messagesView() {
  const pause = h("button", { class: st.paused ? "on" : null }, st.paused ? "Resume" : "Pause");
  pause.addEventListener("click", () => {
    st.paused = !st.paused;
    pause.classList.toggle("on", st.paused);
    pause.textContent = st.paused ? "Resume" : "Pause";
  });
  const errorsOnly = h("input", { type: "checkbox", id: "errors-only" });
  errorsOnly.checked = st.errorsOnly;
  errorsOnly.addEventListener("change", () => { st.errorsOnly = errorsOnly.checked; refreshMessages(true); });
  const filter = h("input", { type: "text", placeholder: "filter text…", value: st.filter });
  filter.addEventListener("input", () => { st.filter = filter.value; refreshMessages(true); });
  return [
    h("div", { class: "row" }, filter, h("label", { for: "errors-only" }, errorsOnly, " errors only"), pause,
      h("span", { class: "hint" }, "Last 200 messages, newest first, exactly as received (\\xNN = non-text bytes).")),
    h("div", { style: { overflowX: "auto" } },
      h("table", { class: "messages" },
        h("thead", {}, h("tr", {}, h("th", {}, "Received (UTC)"), h("th", {}, "Result"), h("th", {}, "Data"))),
        h("tbody", { id: "msg-body" }))),
  ];
}

async function refreshMessages(force = false) {
  const body = $("msg-body");
  if (st.tab !== "messages" || !body || !st.selected || (st.paused && !force)) return;
  const src = current();
  const msgs = await api(`/api/sources/${enc(st.selected)}/messages?limit=200`);
  const f = st.filter.toLowerCase();
  body.replaceChildren(...msgs
    .filter((m) => (!f || m.text.toLowerCase().includes(f)) && (!st.errorsOnly || m.error))
    .map((m) => {
      const result = m.error ? `✗ ${m.error}` : !src?.config.parser ? "raw" : m.samples ? `✓ ${m.samples}` : "– ignored";
      return h("tr", { class: m.error ? "err" : m.samples ? null : "none" },
        h("td", { class: "t" }, m.received.slice(11, 23)),
        h("td", { class: "r" }, result),
        h("td", {}, m.text.trimEnd()));
    }));
}

// ---------- channels ----------
function channelsView() {
  return h("div", {},
    h("p", { class: "hint" }, "Values this source produces, as used by the map, events and exports."),
    h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Channel"), h("th", {}, "Value"), h("th", {}, "Unit"), h("th", {}, "Quality"), h("th", {}, "Age"))),
      h("tbody", { id: "ch-body" })));
}

async function refreshChannels() {
  const body = $("ch-body");
  if (st.tab !== "channels" || !body || !st.selected) return;
  const { channels } = await api(`/api/sources/${enc(st.selected)}`);
  const now = serverNow();
  const rows = Object.entries(channels).sort(([a], [b]) => a.localeCompare(b));
  body.replaceChildren(...(rows.length ? rows.map(([k, v]) =>
    h("tr", {},
      h("td", { class: "mono" }, k), h("td", { class: "num" }, fmt(v.value)), h("td", {}, v.unit || ""),
      h("td", { class: `state-${v.quality === "good" ? "ok" : v.quality === "bad" ? "failed" : "stale"}` }, v.quality),
      h("td", { class: "num" }, fmtAge(Math.max(0, (now - Date.parse(v.received)) / 1000)))))
    : [h("tr", {}, h("td", { colspan: 5, class: "muted" }, "No values yet."))]));
}

// ---------- live updates ----------
onLive("health", (health) => {
  const byName = new Map(health.sources.map((s) => [s.name, s]));
  for (const s of st.sources) s.status = byName.get(s.config.name) || s.status;
  renderList();
  renderState();
  if (st.tab === "overview" && !st.creating) renderTab();
});
onLive("settings", async ({ doc }) => {
  if (doc !== "sources") return;
  await loadSources(); // changed here or by another user
  if (st.tab !== "settings" && !st.creating) renderDetail();
});

setInterval(() => {
  refreshMessages().catch(() => {});
  refreshChannels().catch(() => {});
}, 1000);

$("add").addEventListener("click", () => {
  st.creating = true;
  renderList();
  renderDetail();
});

initPage();
(async () => {
  st.plugins = await api("/api/plugins");
  const [name, tab] = location.hash.slice(1).split("/").map(decodeURIComponent);
  st.selected = name || null;
  if (TABS.some(([id]) => id === tab)) st.tab = tab;
  await loadSources();
  renderDetail();
})().catch((e) => toast(e.message, "bad"));
