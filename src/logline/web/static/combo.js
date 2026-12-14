// A text field with a drop-down list of choices (channel pickers in the settings).
// Unlike a <datalist>, the list opens with ALL choices on focus or click, even when the
// field holds a value; typing filters it (any part of the name, any case); × clears the
// field. Choosing or clearing sets the field and fires "input" and "change" on it, so
// code listening on the field (or a form around it) sees it like typing.
import { h } from "/static/common.js";

const MAX_SHOWN = 300;

/**
 * combo({ value, options, placeholder, empty, attrs }) → { el, input, refresh }
 *   refresh(): show the options again if the list is open (after they changed)
 *   options: array of strings or {value, label} (label shown, value put in the field),
 *     or a function returning one (read each time it opens). {label, run} is an action
 *     instead: choosing it runs run() (from the click), and a string it resolves to is
 *     put in the field. Actions are listed last and kept when typing filters the list.
 *   empty: the text when there are no choices at all
 *   attrs: extra attributes for the <input> (class, data-*, oninput, …)
 */
export function combo({ value = "", options = [], placeholder = "(none)", empty = "No channels received yet", attrs = {} } = {}) {
  const input = h("input", { type: "text", value, placeholder, autocomplete: "off", spellcheck: "false", ...attrs });
  const list = h("div", { class: "combo-list", role: "listbox", hidden: true });
  const clear = h("button", { type: "button", class: "combo-clear", title: "Clear", tabindex: -1 }, "×");
  const el = h("span", { class: "combo" }, input, clear, list);
  let filter = null; // null = show everything (just opened); a string once the user types
  let active = -1;
  let shown = [];

  const all = () => ((typeof options === "function" ? options() : options) || [])
    .map((o) => (typeof o === "string" ? { value: o, label: o } : { ...o, label: o.label ?? o.value }));

  function render() {
    const q = filter?.toLowerCase() || "";
    const choices = all();
    const values = choices.filter((o) => !o.run);
    const found = q ? values.filter((o) => o.label.toLowerCase().includes(q)) : values;
    const actions = choices.filter((o) => o.run);
    shown = [...found.slice(0, MAX_SHOWN), ...actions];
    if (active >= shown.length) active = shown.length - 1;
    const item = (o, i) => h("div", {
        class: "combo-item" + (o.run ? " action" : "") + (!o.run && o.value === input.value ? " current" : "") + (i === active ? " active" : ""),
        role: "option",
        title: o.label,
        // mousedown, not click: runs before the input loses focus
        onmousedown: (e) => { e.preventDefault(); choose(o); },
      }, o.label);
    const kept = Math.min(found.length, MAX_SHOWN);
    list.replaceChildren(
      ...shown.slice(0, kept).map(item),
      ...(found.length > kept ? [h("div", { class: "combo-more" }, `… ${found.length - kept} more: type to narrow down`)] : []),
      ...(!found.length ? [h("div", { class: "combo-more" }, values.length ? "No match" : empty)] : []),
      ...actions.map((o, i) => item(o, kept + i)));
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
  function choose(o) {
    close();
    if (!o.run) { set(o.value); return; }
    Promise.resolve(o.run()).then((v) => { if (typeof v === "string") set(v); });
  }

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
  const refresh = () => { if (!list.hidden) render(); };
  return { el, input, refresh }; // × is hidden by CSS while the field is empty (:placeholder-shown)
}
