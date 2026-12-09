"""Signal K delta parser.

Signal K sends SI units (m/s, radians, Kelvin, Pascal). The navigation values of the own
vessel get the same field names and units as from NMEA 0183, so a boat set up for one
works with the other (``signalk.lat``, ``signalk.sog`` [kn], ``signalk.heading`` [°], …):

==================================  =========================  ======
Signal K path                       field                      unit
==================================  =========================  ======
navigation.position                 lat, lon                   °
navigation.courseOverGroundTrue     cog                        °
navigation.speedOverGround          sog                        kn
navigation.headingTrue              heading                    °
navigation.speedThroughWater        stw                        kn
environment.depth.belowTransducer   depth_below_transducer     m
environment.wind.angleApparent      wind_angle (0-360)         °
environment.wind.speedApparent      wind_speed                 kn
environment.water.temperature       water_temp                 °C
==================================  =========================  ======

(the full table is ``SELF_PATHS``). Every other numeric value of the own vessel is kept
under its path (``electrical.batteries.house.voltage``), temperatures in °C, ratios
(state of charge) in % and revolutions per minute; anything else in SI units.

Deltas about other vessels and aids to navigation become AIS targets (core/ais.py).
"""

import json
import math
import re
from collections.abc import Callable
from typing import Any, TypeGuard

from logline.core.clock import parse_iso
from logline.core.model import FieldValue, RawMessage, Sample
from logline.parsers.base import ParseError, Parser, ParserOptions

MS_TO_KN = 3600 / 1852


def _deg(v: float) -> float:
    return math.degrees(v) % 360


def _deg_signed(v: float) -> float:
    return math.degrees(v)


def _kn(v: float) -> float:
    return v * MS_TO_KN


def _celsius(v: float) -> float:
    return v - 273.15


Convert = Callable[[float], float]

# path → (field, conversion, unit)
SELF_PATHS: dict[str, tuple[str, Convert | None, str]] = {
    "navigation.courseOverGroundTrue": ("cog", _deg, "deg"),
    "navigation.courseOverGroundMagnetic": ("cog_magnetic", _deg, "deg"),
    "navigation.speedOverGround": ("sog", _kn, "kn"),
    "navigation.headingTrue": ("heading", _deg, "deg"),
    "navigation.headingMagnetic": ("heading_magnetic", _deg, "deg"),
    "navigation.magneticVariation": ("variation", _deg_signed, "deg"),
    "navigation.rateOfTurn": ("rate_of_turn", lambda v: math.degrees(v) * 60, "deg/min"),
    "navigation.speedThroughWater": ("stw", _kn, "kn"),
    "navigation.log": ("log", lambda v: v / 1852, "nm"),
    "navigation.trip.log": ("trip_log", lambda v: v / 1852, "nm"),
    "navigation.gnss.satellites": ("satellites", None, ""),
    "navigation.gnss.horizontalDilution": ("hdop", None, ""),
    "navigation.gnss.antennaAltitude": ("altitude", None, "m"),
    "environment.depth.belowTransducer": ("depth_below_transducer", None, "m"),
    "environment.depth.belowKeel": ("depth_below_keel", None, "m"),
    "environment.depth.belowSurface": ("water_depth", None, "m"),
    "environment.wind.angleApparent": ("wind_angle", _deg, "deg"),
    "environment.wind.speedApparent": ("wind_speed", _kn, "kn"),
    "environment.wind.angleTrueWater": ("true_wind_angle", _deg_signed, "deg"),
    "environment.wind.speedTrue": ("true_wind_speed", _kn, "kn"),
    "environment.wind.directionTrue": ("true_wind_direction", _deg, "deg"),
    "environment.water.temperature": ("water_temp", _celsius, "°C"),
    "environment.outside.temperature": ("air_temp", _celsius, "°C"),
    "environment.inside.temperature": ("inside_temp", _celsius, "°C"),
    "environment.outside.pressure": ("pressure", lambda v: v / 100, "hPa"),
    "environment.outside.humidity": ("humidity", lambda v: v * 100, "%"),
    "environment.outside.relativeHumidity": ("humidity", lambda v: v * 100, "%"),
    "steering.rudderAngle": ("rudder_angle", _deg_signed, "deg"),
}

_MMSI = re.compile(r"mmsi:(\d{9})")


def _generic(path: str, v: float) -> tuple[float, str]:
    """Other paths: the commonest SI units in what people read on board."""
    last = path.rsplit(".", 1)[-1]
    if last.endswith("emperature"):
        return v - 273.15, "°C"
    if last in ("stateOfCharge", "stateOfHealth") or last.endswith("Level") or last == "ratio":
        return v * 100, "%"
    if last == "revolutions":
        return v * 60, "rpm"
    if last == "voltage":
        return v, "V"
    if last == "current":
        return v, "A"
    if last == "power":
        return v, "W"
    return v, ""


def _number(v: Any) -> TypeGuard[float]:
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)


class SignalKOptions(ParserOptions):
    pass


class SignalKParser(Parser):
    """Signal K deltas (JSON, one per message): the own vessel's values as fields in
    nautical units, other vessels as AIS targets."""

    name = "signalk"
    Options = SignalKOptions

    def __init__(self, source: str, options: ParserOptions) -> None:
        super().__init__(source, options)
        self.self_context: str | None = None

    def parse(self, msg: RawMessage) -> list[Sample]:
        try:
            obj = json.loads(msg.data)
        except ValueError as e:
            raise ParseError(f"invalid JSON: {e}") from None
        if not isinstance(obj, dict):
            raise ParseError("expected a JSON object")
        if "self" in obj and "updates" not in obj:  # the hello
            self_ctx = obj["self"]
            if isinstance(self_ctx, str):
                self.self_context = self_ctx if "." in self_ctx else f"vessels.{self_ctx}"
            return []
        updates = obj.get("updates")
        if not isinstance(updates, list):
            return []
        context = obj.get("context")
        is_self = context in (None, "vessels.self", self.self_context)
        samples = []
        for upd in updates:
            if not isinstance(upd, dict) or not isinstance(upd.get("values"), list):
                continue
            time = None
            if isinstance(upd.get("timestamp"), str):
                try:
                    time = parse_iso(upd["timestamp"].replace("Z", "+00:00"))
                except ValueError:
                    time = None
            if is_self:
                sample = self._own(upd["values"], msg, time)
            else:
                sample = self._other(str(context), upd["values"], msg, time)
            if sample is not None:
                samples.append(sample)
        return samples

    def _own(self, values: list[Any], msg: RawMessage, time: Any) -> Sample | None:
        fields: dict[str, FieldValue] = {}
        units: dict[str, str] = {}
        for item in values:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                continue
            path, v = item["path"], item.get("value")
            if path == "navigation.position" and isinstance(v, dict):
                if _number(v.get("latitude")) and _number(v.get("longitude")):
                    fields["lat"], fields["lon"] = float(v["latitude"]), float(v["longitude"])
                    units["lat"] = units["lon"] = "deg"
            elif path == "navigation.attitude" and isinstance(v, dict):
                for k in ("roll", "pitch", "yaw"):
                    if _number(v.get(k)):
                        fields[k], units[k] = math.degrees(v[k]), "deg"
            elif path in SELF_PATHS and _number(v):
                name, conv, unit = SELF_PATHS[path]
                fields[name] = conv(v) if conv else v
                if unit:
                    units[name] = unit
            elif _number(v):
                fields[path], unit = _generic(path, float(v))
                if unit:
                    units[path] = unit
            elif isinstance(v, str | bool) and path:
                fields[path] = v
            elif isinstance(v, dict) and path:
                for k, x in v.items():
                    if _number(x) or (isinstance(x, str) and k in ("state", "mode", "name")):
                        fields[f"{path}.{k}"] = x
        if not fields:
            return None
        return Sample(self.source, "signalk", msg.received, fields, time=time, units=units)

    def _other(self, context: str, values: list[Any], msg: RawMessage, time: Any) -> Sample | None:
        m = _MMSI.search(context)
        if m is None:
            return None
        fields: dict[str, FieldValue] = {"mmsi": int(m.group(1))}
        if context.startswith("atons."):
            fields["class"] = "AtoN"
        for item in values:
            if not isinstance(item, dict):
                continue
            path, v = item.get("path"), item.get("value")
            if path == "navigation.position" and isinstance(v, dict):
                if _number(v.get("latitude")) and _number(v.get("longitude")):
                    fields["lat"], fields["lon"] = float(v["latitude"]), float(v["longitude"])
            elif path == "navigation.courseOverGroundTrue" and _number(v):
                fields["cog"] = _deg(v)
            elif path == "navigation.speedOverGround" and _number(v):
                fields["sog"] = _kn(v)
            elif path == "navigation.headingTrue" and _number(v):
                fields["heading"] = _deg(v)
            elif path == "navigation.state" and isinstance(v, str):
                fields["nav_status"] = v
            elif path == "navigation.destination.commonName" and isinstance(v, str):
                fields["destination"] = v
            elif path == "communication.callsignVhf" and isinstance(v, str):
                fields["call_sign"] = v
            elif path == "sensors.ais.class" and isinstance(v, str):
                fields["class"] = v
            elif path == "design.aisShipType" and isinstance(v, dict) and _number(v.get("id")):
                fields["ship_type"] = int(v["id"])
            elif path == "design.length" and isinstance(v, dict) and _number(v.get("overall")):
                fields["length"] = float(v["overall"])
            elif path == "design.beam" and _number(v):
                fields["beam"] = float(v)
            elif path == "design.draft" and isinstance(v, dict) and _number(v.get("current")):
                fields["draught"] = float(v["current"])
            elif path == "" and isinstance(v, dict) and isinstance(v.get("name"), str):
                fields["name"] = v["name"]
        if len(fields) <= 1:
            return None
        return Sample(self.source, "ais", msg.received, fields, time=time)
