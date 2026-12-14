"""All depth grids as one: a single grid in latitude/longitude over all of them.

Where grids overlap, the more important one wins, in the order the chart stacks them
(uploaded over downloaded, finer over coarser); at its edge it blends over a few cells
into the one below, so colours and contour lines run on without a step. Land (0 m or
above) never hides water: where one grid has land and another water, the water counts
(a finer grid can miss a narrow fjord a coarser one has, e.g. the Schlei in GMRT and
EMODnet); land is kept only where no grid has water. The merged grid
then goes through the same map image, hillshade and contours as a single grid
(api/bathy.py), so contour lines no longer break where one grid ends.

Pure Python like the rest: a few million cells take some seconds, so the result is built
once in the background and kept on disk until the grids or their settings change.
"""

import math
from array import array
from dataclasses import dataclass

from logline.core.bathy import _bounds
from logline.core.geotiff import Grid

MERGE_VERSION = 1  # bump when the merging changes: the stored result is built again
MAX_MERGED_CELLS = 8_000_000  # finer grids are merged at a coarser cell beyond this
FEATHER_CELLS = 8  # a grid blends into the one below over this many cells at its edge
M_PER_DEG_LAT = 110_574.0
M_PER_DEG_LON = 111_320.0  # times cos(latitude)


@dataclass
class Part:
    """One grid to merge: its depths (m, positive down, NaN = none), most important first."""

    grid: Grid
    depth: array  # type: ignore[type-arg]
    # a window of a larger grid (core/depthtiles.py): where it starts in that grid and the
    # grid's size, so the blending at the edge is measured from the whole grid's edge
    col0: int = 0
    row0: int = 0
    full_width: int = 0  # 0: the window is the whole grid
    full_height: int = 0


def merged_cell_m(
    parts: list[Part], bounds: tuple[float, float, float, float], max_cells: int = MAX_MERGED_CELLS
) -> float:
    """The finest grid's cell, coarser if the merged grid would have too many cells."""
    s, w, n, e = bounds
    cell = min(min(p.grid.cell_size_m()) for p in parts)
    lat0 = math.radians((s + n) / 2)
    area = (n - s) * M_PER_DEG_LAT * (e - w) * M_PER_DEG_LON * math.cos(lat0)
    return max(cell, math.sqrt(area / max_cells))


def merge(parts: list[Part], max_cells: int = MAX_MERGED_CELLS) -> Grid:
    """One grid (EPSG:4326, depths positive down) over all ``parts``; see the module."""
    if not parts:
        raise ValueError("no depth grids to merge")
    outlines = [_bounds(p.grid) for p in parts]
    s = min(b[0] for b in outlines)
    w = min(b[1] for b in outlines)
    n = max(b[2] for b in outlines)
    e = max(b[3] for b in outlines)
    cell = merged_cell_m(parts, (s, w, n, e), max_cells)
    dlat = cell / M_PER_DEG_LAT
    dlon = cell / (M_PER_DEG_LON * math.cos(math.radians((s + n) / 2)))
    width, height = max(1, math.ceil((e - w) / dlon)), max(1, math.ceil((n - s) / dlat))
    lons = [w + (c + 0.5) * dlon for c in range(width)]
    lats = [n - (r + 0.5) * dlat for r in range(height)]
    out = merge_onto(parts, outlines, lats, lons, cell)
    return Grid(
        width=width,
        height=height,
        values=out,
        x0=w,
        dx=dlon,
        y0=n,
        dy=-dlat,
        epsg=4326,
        crs_name="WGS 84 (all depth grids merged)",
    )


def merge_onto(
    parts: list[Part],
    outlines: list[tuple[float, float, float, float]],
    lats: list[float],
    lons: list[float],
    cell: float,
) -> array:  # type: ignore[type-arg]
    """The merged depths at the cell centres ``lats`` x ``lons`` (row-major; rows need not
    be evenly spaced: map tiles have Web Mercator rows), cells about ``cell`` metres.
    ``outlines``: (south, west, north, east) of each part's whole grid."""
    width, height = len(lons), len(lats)
    out = array("f", [math.nan]) * (width * height)
    rest = array("f", [1.0]) * (width * height)  # weight still open for the grids below
    land = array("f", [math.nan]) * (width * height)  # the first grid's land, if no water
    for part, outline in zip(parts, outlines, strict=True):
        _add(part, out, rest, land, lats, lons, width, outline, cell)
    for i in range(width * height):  # what the grids below did not fill: share it out
        out[i] = out[i] / (1.0 - rest[i]) if rest[i] < 1.0 else land[i]
    return out


def _add(
    part: Part,
    out: array,  # type: ignore[type-arg]
    rest: array,  # type: ignore[type-arg]
    land: array,  # type: ignore[type-arg]
    lats: list[float],
    lons: list[float],
    width: int,
    outline: tuple[float, float, float, float],
    cell: float,
) -> None:
    """Adds one grid under the ones before it: each merged cell takes the share of its
    weight the grids above left open; near this grid's edge, less (blending)."""
    g, d = part.grid, part.depth
    ps, pw, pn, pe = outline
    rows = [r for r, lat in enumerate(lats) if ps <= lat <= pn]
    cols = [c for c, lon in enumerate(lons) if pw <= lon <= pe]
    if not rows or not cols:
        return
    # coarser than the merged cells: bilinear, so its cells do not show as blocks
    smooth = min(g.cell_size_m()) > cell * 1.3
    feather = FEATHER_CELLS * max(1.0, min(g.cell_size_m()) / cell)
    full_w, full_h = part.full_width or g.width, part.full_height or g.height
    geographic = g.epsg == 4326
    if geographic:  # rows and columns of a lat/lon grid follow from lat and lon alone
        fx = {c: (lons[c] - g.x0) / g.dx - 0.5 for c in cols}
    for r in rows:
        lat = lats[r]
        if geographic:
            fy = (lat - g.y0) / g.dy - 0.5
        base = r * width
        for c in cols:
            i = base + c
            if rest[i] < 1e-4:
                continue
            if geographic:
                x, y = fx[c], fy
            else:
                gx, gy = g.from_latlon(lat, lons[c])
                x, y = (gx - g.x0) / g.dx - 0.5, (gy - g.y0) / g.dy - 0.5
            v = _sample(g, d, x, y, smooth)
            if math.isnan(v):
                continue
            if v <= 0:  # land: only where no grid has water (see the module)
                if math.isnan(land[i]):
                    land[i] = v
                continue
            fx_, fy_ = x + part.col0, y + part.row0  # in the whole grid
            edge = min(fx_ + 0.5, full_w - 0.5 - fx_, fy_ + 0.5, full_h - 0.5 - fy_)
            k = min(1.0, max(0.0, edge) / feather) if feather else 1.0
            if k <= 0:
                continue
            share = rest[i] * k
            out[i] = (0.0 if math.isnan(out[i]) else out[i]) + share * v
            rest[i] -= share


def _sample(g: Grid, d: array, x: float, y: float, smooth: bool) -> float:  # type: ignore[type-arg]
    """The grid's depth at fractional cell (x, y) (cell centres at whole numbers)."""
    c, r = round(x), round(y)
    if not (0 <= c < g.width and 0 <= r < g.height):
        return math.nan
    if not smooth:
        return float(d[r * g.width + c])
    c0, r0 = math.floor(x), math.floor(y)
    c1, r1 = min(c0 + 1, g.width - 1), min(r0 + 1, g.height - 1)
    c0, r0 = max(c0, 0), max(r0, 0)
    a, b = d[r0 * g.width + c0], d[r0 * g.width + c1]
    cc, dd = d[r1 * g.width + c0], d[r1 * g.width + c1]
    if math.isnan(a) or math.isnan(b) or math.isnan(cc) or math.isnan(dd):
        return float(d[r * g.width + c])  # at a gap's edge: the nearest cell
    tx, ty = min(1.0, max(0.0, x - c0)), min(1.0, max(0.0, y - r0))
    return float((a * (1 - tx) + b * tx) * (1 - ty) + (cc * (1 - tx) + dd * tx) * ty)
