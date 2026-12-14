// The demo's serial port picker: GET /api/serial-ports and POST /api/serial-ports/request
// answered from the browser's Web Serial ports (demo/backend/webserial.js, server.js).
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { afterEach, test } from "node:test";
import { fileURLToPath } from "node:url";

import { describePort, listPorts } from "../backend/webserial.js";

const port = (info) => ({ getInfo: () => info });
const GPS = port({ usbVendorId: 0x1546, usbProductId: 0x01a7 });
const CH340 = port({ usbVendorId: 0x1a86, usbProductId: 0x7523 });
const BT = port({ bluetoothServiceClassId: "00001101-0000-1000-8000-00805f9b34fb" });

/** A fake navigator.serial: `granted` ports, and what the browser's chooser does. */
function fakeSerial(granted, chooser) {
  Object.defineProperty(globalThis.navigator, "serial", {
    configurable: true,
    value: { getPorts: async () => granted, requestPort: chooser },
  });
}
afterEach(() => { delete globalThis.navigator.serial; });

test("ports are described like the server's sources/serialports.py", () => {
  assert.deepEqual(describePort(GPS), { device: "1546:01a7", by_id: null, description: "USB serial, u-blox", hwid: "USB VID:PID=1546:01A7" });
  assert.equal(describePort(CH340).description, "USB serial, WCH (CH340)");
  assert.deepEqual(describePort(BT), { device: "serial", by_id: null, description: "Bluetooth serial port", hwid: "" });
});

test("the list: the allowed ports, then the step that asks for another", async () => {
  assert.deepEqual(await listPorts(), []); // no Web Serial (Firefox, Safari)
  fakeSerial([GPS, CH340], async () => GPS);
  const got = await listPorts();
  // the action is a name: the frontend makes the path, so the demo's base path is put in front
  assert.deepEqual(got.map((p) => p.device ?? p.action), ["1546:01a7", "1a86:7523", "request"]);
  assert.match(got[2].label, /Allow another port/);
});

const here = fileURLToPath(new URL(".", import.meta.url));
const fixturesPath = process.env.LOGLINE_FIXTURES || `${here}../_site/demo/fixtures.json`;

test("the API routes", { skip: !existsSync(fixturesPath) && "no fixtures.json: run python demo/build.py" }, async () => {
  const { Runtime } = await import("../backend/runtime.js");
  const { Server } = await import("../backend/server.js");
  const { Store } = await import("../backend/store.js");
  const storage = new Map();
  const mem = { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k), key: (i) => [...storage.keys()][i] ?? null, get length() { return storage.size; } };
  const rt = new Runtime(JSON.parse(readFileSync(fixturesPath, "utf-8")), new Store(mem));
  const srv = new Server(rt, { charts: { charts: [] }, osmTileUrl: "" });
  const call = (method, path) => srv.handle({ method, path, query: new URLSearchParams(), body: null });

  fakeSerial([CH340], async () => GPS);
  assert.equal((await call("GET", "/api/serial-ports")).body.length, 2);
  assert.deepEqual((await call("POST", "/api/serial-ports/request")).body, { device: "1546:01a7" });
  fakeSerial([], async () => { throw Object.assign(new Error("No port selected by the user."), { name: "NotFoundError" }); });
  const cancelled = await call("POST", "/api/serial-ports/request");
  assert.equal(cancelled.status, 400);
  assert.equal(cancelled.body.detail, "No port chosen.");
  // the webserial kind's port field asks for the picker
  assert.equal(rt.plugins.sources.webserial.schema.properties.port["x-choices"], "serial-ports");
});
