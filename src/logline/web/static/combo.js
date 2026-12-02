// A text field with a drop-down list of choices (channel pickers in the settings).
// Unlike a <datalist>, the list opens with ALL choices on focus or click, even when the
// field holds a value; typing filters it (any part of the name, any case); × clears the
// field. Choosing or clearing sets the field and fires "input" and "change" on it, so
// code listening on the field (or a form around it) sees it like typing.
import { h } from "/static/common.js";

const MAX_SHOWN = 300;

/**
 * combo({ value, options, placeholder, attrs }) → { el, input }
 *   options: array of strings, or a function returning one (read each time it opens)
 *   attrs: extra attributes for the <input> (class, data-*, oninput, …)
 */
export function combo({ value = "", options = [], placeholder = "(none)", attrs = {} } = {}) {
  const input = h("input", { type: "text", value, placeholder, autocomplete: "off", spellcheck: "false", ...attrs });
  const list = h("div", { class: "combo-list", role: "listbox", hidden: true });
  const clear = h("button", { type: "button", class: "combo-clear", title: "Clear", tabindex: -1 }, "×");
  const el = h("span", { class: "combo" }, input, clear, list);
  let filter = null; // null = show everything (just opened); a string once the user types
  let active = -1;
  let shown = [];

  const all = () => (typeof options === "function" ? options() : options) || [];

  function render() {
    const q = filter?.toLowerCase() || "";
    const matches = q ? all().filter((o) => o.toLowerCase().includes(q)) : all();
    shown = matches.slice(0, MAX_SHOWN);
    if (active >= shown.length) active = shown.length - 1;
    list.replaceChildren(
      ...shown.map((o, i) => h("div", {
        class: "combo-item" + (o === input.value ? " current" : "") + (i === active ? " active" : ""),
        role: "option",
        // mousedown, not click: runs before the input loses focus
        onmousedown: (e) => { e.preventDefault(); choose(o); },
      }, o)),
      ...(matches.length > shown.length ? [h("div", { class: "combo-more" }, `… ${matches.length - shown.length} more: type to narrow down`)] : []),
      ...(!matches.length ? [h("div", { class: "combo-more" }, all().length ? "No match" : "No channels received yet")] : []));
    list.querySelector(".active, .current")?.scrollIntoView({ block: "nearest" });
  }
  function open() {
    if (!list.hidden) return;
    filter = null;
    active = -1;
    list.hidden = false;
    render();
  }
  function close() { list.hidden = true; }
  function set(v) {
    input.value = v;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }
  function choose(v) { set(v); close(); }

  input.addEventListener("focus", open);
  input.addEventListener("click", open);
  input.addEventListener("blur", close);
  input.addEventListener("input", (e) => {
    if (!e.isTrusted) return; // set() by choose/clear
    filter = input.value;
    active = -1;
    list.hidden = false;
    render();
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (list.hidden) open();
      active = Math.max(0, Math.min(shown.length - 1, active + (e.key === "ArrowDown" ? 1 : -1)));
      render();
    } else if (e.key === "Enter" && !list.hidden && active >= 0) {
      e.preventDefault();
      choose(shown[active]);
    } else if (e.key === "Escape" && !list.hidden) {
      e.stopPropagation();
      close();
    }
  });
  clear.addEventListener("mousedown", (e) => { e.preventDefault(); set(""); input.focus(); filter = null; list.hidden = false; render(); });
  return { el, input }; // × is hidden by CSS while the field is empty (:placeholder-shown)
}
