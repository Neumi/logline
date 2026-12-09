// A context menu (right-click, or a long press on a touch screen) at a screen position.
import { h } from "/static/common.js";

let open = null;

export function closeMenu() {
  open?.remove();
  open = null;
}

/**
 * showMenu(x, y, items, title)
 *   items: [{label, action, hint, danger, disabled, checked}] — "-" for a separator
 *   title: an element or text for the head (e.g. the position clicked)
 */
export function showMenu(x, y, items, title) {
  closeMenu();
  const rows = items.filter(Boolean).map((it) => {
    if (it === "-") return h("div", { class: "ctx-sep" });
    return h("button", {
      class: "ctx-item" + (it.danger ? " danger" : "") + (it.primary ? " primary" : ""),
      disabled: it.disabled,
      onclick: (e) => { e.stopPropagation(); closeMenu(); it.action?.(); },
    }, h("span", { class: "ctx-check" }, it.checked ? "✓" : ""), h("span", { class: "ctx-label" }, it.label), it.hint ? h("kbd", {}, it.hint) : null);
  });
  // no separators at the ends or twice in a row
  const clean = rows.filter((r, i) => !(r.className === "ctx-sep" && (i === 0 || i === rows.length - 1 || rows[i - 1].className === "ctx-sep")));
  const menu = h("div", { class: "ctx-menu", role: "menu", oncontextmenu: (e) => e.preventDefault() },
    title ? h("div", { class: "ctx-title" }, title) : null, ...clean);
  document.body.append(menu);
  const r = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(4, Math.min(x, innerWidth - r.width - 4))}px`;
  menu.style.top = `${Math.max(4, Math.min(y, innerHeight - r.height - 4))}px`;
  open = menu;
  menu.querySelector("button:not([disabled])")?.focus({ preventScroll: true });
  return menu;
}

document.addEventListener("pointerdown", (e) => { if (open && !open.contains(e.target)) closeMenu(); }, true);
document.addEventListener("keydown", (e) => {
  if (!open) return;
  if (e.key === "Escape") { closeMenu(); e.stopPropagation(); return; }
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    const items = [...open.querySelectorAll("button:not([disabled])")];
    const i = items.indexOf(document.activeElement);
    items[(i + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length]?.focus();
    e.preventDefault();
  }
}, true);
window.addEventListener("blur", closeMenu);
window.addEventListener("resize", closeMenu);
