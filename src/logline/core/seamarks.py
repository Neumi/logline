"""Seamarks for offline use: buoys, beacons, lights, dangers, harbours … from OpenStreetMap
(the data behind the OpenSeaMap layer), downloaded per area while there is internet.

The skipper picks an area (Settings → Map & charts, the same box as the depth downloads);
the server asks the Overpass API once for every object tagged ``seamark:type`` in it and
keeps the result in ``<data_dir>/seamarks/<area id>.json``. The chart then shows the
marks as objects (symbol, name, light, sectors; go to, add to a route) from those files,
without internet. Areas may overlap: a mark is shown once (by its OSM id).

Map data © OpenStreetMap contributors, ODbL. Not for navigation on its own: crowd-sourced
and possibly out of date; official charts and notices to mariners come first.
"""

import json
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
# lines and areas (and the points along them) that mean nothing as a single mark: left out
LINE_AREA_TYPES = {
    "ferry_route",
    "shoreline_construction",
    "fairway",
    "recommended_track",
    "navigation_line",
    "separation_line",
    "separation_boundary",
    "separation_lane",
    "separation_roundabout",
    "separation_zone",
    "inshore_traffic_zone",
    "cable_submarine",
    "cable_overhead",
    "pipeline_submarine",
    "pipeline_overhead",
    "dredged_area",
    "production_area",
    "sea_area",
    "land_area",
    "dumping_ground",
    "precautionary_area",
    "military_area",
    "cable_area",
    "pipeline_area",
    "turning_basin",
    "dyke",
    "gate",
    "dam",
    "fishing_facility",
    "marine_farm",
}
MAX_AREA_DEG2 = 16.0  # a larger area: several downloads (Overpass would time out)
MAX_RESPONSE_BYTES = 200 * 1024 * 1024

LIGHT_COLOURS = {
    "white": "W",
    "red": "R",
    "green": "G",
    "yellow": "Y",
    "blue": "Bu",
    "orange": "Or",
    "violet": "Vi",
    "amber": "Am",
}
TYPE_NAMES = {
    "buoy_lateral": "lateral buoy",
    "beacon_lateral": "lateral beacon",
    "buoy_cardinal": "cardinal buoy",
    "beacon_cardinal": "cardinal beacon",
    "buoy_isolated_danger": "isolated danger buoy",
    "beacon_isolated_danger": "isolated danger beacon",
    "buoy_safe_water": "safe water buoy",
    "beacon_safe_water": "safe water beacon",
    "buoy_special_purpose": "special purpose buoy",
    "beacon_special_purpose": "special purpose beacon",
    "light_major": "major light",
    "light_minor": "minor light",
    "light_vessel": "light vessel",
    "light_float": "light float",
    "landmark": "landmark",
    "harbour": "harbour",
    "small_craft_facility": "small craft facility",
    "anchorage": "anchorage",
    "anchor_berth": "anchor berth",
    "mooring": "mooring",
    "wreck": "wreck",
    "rock": "rock",
    "obstruction": "obstruction",
    "restricted_area": "restricted area",
    "fairway": "fairway",
    "recommended_track": "recommended track",
    "separation_zone": "traffic separation",
    "bridge": "bridge",
    "cable_submarine": "submarine cable",
    "pipeline_submarine": "pipeline",
    "platform": "platform",
    "pile": "pile",
    "signal_station_traffic": "traffic signal station",
    "signal_station_warning": "warning signal station",
    "rescue_station": "rescue station",
    "radar_transponder": "radar transponder",
    "fog_signal": "fog signal",
}


class SeamarkArea(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    name: str = Field(min_length=1, max_length=100)
    bounds: list[list[float]]  # [[south, west], [north, east]]
    count: int = 0
    downloaded: str = ""  # ISO time
    source: str = "OpenStreetMap (Overpass API)"
    shore: bool = False  # shoreline, inland water, piers, fairways (core/shore.py)
    shore_km: float = 0.0


def overpass_query(south: float, west: float, north: float, east: float) -> str:
    return (
        f"[out:json][timeout:180][bbox:{south},{west},{north},{east}];"
        '(node["seamark:type"];way["seamark:type"];);out center tags;'
    )


def check_area(south: float, west: float, north: float, east: float) -> None:
    if not (-90 <= south < north <= 90 and -180 <= west < east <= 180):
        raise ValueError("the area must have south < north and west < east (across 180°: two)")
    size = (north - south) * (east - west)
    if size > MAX_AREA_DEG2:
        raise ValueError(
            f"area too large ({size:.1f} square degrees, max {MAX_AREA_DEG2:.0f}): "
            "download it in several parts"
        )


# --- reading the Overpass answer ----------------------------------------------------------


def _num(v: str | None) -> float | None:
    if v is None:
        return None
    m = re.match(r"\s*(-?\d+(?:\.\d+)?)", v)
    return float(m.group(1)) if m else None


def _colours(v: str | None) -> list[str]:
    return [c.strip() for c in v.split(";") if c.strip()] if v else []


def light_text(
    character: str | None,
    group: str | None,
    colours: list[str],
    period: float | None,
    height: float | None = None,
    rng: float | None = None,
) -> str:
    """As on a chart: ``Fl(2) G 5s 12m 6M``."""
    if not character:
        return ""
    parts = [character + (f"({group})" if group else "")]
    letters = "".join(LIGHT_COLOURS.get(c, c[:1].upper()) for c in colours)
    if letters:
        parts.append(letters)
    if period:
        parts.append(f"{period:g}s")
    if height:
        parts.append(f"{height:g}m")
    if rng:
        parts.append(f"{rng:g}M")
    return " ".join(parts)


def _light(tags: dict[str, str]) -> dict[str, Any] | None:
    """The light of a mark: its own (``seamark:light:*``) and its sectors
    (``seamark:light:<n>:*``, bearings from seaward, degrees true)."""
    p = "seamark:light:"
    own = {k[len(p) :]: v for k, v in tags.items() if k.startswith(p) and ":" not in k[len(p) :]}
    sectors: list[dict[str, Any]] = []
    numbered: dict[int, dict[str, str]] = {}
    for k, v in tags.items():
        m = re.match(r"seamark:light:(\d+):(.+)$", k)
        if m:
            numbered.setdefault(int(m.group(1)), {})[m.group(2)] = v
    for _, s in sorted(numbered.items()):
        start, end = _num(s.get("sector_start")), _num(s.get("sector_end"))
        colours = _colours(s.get("colour"))
        sectors.append(
            {
                "start": start,
                "end": end,
                "colour": colours[0] if colours else "white",
                "range": _num(s.get("range")),
                "text": light_text(
                    s.get("character") or own.get("character"),
                    s.get("group") or own.get("group"),
                    colours,
                    _num(s.get("period")) or _num(own.get("period")),
                ),
                "orientation": _num(s.get("orientation")),
            }
        )
    if not own and not sectors:
        return None
    colours = _colours(own.get("colour"))
    if not colours and sectors:
        colours = list(dict.fromkeys(s["colour"] for s in sectors))
    character = own.get("character") or next(
        (s.get("character") for s in numbered.values() if s.get("character")), None
    )
    period = _num(own.get("period")) or next(
        (_num(s.get("period")) for s in numbered.values() if s.get("period")), None
    )
    height, rng = _num(own.get("height")), _num(own.get("range"))
    if rng is None and sectors:
        rng = max((s["range"] for s in sectors if s["range"]), default=None)
    return {
        "character": character,
        "colours": colours,
        "period": period,
        "height": height,
        "range": rng,
        "text": light_text(character, own.get("group"), colours, period, height, rng),
        "sectors": [s for s in sectors if s["start"] is not None and s["end"] is not None],
    }


def parse_overpass(data: bytes) -> list[dict[str, Any]]:
    """Marks from an Overpass JSON answer: ``id``, ``type``, ``name``, ``lat``, ``lon``,
    ``category``, ``colours``, ``shape``, ``light``, ``tags`` (the seamark tags)."""
    doc = json.loads(data)
    if not isinstance(doc, dict) or not isinstance(doc.get("elements"), list):
        remark = doc.get("remark") if isinstance(doc, dict) else None
        raise ValueError(f"unexpected answer from Overpass{f': {remark}' if remark else ''}")
    out = []
    for el in doc["elements"]:
        tags = el.get("tags") or {}
        kind = tags.get("seamark:type")
        if not kind or kind in LINE_AREA_TYPES:
            continue
        if el.get("type") == "node":
            lat, lon = el.get("lat"), el.get("lon")
        else:
            c = el.get("center") or {}
            lat, lon = c.get("lat"), c.get("lon")
        if not isinstance(lat, int | float) or not isinstance(lon, int | float):
            continue
        sub = {
            k[len(f"seamark:{kind}:") :]: v
            for k, v in tags.items()
            if k.startswith(f"seamark:{kind}:")
        }
        mark = {
            "id": f"{el.get('type', 'node')[0]}{el.get('id')}",
            "type": kind,
            "type_name": TYPE_NAMES.get(kind, kind.replace("_", " ")),
            "name": tags.get("seamark:name") or tags.get("name") or tags.get("ref") or "",
            "lat": round(float(lat), 7),
            "lon": round(float(lon), 7),
            "category": sub.get("category", ""),
            "colours": _colours(sub.get("colour")),
            "pattern": sub.get("colour_pattern", ""),
            "shape": sub.get("shape", ""),
            "topmark": tags.get("seamark:topmark:shape", ""),
            "light": _light(tags),
            "area": el.get("type") != "node",
            "tags": {
                k: v
                for k, v in tags.items()
                if k.startswith("seamark:") or k in ("name", "ref", "description", "website")
            },
        }
        out.append(mark)
    return out


# --- the store ------------------------------------------------------------------------


@dataclass
class SeamarkStore:
    """The downloaded areas and their marks, kept in memory for the chart."""

    dir: Path
    areas: list[SeamarkArea] = field(default_factory=list)
    marks: dict[str, dict[str, Any]] = field(default_factory=dict)  # by OSM id
    _by_area: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    @property
    def index_path(self) -> Path:
        return self.dir / "areas.json"

    def load(self) -> None:
        self.areas, self._by_area = [], {}
        if self.index_path.exists():
            raw = json.loads(self.index_path.read_text())
            self.areas = [SeamarkArea.model_validate(a) for a in raw]
        for a in self.areas:
            f = self.dir / f"{a.id}.json"
            self._by_area[a.id] = json.loads(f.read_text()) if f.exists() else []
        self._rebuild()

    def _rebuild(self) -> None:
        self.marks = {m["id"]: m for marks in self._by_area.values() for m in marks}

    def _save_index(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps([a.model_dump() for a in self.areas], indent=1))
        tmp.replace(self.index_path)

    def shore_path(self, area_id: str) -> Path:
        return self.dir / f"{area_id}.shore.json"

    def save_area(
        self, area: SeamarkArea, marks: list[dict[str, Any]], shore: dict[str, Any] | None = None
    ) -> SeamarkArea:
        """Add an area, or replace it (same id: refreshed)."""
        self.dir.mkdir(parents=True, exist_ok=True)
        area = area.model_copy(
            update={
                "count": len(marks),
                "downloaded": datetime.now(UTC).isoformat(timespec="seconds"),
            }
        )
        tmp = self.dir / f"{area.id}.tmp"
        tmp.write_text(json.dumps(marks, separators=(",", ":")))
        tmp.replace(self.dir / f"{area.id}.json")
        if shore is not None:
            tmp = self.dir / f"{area.id}.shore.tmp"
            tmp.write_text(json.dumps(shore, separators=(",", ":")))
            tmp.replace(self.shore_path(area.id))
        self.areas = [a for a in self.areas if a.id != area.id] + [area]
        self._by_area[area.id] = marks
        self._save_index()
        self._rebuild()
        return area

    def delete_area(self, area_id: str) -> None:
        if not any(a.id == area_id for a in self.areas):
            raise KeyError(area_id)
        self.areas = [a for a in self.areas if a.id != area_id]
        self._by_area.pop(area_id, None)
        (self.dir / f"{area_id}.json").unlink(missing_ok=True)
        self.shore_path(area_id).unlink(missing_ok=True)
        self._save_index()
        self._rebuild()

    def area(self, area_id: str) -> SeamarkArea:
        found = next((a for a in self.areas if a.id == area_id), None)
        if found is None:
            raise KeyError(area_id)
        return found

    def new_id(self, name: str) -> str:
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "area"
        used = {a.id for a in self.areas}
        i, candidate = 1, base
        while candidate in used:
            i += 1
            candidate = f"{base}-{i}"
        return candidate

    def query(
        self,
        south: float,
        west: float,
        north: float,
        east: float,
        limit: int = 5000,
        major_only: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Marks in a box (``west`` > ``east``: across 180°), and whether there were more
        than ``limit``."""
        out = []
        across = west > east
        for m in self.marks.values():
            if not south <= m["lat"] <= north:
                continue
            lon = m["lon"]
            if (across and not (lon >= west or lon <= east)) or (
                not across and not west <= lon <= east
            ):
                continue
            if m["type"] in LINE_AREA_TYPES:  # downloaded before they were left out
                continue
            if major_only and not _major(m):
                continue
            out.append(m)
            if len(out) > limit:
                return out[:limit], True
        return out, False

    def search(
        self, q: str, near: tuple[float, float] | None = None, limit: int = 30
    ) -> list[dict[str, Any]]:
        q = q.strip().lower()
        if not q:
            return []
        found = [
            m
            for m in self.marks.values()
            if q in m["name"].lower() and m["type"] not in LINE_AREA_TYPES
        ]
        if near:
            lat0, lon0 = near
            k = math.cos(math.radians(lat0))
            found.sort(key=lambda m: (m["lat"] - lat0) ** 2 + ((m["lon"] - lon0) * k) ** 2)
        else:
            found.sort(key=lambda m: m["name"])
        return found[:limit]


def _major(m: dict[str, Any]) -> bool:
    """Shown when zoomed out: lights with a long range, harbours, light vessels."""
    if m["type"] in ("light_major", "light_vessel", "harbour"):
        return True
    light = m.get("light")
    return bool(light and (light.get("range") or 0) >= 8)
