"""Bathymetry layers from GeoTIFF depth grids (Settings → Map & GIS).

At import, a grid (``core.geotiff``) becomes
* a map image: depth colours with hillshade, resampled to latitude/longitude
  (Web Mercator rows, so it lines up with Leaflet), PNG with transparent gaps;
* a 3D mesh: a decimated grid of points in metres east/north of the grid centre,
  with depth (positive down), for the seafloor in the 3D view;
* depth contours (GeoJSON lines), built on first use and again when the interval
  changes.
These are files next to the original TIFF.
"""

import math
import struct
import zlib
from array import array
from itertools import pairwise
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, model_validator

from logline.core.geo import to_enu
from logline.core.geotiff import Grid, Image

if TYPE_CHECKING:
    from logline.core.depthstore import StoredGrid

MAX_IMAGE_PIXELS = 2_000_000  # map image, after resampling
MAX_MESH_SIDE = 256  # 3D mesh points per side
MAX_CONTOUR_SIDE = 800  # contour grid cells per side (block means beyond)
CONTOUR_LEVELS = 15  # about this many lines over the depth range with the automatic interval
INDEX_EVERY = 5  # every 5th line is an index contour (thicker, labelled)
SHADE_EXAGGERATION = 3.0  # seafloor relief is gentle; steeper shading shows it

# One fixed colour scale for every depth grid (and the charted depth areas, shore.js), so
# a depth has the same colour everywhere: light yellow (shallow) → green → cyan → blue →
# deep violet. The stops are the usual chart contour depths (0, 2, 5, 10, 20, 50, 200 m);
# between them the colour changes evenly, deeper than the last stop it stays.
# Kept in step with DEPTH_STOPS in web/static/basemap.js.
DEPTH_STOPS = [
    (0.0, (240, 249, 168)),
    (2.0, (143, 224, 181)),
    (5.0, (72, 194, 210)),
    (10.0, (82, 160, 216)),
    (20.0, (58, 110, 192)),
    (50.0, (52, 62, 152)),
    (200.0, (42, 24, 108)),
]


# How map images are drawn; layers with an older style get a new image on first view
# (api/bathy.py). 2: land in the land colour, depth colours over the water only.
IMAGE_STYLE = 5  # 5: fixed colour scale (4: per-grid scale, land transparent)


class BathyLayer(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    name: str = Field(min_length=1, max_length=100)
    # depth: a grid (map colours, contours, 3D seafloor); image: a picture placed on the
    # map (sidescan or photo mosaic, RGB chart), nothing else
    kind: Literal["depth", "image"] = "depth"
    corners: list[list[float]] = Field(default_factory=list)  # image: lat/lon of NW, NE, SW
    image_size: list[int] = Field(default_factory=list)  # image: [width, height] of the PNG
    image_kind: str = ""  # image: "RGB", "grey + alpha", ...
    show_map: bool = True
    show_3d: bool = True
    opacity: float = Field(default=0.85, ge=0.05, le=1)
    file: str = ""  # original file name
    epsg: int = 0
    crs: str = ""
    width: int = 0
    height: int = 0
    cell_m: float = 0.0  # cell size, metres
    bounds: list[list[float]] = Field(default_factory=list)  # [[south, west], [north, east]]
    depth_min: float = 0.0  # shallowest, m (positive down)
    depth_max: float = 0.0  # deepest
    coverage: float = 0.0  # share of cells with data
    color_range: list[float] = Field(default_factory=list)  # most of the depths (2-98 %)
    values: Literal["elevation", "depth"] = "elevation"  # how the file stores it
    show_contours: bool = True
    contour_labels: bool = True
    contour_interval: float = Field(default=0, ge=0, le=10_000)  # m; 0 = automatic
    contours_3d: bool = True  # draped over the 3D seafloor (with show_3d)
    image_style: int = 1  # IMAGE_STYLE of the map image (1: before the style existed)

    @model_validator(mode="before")
    @classmethod
    def _contours_like_image(cls, data: Any) -> Any:
        """Layers imported before contours existed: contours on where the image is."""
        if isinstance(data, dict) and "show_contours" not in data:
            return {**data, "show_contours": data.get("show_map", True)}
        return data

    imported: str = ""
    notes: str = ""


def depths(grid: Grid, values: Literal["elevation", "depth"] | None = None) -> tuple[array, str]:  # type: ignore[type-arg]
    """Depth (m, positive down) per cell. Elevation grids (seafloor negative) are
    negated; grids with only positive numbers are taken as depths."""
    if values is None:  # the median decides (sorting is for this only: large grids pass it)
        valid = sorted(v for v in grid.values if not math.isnan(v))
        values = "depth" if valid and valid[len(valid) // 2] > 0 else "elevation"
    sign = 1.0 if values == "depth" else -1.0
    return array("f", (sign * v for v in grid.values)), values


def _percentile(sorted_values: list[float], p: float) -> float:
    return sorted_values[min(len(sorted_values) - 1, int(p * len(sorted_values)))]


def _bounds(grid: Grid) -> tuple[float, float, float, float]:
    """South, west, north, east of the grid outline (edges sampled, UTM curves)."""
    lats, lons = [], []
    for i in range(11):
        f = i / 10
        for col, row in ((f * grid.width, 0), (f * grid.width, grid.height), (0, f * grid.height),
                         (grid.width, f * grid.height)):  # fmt: skip
            lat, lon = grid.to_latlon(grid.x0 + col * grid.dx, grid.y0 + row * grid.dy)
            lats.append(lat)
            lons.append(lon)
    return min(lats), min(lons), max(lats), max(lons)


def hillshade(grid: Grid, d: array, azimuth: float = 315, altitude: float = 45) -> array:  # type: ignore[type-arg]
    """0..1 per cell (Horn's method on depth, light from the north-west)."""
    w, h = grid.width, grid.height
    cx, cy = grid.cell_size_m()
    az, alt = math.radians(360 - azimuth + 90), math.radians(altitude)
    out = array("f", [math.nan]) * (w * h)

    def z(c: int, r: int, default: float) -> float:
        if 0 <= c < w and 0 <= r < h:
            v = d[r * w + c]
            return default if math.isnan(v) else -v  # elevation for shading
        return default

    for r in range(h):
        for c in range(w):
            v = d[r * w + c]
            if math.isnan(v):
                continue
            e = -v
            a, b, cc = z(c - 1, r - 1, e), z(c, r - 1, e), z(c + 1, r - 1, e)
            dd, ff = z(c - 1, r, e), z(c + 1, r, e)
            g, hh, i = z(c - 1, r + 1, e), z(c, r + 1, e), z(c + 1, r + 1, e)
            dzdx = SHADE_EXAGGERATION * ((cc + 2 * ff + i) - (a + 2 * dd + g)) / (8 * cx)
            dzdy = SHADE_EXAGGERATION * ((g + 2 * hh + i) - (a + 2 * b + cc)) / (8 * cy)
            slope = math.atan(math.hypot(dzdx, dzdy))
            aspect = math.atan2(dzdy, -dzdx)
            shade = math.sin(alt) * math.cos(slope) + math.cos(alt) * math.sin(slope) * math.cos(
                az - aspect
            )
            out[r * w + c] = max(0.0, shade)
    return out


def depth_colour(depth: float) -> tuple[int, int, int]:
    """A depth's colour (m, positive down) on the fixed scale."""
    if depth <= DEPTH_STOPS[0][0]:
        return DEPTH_STOPS[0][1]
    for (d0, c0), (d1, c1) in pairwise(DEPTH_STOPS):
        if depth <= d1:
            f = (depth - d0) / (d1 - d0)
            return tuple(round(a + (b - a) * f) for a, b in zip(c0, c1, strict=True))  # type: ignore[return-value]
    return DEPTH_STOPS[-1][1]


def png(width: int, height: int, rgba: bytes | bytearray) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    rows = b"".join(b"\0" + bytes(rgba[r * width * 4 : (r + 1) * width * 4]) for r in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 6))
        + chunk(b"IEND", b"")
    )


def water_range(lo: float, hi: float) -> tuple[float, float]:
    """The depth range over the water only (for the automatic contour interval)."""
    return (max(lo, 0.0), hi) if hi > 0 else (lo, hi)


def map_image(
    grid: Grid,
    d: array,  # type: ignore[type-arg]
    max_pixels: int = MAX_IMAGE_PIXELS,
    bounds: tuple[float, float, float, float] | None = None,
) -> tuple[bytes, list[list[float]]]:
    """PNG covering the grid's lat/lon bounds (rows linear in Web Mercator y) and
    those bounds [[south, west], [north, east]]. Colours: the fixed scale (DEPTH_STOPS).
    ``bounds`` (south, west, north, east): these instead of the grid's own, e.g. those of
    the full grid when ``grid`` is a coarser level of it (core/depthstore.py)."""
    south, west, north, east = bounds or _bounds(grid)
    # land is left out (transparent): near the shore a grid's cells are too coarse to say
    # where the water starts (a harbour can come out as land); the downloaded shoreline, or
    # the background map, shows the land. Water shading ignores the land's relief.
    d = array("f", (v if math.isnan(v) or v > 0 else 0.0 for v in d))
    shade = hillshade(grid, d)
    cx, cy = grid.cell_size_m()
    lat0 = math.radians((south + north) / 2)
    width_m = (east - west) * 111_320 * math.cos(lat0)
    height_m = (north - south) * 110_574
    scale = min(cx, cy)  # output pixel ≈ source cell
    ow, oh = max(1, round(width_m / scale)), max(1, round(height_m / scale))
    if ow * oh > max_pixels:
        f = math.sqrt(max_pixels / (ow * oh))
        ow, oh = max(1, int(ow * f)), max(1, int(oh * f))

    def merc(lat: float) -> float:
        return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))

    y_top, y_bottom = merc(north), merc(south)
    rgba = bytearray(ow * oh * 4)
    for r in range(oh):
        my = y_top + (y_bottom - y_top) * (r + 0.5) / oh
        lat = math.degrees(2 * math.atan(math.exp(my)) - math.pi / 2)
        for c in range(ow):
            lon = west + (east - west) * (c + 0.5) / ow
            x, y = grid.from_latlon(lat, lon)
            col = math.floor((x - grid.x0) / grid.dx)
            row = math.floor((y - grid.y0) / grid.dy)
            if not (0 <= col < grid.width and 0 <= row < grid.height):
                continue
            v = d[row * grid.width + col]
            if math.isnan(v) or v <= 0:
                continue
            red, green, blue = depth_colour(v)
            s = shade[row * grid.width + col]
            k = 0.45 + 0.75 * (0.5 if math.isnan(s) else s)
            i = (r * ow + c) * 4
            rgba[i : i + 4] = bytes((min(255, int(red * k)), min(255, int(green * k)),
                                     min(255, int(blue * k)), 255))  # fmt: skip
    return png(ow, oh, rgba), [[south, west], [north, east]]


def mesh(grid: Grid, d: array) -> dict[str, Any]:  # type: ignore[type-arg]
    """Decimated points for the 3D seafloor: metres east/north of ``anchor`` (the grid
    centre), depth positive down (None = no data). Row-major, ``cols`` per row."""
    step = max(1, math.ceil(max(grid.width, grid.height) / MAX_MESH_SIDE))
    cols = list(range(0, grid.width, step))
    rows = list(range(0, grid.height, step))
    anchor = grid.to_latlon(*grid.center(grid.width / 2 - 0.5, grid.height / 2 - 0.5))
    east, north, depth = [], [], []
    for r in rows:
        for c in cols:
            # block mean, ignoring gaps
            vals = [
                d[rr * grid.width + cc]
                for rr in range(r, min(r + step, grid.height))
                for cc in range(c, min(c + step, grid.width))
                if not math.isnan(d[rr * grid.width + cc])
            ]
            lat, lon = grid.to_latlon(*grid.center(c + (step - 1) / 2, r + (step - 1) / 2))
            e, n = to_enu(anchor[0], anchor[1], lat, lon)
            east.append(round(e, 2))
            north.append(round(n, 2))
            depth.append(round(sum(vals) / len(vals), 2) if vals else None)
    return {
        "anchor": list(anchor),
        "cols": len(cols),
        "rows": len(rows),
        "east": east,
        "north": north,
        "depth": depth,
        "cell_m": round(grid.cell_size_m()[0] * step, 3),
    }


def prepare(
    grid: Grid, values: Literal["elevation", "depth"] | None = None
) -> tuple[dict[str, Any], bytes, dict[str, Any]]:
    """Layer facts, map PNG and 3D mesh for an imported grid; ``values`` None: guessed."""
    d, read_as = depths(grid, values)
    valid = sorted(v for v in d if not math.isnan(v))
    if not valid:
        raise ValueError("the grid has no data (all cells empty)")
    lo, hi = water_range(_percentile(valid, 0.02), _percentile(valid, 0.98))
    image, bounds = map_image(grid, d)
    facts = {
        "epsg": grid.epsg,
        "crs": " · ".join(filter(None, [grid.crs_name, f"EPSG:{grid.epsg}"])),
        "width": grid.width,
        "height": grid.height,
        "cell_m": round(grid.cell_size_m()[0], 3),
        "bounds": [[round(x, 7) for x in p] for p in bounds],
        "depth_min": round(valid[0], 2),
        "depth_max": round(valid[-1], 2),
        "coverage": round(len(valid) / len(d), 3),
        "values": read_as,
        "color_range": [round(lo, 2), round(hi, 2)],
        "image_style": IMAGE_STYLE,
    }
    return facts, image, mesh(grid, d)


def stored_map_image(store: "StoredGrid", values: Literal["elevation", "depth"]) -> bytes:
    """The map image of a grid on disk, from a level of at most 2 x MAX_IMAGE_PIXELS
    cells, placed by the full grid's bounds."""
    level = store.to_grid(store.level_for(max_cells=2 * MAX_IMAGE_PIXELS))
    return map_image(level, depths(level, values)[0], bounds=_bounds(store.header(0)))[0]


def prepare_stored(
    store: "StoredGrid", values: Literal["elevation", "depth"] | None = None
) -> tuple[dict[str, Any], bytes, dict[str, Any]]:
    """As ``prepare``, from a grid on disk (core/depthstore.py): the facts from its
    statistics, the map image and mesh from levels small enough to hold in memory."""
    if not store.stats["valid"]:
        raise ValueError("the grid has no data (all cells empty)")
    read_as: Literal["elevation", "depth"] = values or store.guess_values()  # type: ignore[assignment]
    s = store.depth_stats(read_as)
    lo, hi = water_range(s["p02"], s["p98"])
    full = store.header(0)
    bounds = _bounds(full)
    image = stored_map_image(store, read_as)
    level = store.to_grid(store.level_for(max_side=2 * MAX_MESH_SIDE))
    seafloor = mesh(level, depths(level, read_as)[0])
    facts = {
        "epsg": full.epsg,
        "crs": " · ".join(filter(None, [full.crs_name, f"EPSG:{full.epsg}"])),
        "width": full.width,
        "height": full.height,
        "cell_m": round(full.cell_size_m()[0], 3),
        "bounds": [
            [round(x, 7) for x in p] for p in ((bounds[0], bounds[1]), (bounds[2], bounds[3]))
        ],
        "depth_min": round(s["min"], 2),
        "depth_max": round(s["max"], 2),
        "coverage": round(store.stats["valid"] / store.stats["cells"], 3),
        "values": read_as,
        "color_range": [round(lo, 2), round(hi, 2)],
        "image_style": IMAGE_STYLE,
    }
    return facts, image, seafloor


def prepare_image(img: Image) -> tuple[dict[str, Any], bytes]:
    """Layer facts and PNG for an image GeoTIFF. The PNG keeps the file's own pixel grid
    (UTM grids are turned against north); the map places it by its corners."""
    x1, y1 = img.x0 + img.width * img.dx, img.y0 + img.height * img.dy
    nw, ne = img.to_latlon(img.x0, img.y0), img.to_latlon(x1, img.y0)
    sw, se = img.to_latlon(img.x0, y1), img.to_latlon(x1, y1)
    lats, lons = [p[0] for p in (nw, ne, sw, se)], [p[1] for p in (nw, ne, sw, se)]
    if not all(-90 <= v <= 90 for v in lats) or not all(-180 <= v <= 180 for v in lons):
        raise ValueError("the image lies outside -90..90 / -180..180 — check its CRS")
    empty = img.rgba[3::4].count(0)
    if empty == img.width * img.height:
        raise ValueError("the image is empty (every pixel transparent)")
    cell = abs(img.dx / img.step)
    if img.epsg == 4326:
        cell *= 111_320 * math.cos(math.radians(nw[0]))
    facts = {
        "kind": "image",
        "epsg": img.epsg,
        "crs": " · ".join(filter(None, [img.crs_name, f"EPSG:{img.epsg}"])),
        "width": img.source_width,
        "height": img.source_height,
        "cell_m": round(cell, 3),
        "bounds": [[round(f(v), 7) for v in (lats, lons)] for f in (min, max)],
        "corners": [[round(p[0], 8), round(p[1], 8)] for p in (nw, ne, sw)],
        "image_size": [img.width, img.height],
        "image_kind": img.kind,
        "coverage": round(1 - empty / (img.width * img.height), 3),
        "show_3d": False,
        "show_contours": False,
        "contours_3d": False,
        "opacity": 1.0,
    }
    return facts, png(img.width, img.height, img.rgba)


# --- contours ------------------------------------------------------------------


# Raised when contours come out differently: files built before are rebuilt (api/bathy.py).
# 2: hills and hollows (closed rings) were lost in the simplification before.
# 3: no lines at 0 m and above (land).
# 4: built with the layer's values (elevation/depth), not a new guess (land and sea flipped).
CONTOURS_VERSION = 4


def nice_interval(lo: float, hi: float, levels: int = CONTOUR_LEVELS) -> float:
    """The round step (1, 2 or 5 * 10^n m) closest to giving ``levels`` lines over lo..hi."""
    raw = max(hi - lo, 0.01) / levels
    exp = 10.0 ** math.floor(math.log10(raw))
    return min((m * exp for m in (1, 2, 5, 10)), key=lambda step: abs(math.log(step / raw)))


def _smoothed(
    grid: Grid,
    d: array,  # type: ignore[type-arg]
    max_side: int = MAX_CONTOUR_SIDE,
) -> tuple[list[float], int, int, int]:
    """Block means (at most ``max_side`` per side), then a 3x3 mean: contours of
    raw survey grids are ragged with noise. Gaps stay NaN. Returns values, w, h, step."""
    step = max(1, math.ceil(max(grid.width, grid.height) / max_side))
    w, h = math.ceil(grid.width / step), math.ceil(grid.height / step)
    blocks = []
    for r in range(h):
        for c in range(w):
            vals = [
                v
                for rr in range(r * step, min((r + 1) * step, grid.height))
                for cc in range(c * step, min((c + 1) * step, grid.width))
                if not math.isnan(v := d[rr * grid.width + cc])
            ]
            blocks.append(sum(vals) / len(vals) if vals else math.nan)
    out = []
    for r in range(h):
        for c in range(w):
            if math.isnan(blocks[r * w + c]):
                out.append(math.nan)
                continue
            near = [
                v
                for rr in range(max(0, r - 1), min(h, r + 2))
                for cc in range(max(0, c - 1), min(w, c + 2))
                if not math.isnan(v := blocks[rr * w + cc])
            ]
            out.append(sum(near) / len(near))
    return out, w, h, step


# Marching squares: corners a (top left), b (top right), c (bottom right), d (bottom
# left), bit set = deeper than the level. Edges: 0 top, 1 right, 2 bottom, 3 left.
_CASES: dict[int, tuple[tuple[int, int], ...]] = {
    1: ((3, 2),), 2: ((2, 1),), 3: ((3, 1),), 4: ((0, 1),), 5: ((0, 1), (3, 2)),
    6: ((0, 2),), 7: ((3, 0),), 8: ((3, 0),), 9: ((0, 2),), 10: ((3, 0), (2, 1)),
    11: ((0, 1),), 12: ((3, 1),), 13: ((2, 1),), 14: ((3, 2),),
}  # fmt: skip
# Saddles (two opposite corners deeper): by default the deeper corners are cut off;
# when the cell centre is deeper too, the shallower ones are.
_SADDLE = {5: ((3, 0), (2, 1)), 10: ((3, 2), (0, 1))}


def _simplify(pts: list[tuple[float, float]], tol: float) -> list[tuple[float, float]]:
    """Douglas-Peucker (iterative). A closed ring (first point = last) is split at its
    point farthest from the start: measured against a line from a point to itself, every
    point would be at distance 0 and the ring (a hill or a hollow) would vanish."""
    if len(pts) < 3:
        return pts
    if pts[0] == pts[-1]:
        x0, y0 = pts[0]
        far = max(range(len(pts)), key=lambda k: math.hypot(pts[k][0] - x0, pts[k][1] - y0))
        if far in (0, len(pts) - 1):
            return pts
        ring = _simplify(pts[: far + 1], tol)[:-1] + _simplify(pts[far:], tol)
        return ring if len(ring) >= 4 else pts  # at least a triangle, closed
    return _simplify_open(pts, tol)


def _simplify_open(pts: list[tuple[float, float]], tol: float) -> list[tuple[float, float]]:
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        (x1, y1), (x2, y2) = pts[i], pts[j]
        dx, dy = x2 - x1, y2 - y1
        norm = math.hypot(dx, dy) or 1e-12
        best, at = 0.0, -1
        for k in range(i + 1, j):
            dist = abs(dy * (pts[k][0] - x1) - dx * (pts[k][1] - y1)) / norm
            if dist > best:
                best, at = dist, k
        if best > tol:
            keep[at] = True
            stack += [(i, at), (at, j)]
    return [p for p, k in zip(pts, keep, strict=True) if k]


def contours(
    grid: Grid,
    d: array,  # type: ignore[type-arg]
    interval: float,
    max_side: int = MAX_CONTOUR_SIDE,
) -> dict[str, Any]:
    """Depth contours as a GeoJSON FeatureCollection of LineStrings (lon, lat) with
    ``depth`` (m, positive down) and ``index`` (every INDEX_EVERY-th level)."""
    v, w, h, step = _smoothed(grid, d, max_side)
    valid = [x for x in v if not math.isnan(x)]
    if not valid or interval <= 0:
        return {"type": "FeatureCollection", "interval": interval, "version": CONTOURS_VERSION,
                "features": []}  # fmt: skip
    first = max(1, math.ceil(min(valid) / interval))  # under water only: no land contours
    last = math.floor(max(valid) / interval)
    # segments per level, as pairs of edge keys; an edge key names the grid edge the
    # point lies on, so neighbouring cells share it and the pieces join up exactly
    pieces: dict[int, list[tuple[tuple[int, int, int], tuple[int, int, int]]]] = {}
    for r in range(h - 1):
        for c in range(w - 1):
            a, b = v[r * w + c], v[r * w + c + 1]
            cc, dd = v[(r + 1) * w + c + 1], v[(r + 1) * w + c]
            if math.isnan(a) or math.isnan(b) or math.isnan(cc) or math.isnan(dd):
                continue
            lo, hi = min(a, b, cc, dd), max(a, b, cc, dd)
            for n in range(
                max(first, math.ceil(lo / interval)), min(last, math.floor(hi / interval)) + 1
            ):
                level = n * interval
                case = (a > level) * 8 + (b > level) * 4 + (cc > level) * 2 + (dd > level)
                segs = _CASES.get(case)
                if not segs:
                    continue
                if case in _SADDLE and (a + b + cc + dd) / 4 > level:
                    segs = _SADDLE[case]
                edge = ((r, c, 0), (r, c + 1, 1), (r + 1, c, 0), (r, c, 1))  # (row, col, vertical)
                lst = pieces.setdefault(n, [])
                lst.extend((edge[e1], edge[e2]) for e1, e2 in segs)

    def point(key: tuple[int, int, int], level: float) -> tuple[float, float]:
        r, c, vertical = key
        r2, c2 = (r + 1, c) if vertical else (r, c + 1)
        v1, v2 = v[r * w + c], v[r2 * w + c2]
        f = (level - v1) / (v2 - v1) if v2 != v1 else 0.5
        return c + (c2 - c) * f, r + (r2 - r) * f

    features = []
    for n, level_segs in sorted(pieces.items()):
        level = n * interval
        for line in _join(level_segs):
            pts = _simplify([point(k, level) for k in line], 0.3)
            coords = []
            for x, y in pts:  # decimated grid → source cell → lon/lat
                lat, lon = grid.to_latlon(
                    *grid.center(x * step + (step - 1) / 2, y * step + (step - 1) / 2)
                )
                coords.append([round(lon, 7), round(lat, 7)])
            if len(coords) >= 2:
                features.append({
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": coords},
                    "properties": {"depth": round(level, 3), "index": n % INDEX_EVERY == 0},
                })  # fmt: skip
    return {
        "type": "FeatureCollection", "interval": interval, "version": CONTOURS_VERSION,
        "features": features,
    }  # fmt: skip


def _join(segs: list[tuple[Any, Any]]) -> list[list[Any]]:
    """Chain segments sharing end points into lines (closed rings end where they start)."""
    ends: dict[Any, list[int]] = {}
    for i, (p, q) in enumerate(segs):
        ends.setdefault(p, []).append(i)
        ends.setdefault(q, []).append(i)
    used = [False] * len(segs)
    lines = []
    for start in range(len(segs)):
        if used[start]:
            continue
        used[start] = True
        line = list(segs[start])
        for forward in (True, False):  # grow from the tail, then from the head
            while True:
                tip = line[-1] if forward else line[0]
                nxt = next((i for i in ends[tip] if not used[i]), None)
                if nxt is None:
                    break
                used[nxt] = True
                p, q = segs[nxt]
                other = q if p == tip else p
                if forward:
                    line.append(other)
                else:
                    line.insert(0, other)
        lines.append(line)
    return lines
