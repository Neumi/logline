// Build input forms from the JSON schema of a plugin's pydantic Options model, so
// every source/parser — including third-party plugins — gets a settings form.
import { h } from "/static/common.js";
import { combo } from "/static/combo.js";

/** Normalise a property schema: returns {type, nullable, enum, items, ...}. */
function describe(prop) {
  if (prop.anyOf) {
    const nonNull = prop.anyOf.filter((p) => p.type !== "null");
    const nullable = nonNull.length < prop.anyOf.length;
    if (nonNull.length === 1) return { ...prop, ...nonNull[0], nullable, anyOf: undefined };
    return { ...prop, type: "json", nullable };
  }
  if (prop.$ref || prop.allOf) return { ...prop, type: "json" };
  return { ...prop, nullable: false };
}

function scalarArray(d) {
  return d.type === "array" && d.items && ["string", "number", "integer"].includes(d.items.type);
}

/**
 * Render a form for `schema` filled with `values`.
 * Returns {el, read()}; read() returns the options object (unset fields omitted so
 * defaults apply) or throws an Error listing invalid fields.
 * `choices`: for text fields marked "x-choices" in the schema (e.g. "serial-ports"),
 * {name: {options, empty, onopen}}: a text field with a drop-down of suggestions
 * (combo.js); `options` as for combo(), `onopen(box)` runs when the field gets the focus
 * (box: the combo, whose refresh() shows changed options).
 */
export function schemaForm(schema, values = {}, choices = {}) {
  const required = new Set(schema.required || []);
  const fields = [];
  const el = h("div", { class: "form" });
  const props = Object.entries(schema.properties || {});
  if (!props.length) el.append(h("div", { class: "full muted" }, "No options."));

  for (const [key, raw] of props) {
    const d = describe(raw);
    const value = values[key];
    const id = `f-${key}-${Math.random().toString(36).slice(2, 7)}`;
    let input;
    let read;

    if (d.enum) {
      input = h("select", { id }, !required.has(key) ? h("option", { value: "" }, "(default)") : null,
        d.enum.map((v) => h("option", { value: v, selected: v === value }, v)));
      read = () => input.value || undefined;
    } else if (d.type === "boolean") {
      input = h("input", { id, type: "checkbox" });
      input.checked = value ?? d.default ?? false;
      read = () => input.checked;
    } else if (d.type === "integer" || d.type === "number") {
      input = h("input", {
        id, type: "number", step: d.type === "integer" ? 1 : "any",
        min: d.minimum ?? d.exclusiveMinimum, max: d.maximum ?? d.exclusiveMaximum,
        placeholder: d.default ?? "",
      });
      if (value !== undefined && value !== null) input.value = value;
      read = () => {
        if (input.value === "") return undefined;
        const n = Number(input.value);
        if (!Number.isFinite(n) || (d.type === "integer" && !Number.isInteger(n))) {
          throw new Error(`${key}: not a valid ${d.type}`);
        }
        return n;
      };
    } else if (d.type === "string" && choices[d["x-choices"]]) {
      const c = choices[d["x-choices"]];
      const box = combo({ value: value ?? "", options: c.options, placeholder: d.default ?? "", empty: c.empty, attrs: { id } });
      if (c.onopen) box.input.addEventListener("focus", () => c.onopen(box));
      input = box.el;
      read = () => (box.input.value === "" ? undefined : box.input.value);
    } else if (d.type === "string") {
      input = h("input", { id, type: "text", placeholder: d.default ?? "" });
      if (value !== undefined && value !== null) input.value = value;
      read = () => (input.value === "" ? undefined : input.value);
    } else if (scalarArray(d)) {
      input = h("input", { id, type: "text", placeholder: "comma separated" });
      if (Array.isArray(value)) input.value = value.join(", ");
      read = () => {
        if (input.value.trim() === "") return undefined;
        const parts = input.value.split(",").map((s) => s.trim()).filter(Boolean);
        return d.items.type === "string" ? parts : parts.map(Number);
      };
    } else {
      input = h("textarea", { id, placeholder: d.default !== undefined ? JSON.stringify(d.default) : "JSON" });
      if (value !== undefined && value !== null) input.value = JSON.stringify(value, null, 1);
      read = () => {
        if (input.value.trim() === "") return undefined;
        try { return JSON.parse(input.value); } catch (e) { throw new Error(`${key}: invalid JSON (${e.message})`); }
      };
    }

    el.append(h("label", { for: id }, key, required.has(key) ? " *" : ""), input);
    const help = [d.description, d.default !== undefined && d.default !== null ? `default: ${JSON.stringify(d.default)}` : null]
      .filter(Boolean).join(" · ");
    if (help) el.append(h("div", { class: "help" }, help));
    fields.push({ key, read, required: required.has(key) });
  }

  return {
    el,
    read() {
      const out = {};
      const errors = [];
      for (const f of fields) {
        try {
          const v = f.read();
          if (v === undefined) {
            if (f.required) errors.push(`${f.key}: required`);
          } else out[f.key] = v;
        } catch (e) { errors.push(e.message); }
      }
      if (errors.length) throw new Error(errors.join("\n"));
      return out;
    },
  };
}
