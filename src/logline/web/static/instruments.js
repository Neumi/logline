// Instruments page: big windows for what a helmsman reads (SOG, COG, depth, wind, the
// waypoint, AIS, any data channel …), each with a sparkline of the last minutes. Several
// pages (tabs, or swipe / arrow keys), each with its own windows, laid out per display
// (widgets.js). Everything about the boat comes from the navigation state (topic "nav").
import { $, api, h, initPage, onLive } from "/static/common.js";
import { createBoard, loadLayout, saveLayout } from "/static/widgets.js";

const KEY = "instruments.layout.v2";
const DEFAULT = {
  current: 0,
  pages: [
    { name: "Sailing", items: [
      { id: "position", size: "m" }, { id: "sog" }, { id: "cog" }, { id: "heading" }, { id: "stw" },
      { id: "depth" }, { id: "aws" }, { id: "tws" }, { id: "twd" }, { id: "temp" }] },
    { name: "Navigation", items: [
      { id: "navbox", size: "l" }, { id: "dtw" }, { id: "btw" }, { id: "xte" }, { id: "steer" },
      { id: "sog" }, { id: "cog" }, { id: "ttg" }, { id: "ais", size: "m" }] },
  ],
};

const layout = loadLayout(KEY, DEFAULT);
if (!layout.pages?.length) Object.assign(layout, structuredClone(DEFAULT));
layout.current = Math.min(layout.current ?? 0, layout.pages.length - 1);
const ctx = { nav: null, ais: [], settings: null };
const save = () => saveLayout(KEY, layout);

const board = createBoard($("tiles"), {
  items: layout.pages[layout.current].items,
  spark: true,
  onChange: (items) => { layout.pages[layout.current].items = items; save(); },
});

function showPage(i) {
  layout.current = (i + layout.pages.length) % layout.pages.length;
  save();
  board.setItems(layout.pages[layout.current].items);
  board.update(ctx);
  renderTabs();
}

function renderTabs() {
  $("pages").replaceChildren(...layout.pages.map((p, i) =>
    h("button", { class: i === layout.current ? "on" : null, onclick: () => showPage(i) }, p.name)));
  const page = layout.pages[layout.current];
  $("edit-tools").replaceChildren(
    h("button", { title: "A new, empty page", onclick: () => {
      const name = prompt("Name of the new page", `Page ${layout.pages.length + 1}`);
      if (!name) return;
      layout.pages.push({ name: name.trim().slice(0, 30), items: [{ id: "sog" }, { id: "cog" }] });
      showPage(layout.pages.length - 1);
    } }, "+ Page"),
    h("button", { title: "Rename this page", onclick: () => {
      const name = prompt("Name of the page", page.name);
      if (name) { page.name = name.trim().slice(0, 30); save(); renderTabs(); }
    } }, "Rename"),
    h("button", { title: "Move this page to the left", disabled: layout.current === 0, onclick: () => {
      const i = layout.current;
      [layout.pages[i - 1], layout.pages[i]] = [layout.pages[i], layout.pages[i - 1]];
      showPage(i - 1);
    } }, "◀"),
    h("button", { class: "danger", title: "Delete this page", disabled: layout.pages.length < 2, onclick: () => {
      if (!confirm(`Delete the page ${page.name}?`)) return;
      layout.pages.splice(layout.current, 1);
      showPage(Math.max(0, layout.current - 1));
    } }, "Delete page"),
    h("button", { title: "Back to the standard pages (on this display)", onclick: () => {
      if (!confirm("Replace all pages with the standard ones?")) return;
      Object.assign(layout, structuredClone(DEFAULT));
      showPage(0);
    } }, "Reset"));
}

function setEditing(on) {
  board.setEditing(on);
  board.update(ctx);
  $("edit").textContent = on ? "Done" : "Edit windows";
  $("edit").classList.toggle("primary", on);
  $("edit-tools").hidden = !on;
}
$("edit").addEventListener("click", () => setEditing(!board.editing));

document.addEventListener("keydown", (e) => {
  if (e.target.closest("input, textarea, select, dialog")) return;
  if (e.key === "ArrowRight") showPage(layout.current + 1);
  else if (e.key === "ArrowLeft") showPage(layout.current - 1);
  else if (e.key === "e" || e.key === "E") setEditing(!board.editing);
});
// swipe between pages on a touch screen
let touchX = null;
$("tiles").addEventListener("touchstart", (e) => { touchX = e.touches.length === 1 ? e.touches[0].clientX : null; }, { passive: true });
$("tiles").addEventListener("touchend", (e) => {
  if (touchX == null || board.editing) return;
  const dx = e.changedTouches[0].clientX - touchX;
  if (Math.abs(dx) > 90) showPage(layout.current + (dx < 0 ? 1 : -1));
  touchX = null;
});

onLive("hello", (msg) => { ctx.ais = msg.ais || []; if (msg.nav?.boat) { ctx.nav = msg.nav; board.update(ctx); } });
onLive("nav", (nav) => { if (nav?.boat) { ctx.nav = nav; board.update(ctx); } });
onLive("ais", (targets) => { ctx.ais = targets; });
onLive("settings", ({ doc }) => { if (doc === "nav") loadSettings(); });
window.addEventListener("resize", () => board.update(ctx));
const loadSettings = () => api("/api/nav/settings").then((s) => { ctx.settings = s; }).catch(() => {});
renderTabs();
initPage();
loadSettings();
