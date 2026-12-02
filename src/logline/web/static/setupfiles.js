// Import and export of boat setup files (TOML, the library: storage/library.py).
import { h, toast } from "/static/common.js";

/** A link that downloads the setup's TOML file. ``what``: "boats". */
export function exportLink(what, id) {
  return h("a", { class: "button", href: `/api/${what}/${encodeURIComponent(id)}/export.toml`, download: `${id}.toml`,
    title: "The setup file: share it, or keep it in git" }, "Export file");
}

/** A button that imports .toml setup files; the id is the file name. Calls ``done(item)``. */
export function importButton(what, done) {
  const input = h("input", { type: "file", accept: ".toml,application/toml,text/plain", multiple: true, hidden: true });
  input.addEventListener("change", async () => {
    for (const file of input.files) {
      const id = file.name.replace(/\.toml$/i, "").toLowerCase().replace(/[^a-z0-9_-]/g, "-");
      const text = await file.text();
      const send = (replace) => fetch(`/api/${what}/import?id=${encodeURIComponent(id)}${replace ? "&replace=true" : ""}`, {
        method: "POST", body: text,
        headers: { "Content-Type": "application/toml" },
      });
      try {
        let r = await send(false);
        if (r.status === 409 && confirm(`${file.name}: "${id}" exists already. Replace it with the file?`)) r = await send(true);
        if (r.status === 409) continue;
        const data = await r.json().catch(() => null);
        if (!r.ok) throw new Error(typeof data?.detail === "string" ? data.detail : `${r.status} ${r.statusText}`);
        toast(`${file.name} imported as ${data.name}.`);
        done(data);
      } catch (e) { toast(`${file.name}: ${e.message}`, "bad"); }
    }
    input.value = "";
  });
  return h("span", {}, input, h("button", { onclick: () => input.click(), title: "Add setups from .toml files (the file name is the id)" }, "Import files…"));
}

