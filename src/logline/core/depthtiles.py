"""The depth grids shown on the chart as map tiles: z/x/y, 256 pixels, Web Mercator.

A tile is drawn when the map first asks for it (api/bathy.py keeps it on disk after
that), from every depth grid shown, at the level of each grid (core/depthstore.py) whose
cells are about the size of the tile's pixels: so a grid of any size is drawn at full
detail when zoomed in, and from a small level when zoomed out, reading only the window
of cells under the tile. The grids are combined as core/bathymerge.py does it (the more
important one wins, blending into the next at its edge; water wins over land) and drawn
as core/bathy.py's map image is (fixed depth colours, hillshade, land transparent), so
the tiles look like the single map image they replace.
"""

import math
from array import array
from dataclasses import dataclass

from logline.core.bathy import _bounds, depth_colour, hillshade, png
from logline.core.bathymerge import Part, merge_onto
from logline.core.depthstore import StoredGrid
from logline.core.geotiff import Grid

TILE_VERSION = 1  # bump when tiles are drawn differently: the cached ones are drawn again
TILE = 256  # pixels per side
EARTH_M = 40_075_016.686  # equator
MAX_ZOOM = 22
OVERZOOM = 1  # zoom levels past the finest grid's own, drawn smoothly (bilinear)
EMPTY = png(1, 1, b"\0\0\0\0")  # nothing in the tile (the map stretches it)


@dataclass
class TileGrid:
    """One depth grid to draw, most important first (api/bathy.py merge_inputs)."""

    store: StoredGrid
    sign: float  # 1: the file has depths, -1: elevations
    outline: tuple[float, float, float, float]  # south, west, north, east
    cell_m: float  # of level 0

    @classmethod
    def of(cls, store: StoredGrid, values: str) -> "TileGrid":
        full = store.header(0)
        return cls(store, 1.0 if values == "depth" else -1.0, _bounds(full), full.cell_size_m()[0])


def tile_bounds(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    """South, west, north, east of a tile."""
    n = 2**z

    def lat(row: float) -> float:
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * row / n))))

    return lat(y + 1), x / n * 360 - 180, lat(y), (x + 1) / n * 360 - 180


def native_zoom(cell_m: float, lat: float) -> int:
    """The zoom whose pixels are about ``cell_m`` at ``lat``."""
    pixel_z0 = EARTH_M * math.cos(math.radians(lat)) / TILE
    return max(0, min(MAX_ZOOM, math.ceil(math.log2(pixel_z0 / max(cell_m, 0.01)))))


def max_zoom(grids: list[TileGrid]) -> int:
    """The finest zoom drawn: the finest grid's own, plus OVERZOOM."""
    if not grids:
        return 0
    return min(
        MAX_ZOOM,
        max(native_zoom(g.cell_m, (g.outline[0] + g.outline[2]) / 2) for g in grids) + OVERZOOM,
    )


def _merc(lat: float) -> float:
    return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


def _part(g: TileGrid, lats: list[float], lons: list[float], pixel_m: float) -> Part | None:
    """The window of ``g`` under the tile, at the level matching ``pixel_m``."""
    k = 0  # the coarsest level whose cells are still no larger than a pixel
    while k + 1 < len(g.store.levels) and g.cell_m * 2 ** (k + 1) <= pixel_m:
        k += 1
    hdr = g.store.header(k)
    if hdr.epsg == 4326:
        xs = [(lon - hdr.x0) / hdr.dx for lon in (lons[0], lons[-1])]
        ys = [(lat - hdr.y0) / hdr.dy for lat in (lats[0], lats[-1])]
    else:  # projected: the window around the tile's outline
        xs, ys = [], []
        step = max(1, len(lons) // 8)
        edge = [(lats[0], lon) for lon in lons[::step]] + [(lats[-1], lon) for lon in lons[::step]]
        edge += [(lat, lons[0]) for lat in lats[::step]] + [(lat, lons[-1]) for lat in lats[::step]]
        for lat, lon in edge:
            try:
                px, py = hdr.from_latlon(lat, lon)
            except ValueError:
                continue
            xs.append((px - hdr.x0) / hdr.dx)
            ys.append((py - hdr.y0) / hdr.dy)
        if not xs:
            return None
    margin = 2  # neighbours for bilinear sampling
    c0, c1 = max(0, math.floor(min(xs)) - margin), min(hdr.width, math.ceil(max(xs)) + margin)
    r0, r1 = max(0, math.floor(min(ys)) - margin), min(hdr.height, math.ceil(max(ys)) + margin)
    if c0 >= c1 or r0 >= r1:
        return None
    values = g.store.window(k, c0, r0, c1, r1)
    depth = array("f", (g.sign * v for v in values))
    x0, y0 = hdr.x0 + c0 * hdr.dx, hdr.y0 + r0 * hdr.dy
    window = Grid(c1 - c0, r1 - r0, depth, x0, hdr.dx, y0, hdr.dy, hdr.epsg, hdr.crs_name)
    return Part(window, depth, c0, r0, hdr.width, hdr.height)


def render(grids: list[TileGrid], z: int, x: int, y: int) -> bytes:
    """The tile as PNG (EMPTY when no grid has water in it)."""
    s, w, n, e = tile_bounds(z, x, y)
    near = [
        g
        for g in grids
        if g.outline[0] < n and g.outline[2] > s and g.outline[1] < e and g.outline[3] > w
    ]
    if not near:
        return EMPTY
    side = TILE + 2  # a pixel all round, for the shading at the tile's edge
    dlon = (e - w) / TILE
    lons = [w + (c - 0.5) * dlon for c in range(side)]
    top, bottom = _merc(n), _merc(s)
    ys = [top + (bottom - top) * (r - 0.5) / TILE for r in range(side)]  # Mercator: even
    lats = [math.degrees(2 * math.atan(math.exp(y)) - math.pi / 2) for y in ys]
    pixel_m = dlon * 111_320 * math.cos(math.radians((s + n) / 2))
    parts, outlines = [], []
    for g in near:
        if (part := _part(g, lats, lons, pixel_m)) is not None:
            parts.append(part)
            outlines.append(g.outline)
    if not parts:
        return EMPTY
    d = merge_onto(parts, outlines, lats, lons, pixel_m)
    if not any(v > 0 for v in d):  # land and gaps only (NaN > 0 is False)
        return EMPTY
    # as map_image: land shaded flat, water by its relief
    flat = array("f", (v if math.isnan(v) or v > 0 else 0.0 for v in d))
    dlat = pixel_m / 110_574  # square pixels for the shading, at the tile's latitude
    grid = Grid(side, side, flat, w - dlon, dlon, (s + n) / 2 + side / 2 * dlat, -dlat, 4326)
    shade = hillshade(grid, flat)
    rgba = bytearray(TILE * TILE * 4)
    for r in range(TILE):
        base = (r + 1) * side + 1
        for c in range(TILE):
            v = d[base + c]
            if not v > 0:  # land, or no data
                continue
            red, green, blue = depth_colour(v)
            sh = shade[base + c]
            k = 0.45 + 0.75 * (0.5 if math.isnan(sh) else sh)
            i = (r * TILE + c) * 4
            rgba[i : i + 4] = bytes((min(255, int(red * k)), min(255, int(green * k)),
                                     min(255, int(blue * k)), 255))  # fmt: skip
    return png(TILE, TILE, rgba)
