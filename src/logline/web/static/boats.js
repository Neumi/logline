// Settings → Boat: the boat setups (core/boats.py BoatSetup) — dimensions, hull, where
// the GPS antenna and the depth transducer sit, which channels carry the boat's data —
// and which boat is in use.
import { $, api, h, initPage, onLive, toast } from "/static/common.js";
import { combo } from "/static/combo.js";
import { exportLink, importButton } from "/static/setupfiles.js";
import { hullOutline } from "/static/geo.js";

const enc = encodeURIComponent;
const st = { boats: [], active: null, selected: null, creating: false, channels: [] };
const current = () => st.boats.find((b) => b.id === st.selected);

const CHANNELS = [
  ["lat", "Latitude", "GPS"], ["lon", "Longitude", "GPS"], ["cog", "COG", "course over ground, °T"], ["sog", "SOG", "speed over ground, kn"],
  ["heading", "Heading", "°T (a leading - negates)"], ["stw", "STW", "speed through water, kn"],
  ["depth", "Depth", "below the transducer, m"], ["wind_angle", "Wind angle", "apparent, ° from the bow"],
  ["wind_speed", "Wind speed", "apparent, kn"], ["water_temp", "Water temp.", "°C"],
];
// the field each value has from the NMEA 0183, Signal K and gpsd parsers
const FIELDS = { lat: "lat", lon: "lon", cog: "cog", sog: "sog", heading: "heading", stw: "stw",
  depth: "depth_below_transducer", wind_angle: "wind_angle", wind_speed: "wind_speed", water_temp: "water_temp" };
const HULLS = { monohull: "Monohull", catamaran: "Catamaran", trimaran: "Trimaran", motor: "Motor boat", dinghy: "Dinghy" };

async function load() {
  const [boats, lib] = await Promise.all([api("/api/boats"), api("/api/boats/library")]);
  st.boats = boats;
  st.active = lib.active;
  $("lib-dir").textContent = lib.dir;
  $("problems").textContent = Object.entries(lib.problems || {}).map(([file, err]) => `${file}: ${err}`).join("\n");
  if (!st.creating && !current()) st.selected = st.active || boats[0]?.id;
  renderList();
  renderDetail();
}

function renderList() {
  $("list").replaceChildren(...st.boats.map((b) => h("div", {
    class: "list-item" + (b.id === st.selected && !st.creating ? " selected" : ""),
    onclick: () => { st.selected = b.id; st.creating = false; renderList(); renderDetail(); },
  }, h("div", {}, h("b", {}, b.name), b.id === st.active ? h("span", { class: "active-tag", style: { color: "var(--ok)" } }, "in use") : null),
  h("div", { class: "meta" }, `${HULLS[b.hull]} · ${b.length} × ${b.beam} m · draft ${b.draft} m`))));
  $("files").replaceChildren(importButton("boats", (b) => { st.selected = b.id; load(); }));
}

/** Top view: hull, GPS antenna (blue) and transducer (orange), bow up. */
function preview(b) {
  const L = Math.max(b.length, 1), B = Math.max(b.beam, 0.5);
  const scale = Math.min(170 / L, 300 / (B * 3));
  const pt = (fwd, stbd) => `${(180 + stbd * scale).toFixed(1)},${(100 - fwd * scale).toFixed(1)}`;
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 360 200");
  svg.setAttribute("class", "hull-preview");
  const dot = (o, color, label) => `<circle cx="${180 + o.starboard * scale}" cy="${100 - o.forward * scale}" r="4" fill="${color}"><title>${label}</title></circle>`;
  svg.innerHTML = `<line x1="180" y1="5" x2="180" y2="195" stroke="#30363d" stroke-dasharray="3 3"/>`
    + `<polygon points="${hullOutline(b).map(([f, s]) => pt(f, s)).join(" ")}" fill="${b.color}" fill-opacity=".85" stroke="#000"/>`
    + `<circle cx="180" cy="100" r="2.5" fill="#000"><title>reference point (midships)</title></circle>`
    + dot(b.gnss_offset, "#58a6ff", "GPS antenna") + dot(b.transducer_offset, "#ff7b00", "depth transducer")
    + `<text x="8" y="16" fill="#8b949e" font-size="11">bow ↑ · ${b.length} m × ${b.beam} m</text>`
    + `<text x="8" y="190" fill="#58a6ff" font-size="11">● GPS</text><text x="60" y="190" fill="#ff7b00" font-size="11">● transducer</text>`;
  return svg;
}

function renderDetail() {
  const b = st.creating ? null : current();
  const isNew = !b;
  const v = b || { id: "", name: "", kind: "sail", hull: "monohull", length: 10, beam: 3.4, draft: 1.8, air_draft: null, color: "#f2f2f2",
    gnss_offset: { forward: -4.5, starboard: 0, down: -1.5 }, transducer_offset: { forward: 1.2, starboard: 0, down: 0.6 },
    channels: Object.fromEntries(CHANNELS.map(([k]) => [k, null])), mmsi: "", call_sign: "", notes: "" };
  const f = {};
  const input = (key, attrs) => (f[key] = h("input", { value: v[key] ?? "", ...attrs }));
  const number = (key, attrs = {}) => input(key, { type: "number", step: "any", ...attrs });
  const offset = (key) => {
    const o = v[key];
    f[key] = ["forward", "starboard", "down"].map((k) => h("input", { type: "number", step: "any", value: o[k], title: k, style: { width: "5.5rem" } }));
    return h("div", { class: "row tight" }, ...f[key].flatMap((el, i) => [h("span", { class: "muted" }, ["fwd", "stbd", "down"][i]), el]), h("span", { class: "muted" }, "m"));
  };
  // *.field: from whichever source sends it (separate devices: GPS, echo sounder, …)
  const channelNames = () => [...Object.values(FIELDS).map((f) => `*.${f}`), ...st.channels.map((c) => c.channel)];
  const ch = Object.fromEntries(CHANNELS.map(([k]) => [k, combo({ value: v.channels[k] || "", options: channelNames, placeholder: "(not available)" })]));
  const sources = ["*", ...[...new Set(st.channels.map((c) => c.channel.split(".")[0]))].sort()];
  const fromSource = h("select", { title: "Set every channel to this data source", onchange: (e) => {
    const src = e.target.value;
    e.target.value = "";
    if (!src) return;
    const have = new Set(st.channels.map((c) => c.channel));
    for (const [k, field] of Object.entries(FIELDS)) {
      const name = `${src}.${field}`;
      // a channel the source doesn't send (yet): set it anyway when it sends nothing at all
      if (src === "*" || have.has(name) || ![...have].some((c) => c.startsWith(`${src}.`))) ch[k].input.value = name;
    }
    form.dispatchEvent(new Event("input"));
    toast(`Channels set to ${src}: check them, then Save.`);
  } }, h("option", { value: "" }, "Take all from a source…"), sources.map((x) => h("option", { value: x }, x === "*" ? "* (any source that sends it)" : x)));
  const hull = h("select", {}, Object.entries(HULLS).map(([k, label]) => h("option", { value: k, selected: k === v.hull }, label)));
  const kind = h("select", {}, [["sail", "Sailing boat"], ["motor", "Motor boat"]].map(([k, l]) => h("option", { value: k, selected: k === v.kind }, l)));
  const notes = h("textarea", { rows: 2 }, v.notes || "");
  const errors = h("div", { class: "error-box" });
  const pv = h("div", {}, preview(v));

  function read() {
    const n = (el) => (el.value === "" ? null : Number(el.value));
    const off = (key) => Object.fromEntries(["forward", "starboard", "down"].map((k, i) => [k, Number(f[key][i].value) || 0]));
    return {
      id: f.id.value.trim(), name: f.name.value.trim(), kind: kind.value, hull: hull.value,
      length: n(f.length), beam: n(f.beam), draft: n(f.draft), air_draft: n(f.air_draft), color: f.color.value,
      gnss_offset: off("gnss_offset"), transducer_offset: off("transducer_offset"),
      channels: Object.fromEntries(CHANNELS.map(([k]) => [k, ch[k].input.value.trim() || null])),
      mmsi: f.mmsi.value.trim(), call_sign: f.call_sign.value.trim(), notes: notes.value,
    };
  }
  async function save() {
    errors.textContent = "";
    const body = read();
    try {
      await api(isNew ? "/api/boats" : `/api/boats/${enc(v.id)}`, { method: isNew ? "POST" : "PUT", body });
      toast(`${body.name} saved.`);
      st.creating = false;
      st.selected = body.id;
      await load();
    } catch (e) { errors.textContent = e.message; }
  }
  async function use() {
    try {
      const s = await api("/api/nav/settings");
      await api("/api/nav/settings", { method: "PUT", body: { ...s, active_boat: v.id } });
      toast(`${v.name} is the boat in use.`);
      await load();
    } catch (e) { toast(e.message, "bad"); }
  }

  const form = h("div", { class: "form" },
    h("label", {}, "Id *"), input("id", { type: "text", disabled: !isNew, placeholder: "e.g. my-boat" }),
    h("div", { class: "help" }, isNew ? "Lowercase letters, digits, - and _: the file name; cannot be changed later." : "The file name: cannot be changed."),
    h("label", {}, "Name *"), input("name", { type: "text", maxlength: 100 }),
    h("label", {}, "Type"), h("div", { class: "row tight" }, kind, hull),
    h("label", {}, "Length over all"), h("span", {}, number("length", { min: 0.5, max: 100 }), " m"),
    h("label", {}, "Beam"), h("span", {}, number("beam", { min: 0.3, max: 40 }), " m"),
    h("label", {}, "Draft"), h("span", {}, number("draft", { min: 0, max: 15 }), " m"),
    h("div", { class: "help" }, "Used for the depth under the keel and the shallow alarm."),
    h("label", {}, "Air draft"), h("span", {}, number("air_draft", { min: 0, max: 100 }), " m (masthead)"),
    h("label", {}, "Colour"), input("color", { type: "color" }),
    h("label", {}, "GPS antenna"), offset("gnss_offset"),
    h("div", { class: "help" }, "From the reference point (midships, on the centreline, at the waterline): metres forward, to starboard, down (above the water: negative). Places the hull right on the chart."),
    h("label", {}, "Depth transducer"), offset("transducer_offset"),
    h("div", { class: "help" }, "Its depth below the waterline (down) is added to the sounder's reading."),
    h("label", {}, "MMSI"), input("mmsi", { type: "text", maxlength: 9, pattern: "[0-9]*" }),
    h("label", {}, "Call sign"), input("call_sign", { type: "text", maxlength: 16 }),
    h("label", {}, "Notes"), notes,
    h("fieldset", {}, h("legend", {}, "Channels (source.field)"),
      h("div", { class: "form" }, CHANNELS.flatMap(([k, label, help]) => [h("label", { title: help }, label), ch[k].el])),
      h("div", { class: "row tight" }, fromSource),
      h("div", { class: "hint" }, "Which channel carries each value: pick from the channels the data sources produce. *.field takes it from whichever source sends it "
        + "(the first in the list of data sources), for separate devices like a GPS, a compass and an echo sounder. A leading - negates a value. "
        + "NMEA 0183, Signal K and gpsd sources use the same field names, so “Take all from a source” sets them all at once.")),
  );
  form.addEventListener("input", () => { try { pv.replaceChildren(preview({ ...v, ...read() })); } catch {} });

  $("detail").replaceChildren(
    h("div", { class: "row" }, h("h2", { style: { flex: 1, margin: 0 } }, isNew ? "New boat" : v.name),
      !isNew && v.id !== st.active ? h("button", { class: "primary", onclick: use }, "Use this boat") : null,
      !isNew && v.id === st.active ? h("span", { class: "badge ok" }, "in use") : null,
      isNew ? null : exportLink("boats", v.id),
      isNew ? null : h("button", { class: "danger", disabled: v.id === st.active, title: v.id === st.active ? "The boat in use cannot be deleted" : "", onclick: async () => {
        if (!confirm(`Delete ${v.name}? The file moves to the library's trash.`)) return;
        try { await api(`/api/boats/${enc(v.id)}`, { method: "DELETE" }); st.selected = null; await load(); } catch (e) { toast(e.message, "bad"); }
      } }, "Delete")),
    pv, form, errors,
    h("div", { class: "row" }, h("button", { class: "primary", onclick: save }, isNew ? "Create" : "Save"),
      isNew ? h("button", { onclick: () => { st.creating = false; renderList(); renderDetail(); } }, "Cancel") : null));
}

$("add").addEventListener("click", () => { st.creating = true; renderList(); renderDetail(); });
$("reload").addEventListener("click", async () => {
  try { await api("/api/boats/reload", { method: "POST" }); toast("Library read again."); await load(); } catch (e) { toast(e.message, "bad"); }
});
onLive("settings", ({ doc }) => { if (doc === "boats" || doc === "nav") load().catch(console.error); });
initPage();
api("/api/channels").then((c) => { st.channels = c; }).catch(() => {});
load().catch((e) => toast(e.message, "bad"));
