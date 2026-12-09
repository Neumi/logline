// The History page's "*.field" references (src/logline/web/static/chanref.js).
import assert from "node:assert/strict";
import { test } from "node:test";

import { resolveChannel, resolveChannels } from "../../src/logline/web/static/chanref.js";

const catalog = [
  { channel: "gps.sog", source: "gps", field: "sog", received: "2026-12-09T02:00:05Z" },
  { channel: "nmea.sog", source: "nmea", field: "sog", received: "2026-12-09T02:00:09Z" },
  { channel: "old.sog", source: "old", field: "sog", last: 1700000000 }, // recorded only
  { channel: "log.stw", source: "log", field: "stw", last: 1700000000 },
];

test("*.field: the first source in order with a current value, as core/nav.py any_source", () => {
  assert.equal(resolveChannel("*.sog", catalog, ["nmea", "gps"]), "nmea.sog");
  assert.equal(resolveChannel("*.sog", catalog, ["old", "gps", "nmea"]), "gps.sog"); // old: not current
  assert.equal(resolveChannel("*.sog", catalog), "gps.sog"); // no order: catalogue order
  assert.equal(resolveChannel("-*.stw", catalog), "log.stw"); // none current: the first
  assert.equal(resolveChannel("*.depth", catalog), null);
});

test("other references stay, without the sign", () => {
  assert.equal(resolveChannel("gps.sog", catalog), "gps.sog");
  assert.equal(resolveChannel("-gps.sog", catalog), "gps.sog");
  assert.equal(resolveChannel(null, catalog), null);
});

test("lists drop unknown wildcards and repeats", () => {
  assert.deepEqual(resolveChannels(["*.sog", "gps.sog", "*.depth", "*.stw"], catalog), ["gps.sog", "log.stw"]);
  assert.deepEqual(resolveChannels([], catalog), []);
  // as the page passes it: Map.values(), read once
  const byName = new Map(catalog.map((c) => [c.channel, c]));
  assert.deepEqual(resolveChannels(["*.sog", "*.stw"], byName.values(), ["nmea"]), ["nmea.sog", "log.stw"]);
});
