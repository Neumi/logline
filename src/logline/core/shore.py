"""Shoreline, inland water, harbour structures and fairways from OpenStreetMap, per
downloaded area (with the seamarks, api/seamarks.py), for a sharp shore on the chart
without internet.

The built-in world map (Natural Earth 1:50m) and the depth grids (~100 m cells) blur
the shore by hundreds of metres to kilometres. OSM's coastline is usually good to a few
metres. It comes as many open lines (``natural=coastline``, the land on their left), so
they are joined, cut to the area's box and closed along its edge into land polygons,
here, once, at download time. The chart then only draws them (web/static/shore.js).

Output (GeoJSON geometries, [lon, lat]): ``land``, ``water`` (lakes, rivers, canals,
docks inside the land), ``coast`` (the shoreline as lines), ``structures`` (piers,
breakwaters, groynes: lines and areas), ``fairways`` (fairway and dredged area outlines,
recommended tracks, leading lines; older downloads), ``seamark_lines`` (seamark lines and
area outlines as on paper charts: restricted and cable areas, cables, pipelines, traffic
separation, tracks, leading lines, calling-in lines …: features with ``type``, ``name``,
``channel``, MultiLineString), ``depth_areas`` (dredged areas, harbour and lock
basins, fairways with a charted depth: polygons with ``depth``, the minimum, m; deepest
first). The depth grids are too coarse for most harbours (they take them for land): these
fill in where a grid has no water, on the map and in the depth readout.

Map data © OpenStreetMap contributors, ODbL.
"""

import gzip
import itertools
import json
import math
import re
import time
from collections.abc import Iterable, Sequence
from functools import cache
from pathlib import Path
from typing import Any

Pt = tuple[float, float]  # lon, lat
Line = list[Pt]

WORLD_FILE = (
    Path(__file__).resolve().parent.parent / "web/static/vendor/naturalearth/world-50m.json.gz"
)
FAIRWAY_TYPES = ("fairway", "dredged_area", "recommended_track", "navigation_line")
# areas whose depth tag is the least depth in them (an anchorage's is not)
DEPTH_TYPES = ("dredged_area", "harbour_basin", "lock_basin", "turning_basin", "fairway")
MAX_DEPTH_M = 200.0  # a charted depth beyond: a typo
# seamarks drawn as lines or area outlines (web/static/shore.js styles them); their
# symbols, where they have one, come with the seamarks (a point at their centre)
LINE_TYPES = (
    "fairway", "dredged_area", "recommended_track", "navigation_line", "ferry_route",
    "restricted_area", "military_area", "precautionary_area", "dumping_ground",
    "inshore_traffic_zone", "seaplane_landing_area", "marine_farm", "fishing_facility",
    "production_area", "anchorage", "cable_area", "pipeline_area", "cable_submarine",
    "pipeline_submarine", "cable_overhead", "pipeline_overhead", "separation_line",
    "separation_boundary", "separation_zone", "separation_roundabout", "separation_lane",
    "calling-in_point",
    "shoreline_construction", "dyke", "dam", "gate",
)  # fmt: skip
DIGITS = 6  # ~0.1 m


def overpass_query(south: float, west: float, north: float, east: float) -> str:
    b = f"({south},{west},{north},{east})"
    seamarks = "|".join(dict.fromkeys(FAIRWAY_TYPES + DEPTH_TYPES + LINE_TYPES))
    areas = "|".join(dict.fromkeys(DEPTH_TYPES + LINE_TYPES))
    # no global [bbox]: it would cut the ways' geometry, and the coastline is joined by
    # the ends of its ways, which lie outside the box
    return (
        "[out:json][timeout:180];("
        f'way["natural"="coastline"]{b};'
        f'way["natural"="water"]{b};relation["natural"="water"]{b};'
        f'way["waterway"~"^(riverbank|dock|canal)$"]["area"!="no"]{b};'
        f'way["man_made"~"^(pier|breakwater|groyne)$"]{b};'
        f'way["seamark:type"~"^({seamarks})$"]{b};'
        f'relation["seamark:type"~"^({areas})$"]{b};'
        ");out geom;"
    )


# --- geometry helpers -------------------------------------------------------------------


def _pts(geometry: Iterable[Any]) -> Line:
    return [(g["lon"], g["lat"]) for g in geometry if g]


def signed_area(r: Sequence[Pt]) -> float:
    """> 0: counter-clockwise (x = lon, y = lat)."""
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(r, [*r[1:], r[0]], strict=True)) / 2


def point_in_ring(p: Pt, r: Sequence[Pt]) -> bool:
    x, y = p
    inside = False
    j = len(r) - 1
    for i in range(len(r)):
        xi, yi = r[i]
        xj, yj = r[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def join_lines(lines: list[Line], directed: bool) -> tuple[list[Line], list[Line]]:
    """Lines joined end to start (``directed``: never reversed, as the coastline) →
    (closed rings, open chains)."""
    todo = [ln for ln in lines if len(ln) >= 2]
    starts: dict[Pt, list[int]] = {}
    ends: dict[Pt, list[int]] = {}
    for i, ln in enumerate(todo):
        starts.setdefault(ln[0], []).append(i)
        ends.setdefault(ln[-1], []).append(i)
    used = [False] * len(todo)

    def take(index: dict[Pt, list[int]], p: Pt) -> int | None:
        for i in index.get(p, []):
            if not used[i]:
                used[i] = True
                return i
        return None

    rings: list[Line] = []
    chains: list[Line] = []
    for i in range(len(todo)):
        if used[i]:
            continue
        used[i] = True
        chain = list(todo[i])
        while chain[0] != chain[-1]:  # forwards
            j = take(starts, chain[-1])
            if j is not None:
                chain += todo[j][1:]
                continue
            if not directed and (j := take(ends, chain[-1])) is not None:
                chain += todo[j][::-1][1:]
                continue
            break
        while chain[0] != chain[-1]:  # backwards
            j = take(ends, chain[0])
            if j is not None:
                chain = todo[j][:-1] + chain
                continue
            if not directed and (j := take(starts, chain[0])) is not None:
                chain = todo[j][::-1][:-1] + chain
                continue
            break
        (rings if chain[0] == chain[-1] and len(chain) >= 4 else chains).append(chain)
    return rings, chains


class Box:
    def __init__(self, south: float, west: float, north: float, east: float) -> None:
        self.s, self.w, self.n, self.e = south, west, north, east

    def inside(self, p: Pt) -> bool:
        return self.w <= p[0] <= self.e and self.s <= p[1] <= self.n

    def clip_segment(self, a: Pt, b: Pt) -> tuple[Pt, Pt, float, float] | None:
        """Liang-Barsky: the part of a→b in the box, with its parameters t0 ≤ t1."""
        t0, t1 = 0.0, 1.0
        dx, dy = b[0] - a[0], b[1] - a[1]
        for p, q in (
            (-dx, a[0] - self.w),
            (dx, self.e - a[0]),
            (-dy, a[1] - self.s),
            (dy, self.n - a[1]),
        ):
            if p == 0:
                if q < 0:
                    return None
                continue
            t = q / p
            if p < 0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
            if t0 > t1:
                return None
        return (
            self.snap((a[0] + t0 * dx, a[1] + t0 * dy)) if t0 > 0 else a,
            self.snap((a[0] + t1 * dx, a[1] + t1 * dy)) if t1 < 1 else b,
            t0,
            t1,
        )

    def snap(self, p: Pt) -> Pt:
        """A point found on the edge: exactly on it."""
        x, y = p
        eps = 1e-9
        for edge in (self.w, self.e):
            if abs(x - edge) < eps:
                x = edge
        for edge in (self.s, self.n):
            if abs(y - edge) < eps:
                y = edge
        return (min(max(x, self.w), self.e), min(max(y, self.s), self.n))

    def clip_line(self, line: Line) -> list[Line]:
        """The pieces of a line inside the box."""
        out: list[Line] = []
        cur: Line = []
        for a, b in itertools.pairwise(line):
            c = self.clip_segment(a, b)
            if c is None:
                if cur:
                    out.append(cur)
                    cur = []
                continue
            p, q, _, t1 = c
            if not cur:
                cur = [p]
            elif cur[-1] != p:  # left and came back within one segment: impossible, but safe
                out.append(cur)
                cur = [p]
            cur.append(q)
            if t1 < 1:
                out.append(cur)
                cur = []
        if cur:
            out.append(cur)
        return [ln for ln in out if len(ln) >= 2]

    def clip_ring(self, ring: Line) -> Line:
        """Sutherland-Hodgman: a polygon ring cut to the box (edges along it where cut)."""
        pts = ring[:-1] if ring and ring[0] == ring[-1] else list(ring)
        # each edge: axis (0 lon, 1 lat), its value, keep the side above (True) or below
        for axis, edge, above in (
            (0, self.w, True),
            (0, self.e, False),
            (1, self.s, True),
            (1, self.n, False),
        ):
            if not pts:
                break
            out: Line = []
            for i, p in enumerate(pts):
                prev = pts[i - 1]
                p_in = p[axis] >= edge if above else p[axis] <= edge
                prev_in = prev[axis] >= edge if above else prev[axis] <= edge
                if p_in != prev_in:
                    out.append(self._cross(prev, p, axis, edge))
                if p_in:
                    out.append(p)
            pts = out
        return [*pts, pts[0]] if len(pts) >= 3 else []

    @staticmethod
    def _cross(a: Pt, b: Pt, axis: int, edge: float) -> Pt:
        f = (edge - a[axis]) / (b[axis] - a[axis])
        if axis == 0:
            return (edge, a[1] + (b[1] - a[1]) * f)
        return (a[0] + (b[0] - a[0]) * f, edge)

    def perimeter(self, p: Pt) -> float:
        """Position on the edge, counter-clockwise from the south-west corner: 0 … 4."""
        x, y = p
        if y == self.s and x < self.e:
            return (x - self.w) / (self.e - self.w)
        if x == self.e and y < self.n:
            return 1 + (y - self.s) / (self.n - self.s)
        if y == self.n and x > self.w:
            return 2 + (self.e - x) / (self.e - self.w)
        return 3 + (self.n - y) / (self.n - self.s)

    @property
    def corners(self) -> list[tuple[float, Pt]]:
        return [
            (1.0, (self.e, self.s)),
            (2.0, (self.e, self.n)),
            (3.0, (self.w, self.n)),
            (4.0, (self.w, self.s)),
        ]

    def on_edge(self, p: Pt) -> bool:
        return p[0] in (self.w, self.e) or p[1] in (self.s, self.n)


def land_polygons(coast: list[Line], box: Box, all_land: bool) -> tuple[list[Line], list[Line]]:
    """The coastline (land on its left) → (land rings, counter-clockwise, in the box;
    shoreline pieces in the box). ``all_land``: what the box is with no coastline in it."""
    rings, chains = join_lines(coast, directed=True)
    pieces: list[Line] = []
    land: list[Line] = []
    for r in rings:
        if signed_area(r) < 0:  # mapped the wrong way round (rare): islands are counter-clockwise
            r = r[::-1]
        if all(box.inside(p) for p in r):
            land.append(r)
            continue
        out = next((i for i, p in enumerate(r) if not box.inside(p)), 0)
        chains.append(r[out:-1] + r[: out + 1])  # opened at a point outside the box
    shore = list(land)
    for ch in chains:
        for piece in box.clip_line(ch):
            shore.append(piece)
            if box.on_edge(piece[0]) and box.on_edge(piece[-1]):
                pieces.append(piece)
            # else: the coastline ends in the box (broken OSM data): drawn, not filled
    if not pieces:
        if not land and all_land:
            land.append(
                [(box.w, box.s), (box.e, box.s), (box.e, box.n), (box.w, box.n), (box.w, box.s)]
            )
        return land, shore
    # close the pieces along the box edge, counter-clockwise (the land stays on the left)
    entries = sorted(((box.perimeter(p[0]), i) for i, p in enumerate(pieces)))
    left = set(range(len(pieces)))
    while left:
        first = min(left)
        ring: Line = []
        i = first
        for _ in range(len(pieces) + 1):
            left.discard(i)
            ring += pieces[i]
            t_out = box.perimeter(pieces[i][-1])
            # the next entry counter-clockwise from the exit
            nxt = min(entries, key=lambda e: (e[0] - t_out) % 4)
            t_in, j = nxt
            span = (t_in - t_out) % 4
            for t, corner in box.corners + [(c + 4, p) for c, p in box.corners]:
                if t_out < t < t_out + span:
                    ring.append(corner)
            if j == first:
                break
            i = j
        ring.append(ring[0])
        if len(ring) >= 4:
            land.append(ring)
    return land, shore


@cache
def _world_land() -> list[Line]:
    with gzip.open(WORLD_FILE) as f:
        world = json.load(f)
    out = []
    for feat in world["land"]["features"]:
        g = feat["geometry"]
        polys = [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]
        out += [[(x, y) for x, y in poly[0]] for poly in polys]
    return out


def world_is_land(p: Pt) -> bool:
    """On land by the built-in world map (for an area with no coastline in it)."""
    try:
        return any(point_in_ring(p, r) for r in _world_land())
    except OSError:
        return False


# --- the Overpass answer → the area's shore ----------------------------------------------


def _round(line: Sequence[Pt]) -> list[list[float]]:
    out: list[list[float]] = []
    for x, y in line:
        q = [round(x, DIGITS), round(y, DIGITS)]
        if not out or out[-1] != q:
            out.append(q)
    return out


def _multipolygon(rel: dict[str, Any]) -> list[list[Line]]:
    """A multipolygon relation (``out geom``) → polygons [outer, holes …]."""
    outer = [
        _pts(m.get("geometry") or [])
        for m in rel.get("members", [])
        if m.get("type") == "way" and m.get("role") != "inner"
    ]
    inner = [
        _pts(m.get("geometry") or [])
        for m in rel.get("members", [])
        if m.get("type") == "way" and m.get("role") == "inner"
    ]
    outers, _ = join_lines(outer, directed=False)
    inners, _ = join_lines(inner, directed=False)
    polys = [[o] for o in outers]
    for hole in inners:
        home = next((p for p in polys if point_in_ring(hole[0], p[0])), None)
        if home is not None:
            home.append(hole)
    return polys


_METRES = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(?:m|metres?|meters?)?\s*$", re.IGNORECASE)


def charted_depth(tags: dict[str, Any]) -> float | None:
    """The least depth (m) an OSM area is charted with, or None.

    ``seamark:<type>:minimum_depth`` (OpenSeaMap), else ``seamark:<type>:depth``, else
    plain ``depth``, the latter only on seamark areas and docks/canals (on a lake it is
    often the deepest point, the unsafe side)."""
    kind = tags.get("seamark:type") or ""
    keys = [f"seamark:{kind}:minimum_depth", f"seamark:{kind}:depth"] if kind else []
    if kind in DEPTH_TYPES or tags.get("waterway") in ("dock", "canal"):
        keys.append("depth")
    for key in keys:
        m = _METRES.match(str(tags.get(key) or ""))
        if m and 0 < (v := float(m.group(1).replace(",", "."))) <= MAX_DEPTH_M:
            return v
    return None


def channel(tags: dict[str, Any]) -> str | None:
    """The VHF channel(s) of a seamark (``seamark:<type>:channel``, ``vhf_channel``)."""
    kind = tags.get("seamark:type") or ""
    for key in (f"seamark:{kind}:channel", "seamark:radio_station:channel",
                "communication:vhf_channel", "vhf_channel", "vhf"):  # fmt: skip
        if v := str(tags.get(key) or "").strip():
            return v[:40]
    return None


def _area_name(tags: dict[str, Any]) -> str:
    kind = (tags.get("seamark:type") or tags.get("waterway") or "area").replace("_", " ")
    name = tags.get("seamark:name") or tags.get("name")
    return f"{kind} {name}" if name else kind


def parse_shore(
    data: bytes, south: float, west: float, north: float, east: float
) -> dict[str, Any]:
    doc = json.loads(data)
    if not isinstance(doc, dict) or not isinstance(doc.get("elements"), list):
        remark = doc.get("remark") if isinstance(doc, dict) else None
        raise ValueError(f"unexpected answer from Overpass{f': {remark}' if remark else ''}")
    box = Box(south, west, north, east)
    coast: list[Line] = []
    water: list[list[Line]] = []
    struct_lines: list[Line] = []
    struct_areas: list[Line] = []
    fairways: list[Line] = []
    depth_areas: list[tuple[float, str, list[Line]]] = []  # depth, name, [outer, holes …]
    marks: list[tuple[str, dict[str, Any], list[Line]]] = []  # seamark lines: id, tags, lines
    for el in doc["elements"]:
        tags = el.get("tags") or {}
        depth = charted_depth(tags)
        kind = tags.get("seamark:type")
        if kind in LINE_TYPES and kind not in FAIRWAY_TYPES:
            if el.get("type") == "relation":
                marks.append((_osm_id(el), tags, [r for p in _multipolygon(el) for r in p]))
            elif len(pts := _pts(el.get("geometry") or [])) >= 2:
                marks.append((_osm_id(el), tags, [pts]))
            continue
        if el.get("type") == "relation":
            if kind in DEPTH_TYPES:
                if depth is not None:
                    depth_areas += [(depth, _area_name(tags), p) for p in _multipolygon(el)]
            elif tags.get("natural") == "water" or tags.get("type") == "multipolygon":
                water += _multipolygon(el)
                if depth is not None:
                    depth_areas += [(depth, _area_name(tags), p) for p in _multipolygon(el)]
            continue
        if el.get("type") != "way":
            continue
        line = _pts(el.get("geometry") or [])
        if len(line) < 2:
            continue
        closed = line[0] == line[-1] and len(line) >= 4
        if closed and depth is not None:
            depth_areas.append((depth, _area_name(tags), [line]))
        if tags.get("natural") == "coastline":
            coast.append(line)
        elif kind in FAIRWAY_TYPES:
            fairways.append(line)
            marks.append((_osm_id(el), tags, [line]))
        elif tags.get("man_made") in ("pier", "breakwater", "groyne"):
            (struct_areas if closed and tags.get("area") != "no" else struct_lines).append(line)
        elif closed:  # natural=water, waterway=riverbank|dock|canal as areas
            water.append([line])
    centre = ((west + east) / 2, (south + north) / 2)
    all_land = not coast and world_is_land(centre)
    land, shore = land_polygons(coast, box, all_land)

    # inland water only: a basin at sea (inside the shoreline's water side) needs no
    # painting, and painting it would hide the depths there
    def inland(poly: list[Line]) -> bool:
        ring = poly[0]
        step = max(1, len(ring) // 7)
        sample = ring[::step][:7]
        hits = sum(1 for p in sample if any(point_in_ring(p, r) for r in land))
        return hits * 2 >= len(sample)

    water_out = []
    for poly in water:
        clipped = [box.clip_ring(r) for r in poly]
        if not clipped[0]:
            continue
        rings = [clipped[0]] + [r for r in clipped[1:] if r]
        if land and inland(rings):
            water_out.append([_round(r) for r in rings])

    def lines(ls: list[Line]) -> list[list[list[float]]]:
        return [_round(p) for ln in ls for p in box.clip_line(ln)]

    return {
        "bounds": [[south, west], [north, east]],
        "land": {"type": "MultiPolygon", "coordinates": [[_round(r)] for r in land]},
        "water": {"type": "MultiPolygon", "coordinates": water_out},
        "coast": {"type": "MultiLineString", "coordinates": [_round(p) for p in shore]},
        "structures": {"type": "MultiLineString", "coordinates": lines(struct_lines)},
        "structure_areas": {
            "type": "MultiPolygon",
            "coordinates": [[_round(c)] for r in struct_areas if (c := box.clip_ring(r))],
        },
        "fairways": {"type": "MultiLineString", "coordinates": lines(fairways)},
        "seamark_lines": {"type": "FeatureCollection", "features": _line_features(marks, box)},
        "depth_areas": {"type": "FeatureCollection", "features": _depth_features(depth_areas, box)},
    }


def _osm_id(el: dict[str, Any]) -> str:
    """As the seamarks' ids (core/seamarks.py): "w123", "r45"."""
    return f"{str(el.get('type', 'way'))[0]}{el.get('id')}"


ARROW_EVERY_M = 2_000.0  # lane arrows along a lane drawn as a line


def _metres_between(a: Pt, b: Pt) -> float:
    k = math.cos(math.radians((a[1] + b[1]) / 2))
    return math.hypot((b[0] - a[0]) * k, b[1] - a[1]) * 111_320


def _bearing(a: Pt, b: Pt) -> float:
    k = math.cos(math.radians((a[1] + b[1]) / 2))
    return math.degrees(math.atan2((b[0] - a[0]) * k, b[1] - a[1])) % 360


def lane_arrows(tags: dict[str, Any], lines: list[Line]) -> list[list[float]]:
    """Arrows [lon, lat, bearing] showing a traffic lane's direction: from its
    ``orientation`` tag (an area) at its centre, else along the way's direction (a line)
    every ARROW_EVERY_M, at least one in the middle."""
    orientation = _METRES.match(str(tags.get("seamark:separation_lane:orientation") or ""))
    out: list[list[float]] = []
    for line in lines:
        closed = len(line) >= 4 and line[0] == line[-1]
        if closed:
            if orientation:
                ring = line[:-1]
                c = (sum(x for x, _ in ring) / len(ring), sum(y for _, y in ring) / len(ring))
                if point_in_ring(c, line):
                    out.append([*_round([c])[0], float(orientation.group(1).replace(",", "."))])
            continue
        lengths = [_metres_between(a, b) for a, b in itertools.pairwise(line)]
        total = sum(lengths)
        if total <= 0:
            continue
        n = max(1, int(total // ARROW_EVERY_M))
        targets = [total * (i + 0.5) / n for i in range(n)]
        run, k = 0.0, 0
        for (a, b), seg in zip(itertools.pairwise(line), lengths, strict=True):
            while k < len(targets) and run + seg >= targets[k] and seg > 0:
                f = (targets[k] - run) / seg
                p = (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
                out.append([*_round([p])[0], round(_bearing(a, b), 1)])
                k += 1
            run += seg
    return out


def clearance(tags: dict[str, Any]) -> float | None:
    """Vertical clearance (m) under an overhead cable or pipeline (the safe one first)."""
    kind = tags.get("seamark:type") or ""
    for key in ("vertical_clearance_safe", "vertical_clearance", "clearance_height"):
        m = _METRES.match(str(tags.get(f"seamark:{kind}:{key}") or ""))
        if m:
            return float(m.group(1).replace(",", "."))
    return None


def _line_features(
    marks: list[tuple[str, dict[str, Any], list[Line]]], box: "Box"
) -> list[dict[str, Any]]:
    out = []
    for osm_id, tags, lines in marks:
        parts = [_round(p) for ln in lines for p in box.clip_line(ln) if len(p) >= 2]
        if not parts:
            continue
        kind = tags["seamark:type"]
        props: dict[str, Any] = {
            "id": osm_id,
            "type": kind,
            "name": tags.get("seamark:name") or tags.get("name"),
            "channel": channel(tags),
        }
        if (h := clearance(tags)) is not None:
            props["clearance"] = h
        if kind == "separation_lane":
            props["arrows"] = [
                a
                for a in lane_arrows(tags, lines)
                if box.s <= a[1] <= box.n and box.w <= a[0] <= box.e
            ]
        out.append({
            "type": "Feature",
            "geometry": {"type": "MultiLineString", "coordinates": parts},
            "properties": props,
        })  # fmt: skip
    return out


def _depth_features(areas: list[tuple[float, str, list[Line]]], box: "Box") -> list[dict[str, Any]]:
    """Deepest first: drawn in that order, where areas overlap the shallower one shows."""
    out = []
    for depth, name, rings in sorted(areas, key=lambda a: -a[0]):
        clipped = [box.clip_ring(r) for r in rings]
        if not clipped[0]:
            continue
        out.append({
            "type": "Feature",
            "geometry": {"type": "Polygon",
                         "coordinates": [_round(r) for r in clipped if r]},
            "properties": {"depth": depth, "name": name},
        })  # fmt: skip
    return out


class DepthAreas:
    """The charted depth areas of all downloaded areas (``*.shore.json``): ``at(lat, lon)``
    → (least depth, name) for the depth readout where the grids have no water."""

    CHECK_EVERY_S = 5.0

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._stamp: tuple[tuple[str, int], ...] | None = None
        self._checked = -math.inf
        # bbox (w, s, e, n), rings, depth, name
        self._areas: list[tuple[tuple[float, float, float, float], list[Line], float, str]] = []

    def at(self, lat: float, lon: float) -> tuple[float, str] | None:
        self._maybe_load()
        best: tuple[float, str] | None = None
        p = (lon, lat)
        for (w, s, e, n), rings, depth, name in self._areas:
            if not (w <= lon <= e and s <= lat <= n) or (best and best[0] <= depth):
                continue
            if point_in_ring(p, rings[0]) and not any(point_in_ring(p, h) for h in rings[1:]):
                best = (depth, name)
        return best

    def __len__(self) -> int:
        self._maybe_load()
        return len(self._areas)

    def _maybe_load(self) -> None:
        now = time.monotonic()
        if now - self._checked < self.CHECK_EVERY_S:
            return
        self._checked = now
        try:
            files = sorted(self.folder.glob("*.shore.json"))
            stamp = tuple((f.name, f.stat().st_mtime_ns) for f in files)
        except OSError:
            files, stamp = [], ()
        if stamp == self._stamp:
            return
        areas = []
        for f in files:
            try:
                features = json.loads(f.read_bytes()).get("depth_areas", {}).get("features", [])
            except (OSError, ValueError, AttributeError):
                continue
            for ft in features:
                rings = [[(x, y) for x, y in r] for r in ft["geometry"]["coordinates"]]
                xs, ys = [x for x, _ in rings[0]], [y for _, y in rings[0]]
                bbox = (min(xs), min(ys), max(xs), max(ys))
                areas.append(
                    (bbox, rings, float(ft["properties"]["depth"]), ft["properties"]["name"])
                )
        self._areas, self._stamp = areas, stamp


def shore_km(shore: dict[str, Any]) -> float:
    """The length of the shoreline in an area (for the list of areas)."""
    total = 0.0
    for line in shore["coast"]["coordinates"]:
        for (x1, y1), (x2, y2) in itertools.pairwise(line):
            k = math.cos(math.radians((y1 + y2) / 2))
            total += math.hypot((x2 - x1) * k, y2 - y1) * 111.32
    return round(total, 1)
