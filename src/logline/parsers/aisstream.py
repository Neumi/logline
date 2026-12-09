"""Messages in aisstream.io's format (JSON, sources/aisstream.py: Open Waters or
aisstream.io) → AIS targets.

The fields are the ones of the AIS decoder (core/ais.py), so targets from the internet
and from the boat's own receiver are the same on the chart (by MMSI; the newest wins).
"""

from typing import Any

from logline.core.ais import NAV_STATUS
from logline.core.model import FieldValue, RawMessage, Sample
from logline.parsers.base import Parser

CLASS = {
    "PositionReport": "A",
    "ShipStaticData": "A",
    "StandardClassBPositionReport": "B",
    "ExtendedClassBPositionReport": "B",
    "StaticDataReport": "B",
    "AidsToNavigationReport": "AtoN",
}


def _text(v: Any) -> str | None:
    if not isinstance(v, str):
        return None
    s = v.split("@", 1)[0].strip()
    return s or None


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def _position(m: dict[str, Any], f: dict[str, FieldValue]) -> None:
    lat, lon = _num(m.get("Latitude")), _num(m.get("Longitude"))
    if lat is not None and lon is not None and abs(lat) <= 90 and abs(lon) <= 180:
        f["lat"], f["lon"] = lat, lon
    sog, cog, hdg = _num(m.get("Sog")), _num(m.get("Cog")), _num(m.get("TrueHeading"))
    if sog is not None and sog < 102.2:
        f["sog"] = round(sog, 1)
    if cog is not None and 0 <= cog < 360:
        f["cog"] = round(cog, 1)
    if hdg is not None and 0 <= hdg < 360:
        f["heading"] = hdg


def _dimensions(d: Any, f: dict[str, FieldValue]) -> None:
    if not isinstance(d, dict):
        return
    a, b, c, e = (_num(d.get(k)) or 0.0 for k in "ABCD")
    if a + b:  # A, B, C, D: from the GPS antenna to bow, stern, port, starboard
        f["length"], f["to_bow"], f["to_stern"] = a + b, a, b
    if c + e:
        f["beam"], f["to_port"], f["to_starboard"] = c + e, c, e


class AisStreamParser(Parser):
    name = "aisstream"

    def parse(self, msg: RawMessage) -> list[Sample]:
        import json

        doc = json.loads(msg.data)
        kind = doc.get("MessageType")
        body = (doc.get("Message") or {}).get(kind)
        if kind not in CLASS or not isinstance(body, dict):
            return []
        meta = doc.get("MetaData") or {}
        mmsi = body.get("UserID") or meta.get("MMSI")
        if not isinstance(mmsi, int) or mmsi <= 0:
            return []
        f: dict[str, FieldValue] = {"mmsi": mmsi, "class": CLASS[kind]}
        if kind in (
            "PositionReport",
            "StandardClassBPositionReport",
            "ExtendedClassBPositionReport",
        ):
            _position(body, f)
            status = body.get("NavigationalStatus")
            if (
                kind == "PositionReport"
                and isinstance(status, int)
                and 0 <= status < len(NAV_STATUS)
            ):
                f["nav_status"] = NAV_STATUS[status]
        if kind == "AidsToNavigationReport":
            _position(body, f)
        named = ("ShipStaticData", "ExtendedClassBPositionReport", "AidsToNavigationReport")
        if kind in named and (name := _text(body.get("Name"))):
            f["name"] = name
        if kind in ("ShipStaticData", "ExtendedClassBPositionReport"):
            if isinstance(t := body.get("Type"), int) and t:
                f["ship_type"] = t
            _dimensions(body.get("Dimension"), f)
        if kind == "ShipStaticData":
            if call := _text(body.get("CallSign")):
                f["call_sign"] = call
            if dest := _text(body.get("Destination")):
                f["destination"] = dest
            if (d := _num(body.get("MaximumStaticDraught"))) and d > 0:
                f["draught"] = d
        if kind == "StaticDataReport":
            a, b = body.get("ReportA") or {}, body.get("ReportB") or {}
            if a.get("Valid") and (name := _text(a.get("Name"))):
                f["name"] = name
            if b.get("Valid"):
                if isinstance(t := b.get("ShipType"), int) and t:
                    f["ship_type"] = t
                if call := _text(b.get("CallSign")):
                    f["call_sign"] = call
                _dimensions(b.get("Dimension"), f)
        # aisstream adds the name it knows to every message: a name before the static data
        if "name" not in f and (name := _text(meta.get("ShipName"))):
            f["name"] = name
        return [Sample(self.source, "ais", msg.received, f)]
