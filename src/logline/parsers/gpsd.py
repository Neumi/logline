"""gpsd JSON reports: ``TPV`` (position, course, speed), ``SKY`` (satellites, dilution)
and ``AIS`` (other vessels, as AIS targets: core/ais.py). Field names and units as from
NMEA 0183 (``lat``, ``lon``, ``sog`` [kn], ``cog`` [°]), so ``gpsd.lat`` & co. can feed
the boat directly."""

import json
import math
from typing import Any

from logline.core.clock import parse_iso
from logline.core.model import FieldValue, RawMessage, Sample
from logline.parsers.base import ParseError, Parser, ParserOptions
from logline.parsers.signalk import MS_TO_KN

FIX_MODE = {0: "unknown", 1: "no fix", 2: "2D", 3: "3D"}


def _num(v: Any) -> float | None:
    if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v):
        return float(v)
    return None


class GpsdParser(Parser):
    """gpsd JSON (one report per line)."""

    name = "gpsd"
    Options = ParserOptions

    def parse(self, msg: RawMessage) -> list[Sample]:
        try:
            obj = json.loads(msg.data)
        except ValueError as e:
            raise ParseError(f"invalid JSON: {e}") from None
        if not isinstance(obj, dict):
            raise ParseError("expected a JSON object")
        cls = obj.get("class")
        if cls == "TPV":
            return self._tpv(obj, msg)
        if cls == "SKY":
            return self._sky(obj, msg)
        if cls == "AIS":
            return self._ais(obj, msg)
        return []  # VERSION, DEVICES, WATCH, …

    def _tpv(self, o: dict[str, Any], msg: RawMessage) -> list[Sample]:
        mode = o.get("mode", 0)
        fields: dict[str, FieldValue] = {"fix_mode": FIX_MODE.get(mode, str(mode))}
        units: dict[str, str] = {}
        if mode >= 2 and _num(o.get("lat")) is not None and _num(o.get("lon")) is not None:
            fields["lat"], fields["lon"] = float(o["lat"]), float(o["lon"])
            units["lat"] = units["lon"] = "deg"
            if (speed := _num(o.get("speed"))) is not None:
                fields["sog"], units["sog"] = speed * MS_TO_KN, "kn"
            if (track := _num(o.get("track"))) is not None:
                fields["cog"], units["cog"] = track % 360, "deg"
            alt = _num(o.get("altMSL", o.get("alt")))
            if alt is not None:
                fields["altitude"], units["altitude"] = alt, "m"
            if (magvar := _num(o.get("magvar"))) is not None:
                fields["variation"], units["variation"] = magvar, "deg"
            if (eph := _num(o.get("eph"))) is not None:
                fields["position_error"], units["position_error"] = eph, "m"
        time = None
        if isinstance(o.get("time"), str):
            try:
                time = parse_iso(o["time"])
            except ValueError:
                time = None
        return [Sample(self.source, "tpv", msg.received, fields, time=time, units=units)]

    def _sky(self, o: dict[str, Any], msg: RawMessage) -> list[Sample]:
        fields: dict[str, FieldValue] = {}
        sats = o.get("satellites")
        used = o.get("uSat")
        if used is None and isinstance(sats, list):
            used = sum(1 for s in sats if isinstance(s, dict) and s.get("used"))
        if isinstance(used, int):
            fields["satellites"] = used
        for k in ("hdop", "vdop", "pdop"):
            if (v := _num(o.get(k))) is not None:
                fields[k] = v
        return [Sample(self.source, "sky", msg.received, fields)] if fields else []

    def _ais(self, o: dict[str, Any], msg: RawMessage) -> list[Sample]:
        mmsi = o.get("mmsi")
        if not isinstance(mmsi, int):
            return []
        t = o.get("type")
        fields: dict[str, FieldValue] = {"mmsi": mmsi, "msg_type": t if isinstance(t, int) else 0}
        lat, lon = _num(o.get("lat")), _num(o.get("lon"))
        if lat is not None and lon is not None and abs(lat) <= 90 and abs(lon) <= 180:
            fields["lat"], fields["lon"] = lat, lon
        if (sog := _num(o.get("speed"))) is not None and sog < 102.3:
            fields["sog"] = sog
        if (cog := _num(o.get("course"))) is not None and cog < 360:
            fields["cog"] = cog
        if (hdg := _num(o.get("heading"))) is not None and hdg < 360:
            fields["heading"] = hdg
        for src, dst in (
            ("shipname", "name"),
            ("callsign", "call_sign"),
            ("destination", "destination"),
            ("status_text", "nav_status"),
        ):
            if isinstance(o.get(src), str) and o[src].strip():
                fields[dst] = o[src].strip()
        if isinstance(o.get("shiptype"), int) and o["shiptype"]:
            fields["ship_type"] = o["shiptype"]
        bow, stern = _num(o.get("to_bow")), _num(o.get("to_stern"))
        if bow is not None and stern is not None and bow + stern:
            fields["length"], fields["to_bow"], fields["to_stern"] = bow + stern, bow, stern
        port, stbd = _num(o.get("to_port")), _num(o.get("to_starboard"))
        if port is not None and stbd is not None and port + stbd:
            fields["beam"], fields["to_port"], fields["to_starboard"] = port + stbd, port, stbd
        if t in (1, 2, 3, 5):
            fields["class"] = "A"
        elif t in (18, 19, 24):
            fields["class"] = "B"
        elif t == 21:
            fields["class"] = "AtoN"
        return [Sample(self.source, "ais", msg.received, fields)]
