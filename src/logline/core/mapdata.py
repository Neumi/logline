"""Map drawings and saved tracks (records of kind ``feature`` and ``track``).

Drawings are what the skipper puts on the chart: markers, lines, arrows, bearing lines,
areas (danger, no-go, anchorage, ...), circles (e.g. an anchor alarm radius) and text.
Geometry is GeoJSON in WGS 84 (lon, lat); a circle is a Point with ``radius_m``.
Waypoints and routes have models of their own (core/route.py).

Tracks are kept copies of the boat's track (``[t, lat, lon, sog]``, t in unix seconds),
saved from the live track or the channel history so they outlive its retention, and
editable: drop outliers, smooth, simplify. Every edit is a revision, so it can be undone.
"""

import itertools
import math
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

FeatureKind = Literal["marker", "line", "arrow", "bearing", "polygon", "circle", "text"]
StylePreset = Literal["info", "danger", "nogo", "anchorage", "caution", "custom"]
MAX_VERTICES = 5_000
ANCHOR_PATTERN = r"^boat$"
MAX_TRACK_POINTS = 200_000
EARTH_RADIUS_M = 6_371_000.0


# preset: (color, fill, fill_opacity, dash, hatch); the same table as PRESETS in plotter-draw.js
_PRESETS: dict[str, tuple[str, str | None, float, bool, bool]] = {
    "info": ("#58a6ff", None, 0.15, False, False),
    "danger": ("#f85149", "#f85149", 0.22, False, True),
    "nogo": ("#8b949e", "#30363d", 0.65, True, False),
    "anchorage": ("#3fb950", None, 0.15, False, False),
    "caution": ("#d29922", None, 0.18, True, False),
}
PRESET_STYLES = {
    k: dict(zip(("color", "fill", "fill_opacity", "dash", "hatch"), v, strict=True))
    for k, v in _PRESETS.items()
}


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


class FeatureStyle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preset: StylePreset = "info"
    color: str = Field(default="#58a6ff", pattern=r"^#[0-9a-fA-F]{6}$")
    fill: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")  # None = like color
    fill_opacity: float = Field(default=0.2, ge=0, le=1)
    weight: float = Field(default=2.5, ge=0.5, le=12)
    dash: bool = False
    hatch: bool = False  # diagonal hatching (danger areas)
    measure: bool = False  # show length / bearing / area labels

    @model_validator(mode="before")
    @classmethod
    def _preset_defaults(cls, v: Any) -> Any:
        """A preset without explicit colours gets the preset's look."""
        if isinstance(v, dict) and v.get("preset") in PRESET_STYLES:
            return {**PRESET_STYLES[v["preset"]], **v}
        return v


class MapFeature(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="", max_length=100)
    kind: FeatureKind
    geometry: dict[str, Any]
    radius_m: float | None = Field(default=None, gt=0, le=1_000_000)
    style: FeatureStyle = Field(default_factory=FeatureStyle)
    symbol: str = Field(default="pin", max_length=20)  # markers
    visible: bool = True
    notes: str = Field(default="", max_length=5000)
    # Lines (a kept ruler, a bearing): per point, "boat" when it is tied to the boat, or
    # None. The map draws those points where the boat is now; the coordinates stay where
    # it was when drawn.
    anchors: list[Annotated[str, Field(pattern=ANCHOR_PATTERN)] | None] | None = None

    @field_validator("geometry")
    @classmethod
    def _geometry(cls, g: dict[str, Any]) -> dict[str, Any]:
        kind, coords = g.get("type"), g.get("coordinates")
        if kind == "Point":
            _check_position(coords)
            n = 1
        elif kind == "LineString":
            if not isinstance(coords, list) or len(coords) < 2:
                raise ValueError("a line needs at least 2 points")
            for c in coords:
                _check_position(c)
            n = len(coords)
        elif kind == "Polygon":
            if not isinstance(coords, list) or not coords:
                raise ValueError("a polygon needs a ring")
            n = 0
            for ring in coords:
                if not isinstance(ring, list) or len(ring) < 4:
                    raise ValueError("a polygon ring needs at least 4 points (closed)")
                for c in ring:
                    _check_position(c)
                n += len(ring)
        else:
            raise ValueError("geometry must be a GeoJSON Point, LineString or Polygon")
        if n > MAX_VERTICES:
            raise ValueError(f"too many points ({n}, max {MAX_VERTICES})")
        return {"type": kind, "coordinates": coords}

    @model_validator(mode="after")
    def _kind_fits(self) -> "MapFeature":
        want = {
            "marker": "Point", "text": "Point", "circle": "Point",
            "line": "LineString", "arrow": "LineString", "bearing": "LineString",
            "polygon": "Polygon",
        }[self.kind]  # fmt: skip
        if self.geometry["type"] != want:
            raise ValueError(f"a {self.kind} needs a {want} geometry")
        if self.kind == "circle" and not self.radius_m:
            raise ValueError("a circle needs radius_m")
        if self.anchors is not None and (
            self.geometry["type"] != "LineString"
            or len(self.anchors) != len(self.geometry["coordinates"])
        ):
            raise ValueError("anchors: one per point of a line")
        return self


def _check_position(c: Any) -> None:
    if (
        not isinstance(c, list | tuple)
        or len(c) < 2
        or not all(isinstance(x, int | float) and math.isfinite(x) for x in c[:2])
        or not (-180 <= c[0] <= 180 and -90 <= c[1] <= 90)
    ):
        raise ValueError(f"not a [lon, lat] position: {c!r}")


TrackPoint = list[float | None]  # [t, lat, lon, sog]


class Track(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    origin: Literal["recorded", "imported", "drawn"] = "recorded"
    color: str = Field(default="#ffb000", pattern=r"^#[0-9a-fA-F]{6}$")
    weight: float = Field(default=2.5, ge=0.5, le=12)
    visible: bool = True
    notes: str = Field(default="", max_length=5000)
    points: list[TrackPoint]
    edits: list[str] = Field(default_factory=list)  # what was done to it, for the record

    @field_validator("points")
    @classmethod
    def _points(cls, pts: list[TrackPoint]) -> list[TrackPoint]:
        if len(pts) > MAX_TRACK_POINTS:
            raise ValueError(f"too many points ({len(pts)}, max {MAX_TRACK_POINTS})")
        for p in pts:
            if len(p) != 4 or p[1] is None or p[2] is None:
                raise ValueError(f"track points are [t, lat, lon, sog]: {p!r}")
            _check_position([p[2], p[1]])
        return pts


# --- track tools -------------------------------------------------------------------


def _num(v: float | None) -> float:
    """A point's t/lat/lon (validated: lat and lon are never None)."""
    return float(v) if v is not None else math.nan


def _gap_m(a: TrackPoint, b: TrackPoint) -> float:
    return distance_m(_num(a[1]), _num(a[2]), _num(b[1]), _num(b[2]))


def despike(points: list[TrackPoint], max_speed: float) -> list[TrackPoint]:
    """Drop fixes that would need more than ``max_speed`` m/s from the last kept one
    (GPS jumps). Points without time are kept."""
    out: list[TrackPoint] = []
    for p in points:
        if out and p[0] is not None and out[-1][0] is not None:
            dt = _num(p[0]) - _num(out[-1][0])
            if dt <= 0 or _gap_m(out[-1], p) / dt > max_speed:
                continue
        out.append(p)
    return out


def smooth(points: list[TrackPoint], window: int) -> list[TrackPoint]:
    """Centred moving average of position over ``window`` points."""
    if window < 2 or len(points) < 3:
        return points
    half = window // 2
    out: list[TrackPoint] = []
    for i, p in enumerate(points):
        near = points[max(0, i - half) : i + half + 1]
        lat = sum(_num(q[1]) for q in near) / len(near)
        lon = sum(_num(q[2]) for q in near) / len(near)
        out.append([p[0], round(lat, 7), round(lon, 7), p[3]])
    return out


def simplify(points: list[TrackPoint], tolerance_m: float) -> list[TrackPoint]:
    """Douglas-Peucker in local metres: drop points closer than ``tolerance_m`` to the line."""
    if len(points) < 3 or tolerance_m <= 0:
        return points
    lat0 = math.radians(sum(_num(p[1]) for p in points) / len(points))
    xy = [(_num(p[2]) * 111_320 * math.cos(lat0), _num(p[1]) * 110_574) for p in points]
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        i, j = stack.pop()
        (x1, y1), (x2, y2) = xy[i], xy[j]
        dx, dy = x2 - x1, y2 - y1
        norm = math.hypot(dx, dy)
        best, at = 0.0, -1
        for k in range(i + 1, j):
            x, y = xy[k]
            dist = abs(dy * (x - x1) - dx * (y - y1)) / norm if norm else math.hypot(x - x1, y - y1)
            if dist > best:
                best, at = dist, k
        if best > tolerance_m:
            keep[at] = True
            stack += [(i, at), (at, j)]
    return [p for p, k in zip(points, keep, strict=True) if k]


def track_length_m(points: list[TrackPoint]) -> float:
    return sum((_gap_m(a, b) for a, b in itertools.pairwise(points)), 0.0)
