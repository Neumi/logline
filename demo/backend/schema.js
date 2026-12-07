// Checks request bodies against the JSON schemas of the real server's pydantic models
// (exported into fixtures.json by demo/build.py) and fills in their defaults, so the
// demo accepts and rejects what Logline itself does. Covers the parts of JSON Schema
// pydantic emits for these models; errors come out like FastAPI's 422 details.

export class ValidationError extends Error {
  constructor(detail) {
    super(detail.map((d) => `${d.loc.slice(1).join(".")}: ${d.msg}`).join("; "));
    this.detail = detail;
  }
}

const clone = (v) => (v === undefined ? v : JSON.parse(JSON.stringify(v)));
const typeOk = {
  string: (v) => typeof v === "string",
  number: (v) => typeof v === "number" && Number.isFinite(v),
  integer: (v) => Number.isInteger(v),
  boolean: (v) => typeof v === "boolean",
  null: (v) => v === null,
  array: Array.isArray,
  object: (v) => v !== null && typeof v === "object" && !Array.isArray(v),
};

/** → the value with defaults filled in; throws ValidationError. */
export function validate(schema, data, root = schema) {
  const errors = [];
  const value = check(schema, data, ["body"], root, errors);
  if (errors.length) throw new ValidationError(errors);
  return value;
}

function resolve(s, root) {
  while (s && s.$ref) {
    const path = s.$ref.replace(/^#\//, "").split("/");
    const rest = { ...s };
    delete rest.$ref;
    s = { ...path.reduce((o, k) => o[k], root), ...rest };
  }
  return s;
}

function check(schema, v, loc, root, errors) {
  const s = resolve(schema, root);
  if (!s || Object.keys(s).length === 0) return v;
  const err = (msg, type = "value_error") => { errors.push({ type, loc, msg, input: v }); return v; };
  if (s.anyOf || s.oneOf) {
    for (const alt of s.anyOf || s.oneOf) {
      const e = [];
      const out = check(alt, v, loc, root, e);
      if (!e.length) return out;
    }
    return err("Input does not match any allowed type");
  }
  if (s.allOf) return s.allOf.reduce((x, part) => check(part, x, loc, root, errors), v);
  if ("const" in s && v !== s.const) return err(`Input should be ${JSON.stringify(s.const)}`, "literal_error");
  if (s.enum && !s.enum.includes(v)) return err(`Input should be ${s.enum.map((x) => JSON.stringify(x)).join(", ")}`, "enum");
  const types = Array.isArray(s.type) ? s.type : s.type ? [s.type] : null;
  if (types) {
    // pydantic (lax mode) takes an integer for a float and a whole float for an integer
    if (types.includes("integer") && typeof v === "number" && Number.isInteger(v)) { /* ok */ }
    else if (!types.some((t) => typeOk[t](v))) return err(`Input should be a valid ${types.join(" or ")}`, "type_error");
  }
  if (typeof v === "number") {
    if (s.minimum !== undefined && v < s.minimum) return err(`Input should be greater than or equal to ${s.minimum}`);
    if (s.maximum !== undefined && v > s.maximum) return err(`Input should be less than or equal to ${s.maximum}`);
    if (s.exclusiveMinimum !== undefined && v <= s.exclusiveMinimum) return err(`Input should be greater than ${s.exclusiveMinimum}`);
    if (s.exclusiveMaximum !== undefined && v >= s.exclusiveMaximum) return err(`Input should be less than ${s.exclusiveMaximum}`);
  }
  if (typeof v === "string") {
    if (s.minLength !== undefined && v.length < s.minLength) return err(`String should have at least ${s.minLength} character${s.minLength === 1 ? "" : "s"}`);
    if (s.maxLength !== undefined && v.length > s.maxLength) return err(`String should have at most ${s.maxLength} characters`);
    if (s.pattern && !new RegExp(s.pattern, "u").test(v)) return err(`String should match pattern '${s.pattern}'`);
  }
  if (Array.isArray(v)) {
    if (s.minItems !== undefined && v.length < s.minItems) return err(`List should have at least ${s.minItems} item${s.minItems === 1 ? "" : "s"}`);
    if (s.maxItems !== undefined && v.length > s.maxItems) return err(`List should have at most ${s.maxItems} items`);
    return v.map((x, i) => check(s.prefixItems?.[i] ?? s.items ?? {}, x, [...loc, i], root, errors));
  }
  if (typeOk.object(v) && (s.properties || s.additionalProperties !== undefined)) {
    const out = {};
    const props = s.properties || {};
    for (const [k, ps] of Object.entries(props)) {
      if (k in v) out[k] = check(ps, v[k], [...loc, k], root, errors);
      else if (s.required?.includes(k)) errors.push({ type: "missing", loc: [...loc, k], msg: "Field required", input: v });
      else {
        const d = resolve(ps, root);
        // pydantic writes no default for default_factory fields: an empty object or list
        if (d && "default" in d) out[k] = clone(d.default);
        else if (d && d.type === "object") out[k] = check(d, {}, [...loc, k], root, errors);
        else if (d && d.type === "array") out[k] = [];
      }
    }
    for (const [k, x] of Object.entries(v)) {
      if (k in props) continue;
      if (s.additionalProperties === false) errors.push({ type: "extra_forbidden", loc: [...loc, k], msg: "Extra inputs are not permitted", input: x });
      else out[k] = typeof s.additionalProperties === "object" ? check(s.additionalProperties, x, [...loc, k], root, errors) : x;
    }
    return out;
  }
  return v;
}

/** A JSON schema for a source kind's options, as pydantic writes it. */
export function optionsSchema(title, properties) {
  const props = {};
  for (const [k, p] of Object.entries(properties)) props[k] = { title: k.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()), ...p };
  return { title, type: "object", properties: props, additionalProperties: false };
}
