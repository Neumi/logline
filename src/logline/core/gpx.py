"""GPX import: waypoints, routes and tracks from OpenCPN, Navionics, Garmin & co.

Only what Logline keeps is read (names, positions, symbols, descriptions, track times);
everything else in the file is ignored. Namespaces (GPX 1.0 or 1.1) don't matter.
"""

import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Any

from logline.core.mapdata import MAX_TRACK_POINTS
from logline.core.route import MAX_ROUTE_POINTS

MAX_GPX_BYTES = 20 * 1024 * 1024

SYMBOLS = {
    "anchor": "anchor",
    "anchorage": "anchor",
    "marina": "harbour",
    "harbor": "harbour",
    "harbour": "harbour",
    "port": "harbour",
    "danger": "danger",
    "hazard": "danger",
    "wreck": "danger",
    "rock": "danger",
    "obstruction": "danger",
    "fuel": "fuel",
    "gas station": "fuel",
    "diamond": "diamond",
    "mark": "mark",
}


class GpxError(ValueError):
    pass


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(el: ET.Element, name: str) -> ET.Element | None:
    return next((c for c in el if _local(c.tag) == name), None)


def _text(el: ET.Element, name: str) -> str:
    c = _child(el, name)
    return (c.text or "").strip() if c is not None else ""


def _pos(el: ET.Element) -> tuple[float, float]:
    try:
        lat, lon = float(el.attrib["lat"]), float(el.attrib["lon"])
    except (KeyError, ValueError):
        raise GpxError(f"<{_local(el.tag)}> without a valid lat/lon") from None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise GpxError(f"position out of range: {lat}, {lon}")
    return lat, lon


def _symbol(sym: str) -> str:
    s = sym.lower()
    return next((v for k, v in SYMBOLS.items() if k in s), "mark")


def parse_gpx(data: bytes) -> dict[str, list[Any]]:
    """``{"waypoints": [...], "routes": [...], "tracks": [...], "skipped": [...]}`` as
    record data for ``Waypoint``, ``Route`` and ``Track``."""
    if len(data) > MAX_GPX_BYTES:
        raise GpxError(f"file too large (max {MAX_GPX_BYTES // 1024 // 1024} MB)")
    if b"<!ENTITY" in data[:4096].upper():
        raise GpxError("GPX files with entity declarations are not accepted")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise GpxError(f"not a GPX file: {e}") from None
    if _local(root.tag) != "gpx":
        raise GpxError("not a GPX file: the root element is not <gpx>")
    out: dict[str, list[Any]] = {"waypoints": [], "routes": [], "tracks": [], "skipped": []}
    n = 0
    for el in root:
        tag = _local(el.tag)
        if tag == "wpt":
            n += 1
            lat, lon = _pos(el)
            out["waypoints"].append(
                {
                    "name": (_text(el, "name") or f"WP {n}")[:100],
                    "lat": lat,
                    "lon": lon,
                    "symbol": _symbol(_text(el, "sym")),
                    "notes": (_text(el, "desc") or _text(el, "cmt"))[:2000],
                }
            )
        elif tag == "rte":
            name = (_text(el, "name") or f"Route {len(out['routes']) + 1}")[:100]
            rpts = [
                {"name": _text(p, "name")[:100], "lat": _pos(p)[0], "lon": _pos(p)[1]}
                for p in el
                if _local(p.tag) == "rtept"
            ]
            if len(rpts) < 2 or len(rpts) > MAX_ROUTE_POINTS:
                out["skipped"].append(f"route {name}: {len(rpts)} points (2…{MAX_ROUTE_POINTS})")
                continue
            out["routes"].append({"name": name, "points": rpts, "notes": _text(el, "desc")[:2000]})
        elif tag == "trk":
            name = (_text(el, "name") or f"Track {len(out['tracks']) + 1}")[:100]
            pts: list[list[float | None]] = []
            for seg in el:
                if _local(seg.tag) != "trkseg":
                    continue
                for p in seg:
                    if _local(p.tag) != "trkpt":
                        continue
                    lat, lon = _pos(p)
                    when = _text(p, "time")
                    t = None
                    if when:
                        try:
                            t = datetime.fromisoformat(when.replace("Z", "+00:00")).timestamp()
                        except ValueError:
                            t = None
                    pts.append([t, lat, lon, None])
            if len(pts) < 2:
                out["skipped"].append(f"track {name}: fewer than 2 points")
                continue
            if len(pts) > MAX_TRACK_POINTS:
                step = len(pts) // MAX_TRACK_POINTS + 1
                pts = pts[::step]
            out["tracks"].append(
                {"name": name, "origin": "imported", "points": pts, "edits": ["imported from GPX"]}
            )
    return out
