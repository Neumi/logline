// Sonar page: the echogram of an Open Echo sonar over the whole window, with the current
// ping at the right (sonar.js). Range, gain and the bottom line are kept per display.
import { $, h, initPage } from "/static/common.js";
import { createSonarView, sonars } from "/static/sonar.js";

initPage();
const view = createSonarView($("sonar"), { ascan: true, prefs: "sonar.page" });
const o = view.options;
const src = $("sonar-source"), range = $("sonar-range"), gain = $("sonar-gain"), line = $("sonar-line");
range.value = String(o.range);
gain.value = String(o.gain);
line.checked = o.line;
range.addEventListener("change", () => view.setOptions({ range: range.value }));
gain.addEventListener("input", () => view.setOptions({ gain: Number(gain.value) }));
line.addEventListener("change", () => view.setOptions({ line: line.checked }));
src.addEventListener("change", () => view.setOptions({ source: src.value }));
// the list of sonars: as they start sending
setInterval(() => {
  const names = sonars();
  if (names.join() === [...src.options].map((x) => x.value).join()) return;
  src.replaceChildren(...names.map((n) => h("option", { value: n, selected: n === view.options.source }, n)));
  if (!names.length) src.append(h("option", { value: "" }, "(none)"));
}, 1000);
