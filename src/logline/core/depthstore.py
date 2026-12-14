"""Depth grids on disk, read a piece at a time, so a grid of any size needs little memory.

A depth grid (api/bathy.py) is kept in the folder ``<data_dir>/bathy/<id>/``:

* ``meta.json``: size, georeference, CRS, the levels, and statistics of the values;
* ``L0.f32``: every cell, row by row, float32 little-endian, NaN = no data, the values
  as the file has them (elevation or depth: the layer setting says which);
* ``L1.f32``, ``L2.f32``, ...: each level the one below averaged over 2 x 2 cells
  (ignoring gaps), half as many cells per side, down to at most MIN_SIDE.

The levels give each use the detail it needs without reading every cell: the map image,
3D mesh and contours take a level of a few million cells (``to_grid``), the depth under
the cursor reads four cells of L0 (``cells``). The statistics (range, 2/50/98 %
percentiles) come from a sample of at most SAMPLE values, taken while the levels are
written: one pass over the file. Layers imported before this keep their ``<id>.tif``;
``ensure`` builds their folder from it on first use.
"""

import json
import math
import os
import shutil
import sys
import threading
from array import array
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from logline.core.geotiff import FileBytes, Grid, GridReader

if TYPE_CHECKING:
    from logline.core.depthdownload import Mosaic

STORE_VERSION = 1
MIN_SIDE = 256  # the coarsest level has at most this many cells per side
SAMPLE = 1_000_000  # values kept for the percentiles
_SWAP = sys.byteorder == "big"  # the files are little-endian


def _half(a: "array[float]", b: "array[float] | None") -> "array[float]":
    """Two rows → one row of 2 x 2 means, ignoring NaN (``b`` None: the last row of an odd
    height; an odd width: the last cell averages one column)."""
    if b is None:
        b = a
    if len(a) % 2:
        a, b = a + array("f", [math.nan]), b + array("f", [math.nan])

    def mean(p: float, q: float, r: float, s: float) -> float:
        t = p + q + r + s
        if t == t:  # no NaN: the usual case
            return t * 0.25
        vals = [v for v in (p, q, r, s) if v == v]
        return sum(vals) / len(vals) if vals else math.nan

    return array("f", map(mean, a[0::2], a[1::2], b[0::2], b[1::2]))


def level_sizes(width: int, height: int) -> list[tuple[int, int]]:
    sizes = [(width, height)]
    while max(sizes[-1]) > MIN_SIDE:
        w, h = sizes[-1]
        sizes.append((math.ceil(w / 2), math.ceil(h / 2)))
    return sizes


def _percentile(sorted_values: list[float], p: float) -> float:
    """As core/bathy.py: the value at index p * n."""
    return sorted_values[min(len(sorted_values) - 1, int(p * len(sorted_values)))]


def build(
    reader: "GridReader | Mosaic",
    path: Path,
    progress: Callable[[float], None] | None = None,
    l0: Path | None = None,
) -> "StoredGrid":
    """Writes the folder ``path`` (replacing it) from a GeoTIFF read block by block.
    ``progress`` gets the share of rows done (0..1). ``l0``: a file already holding
    level 0 as written here (core/depthdownload.py Mosaic): moved in, not written."""
    g = reader.grid
    sizes = level_sizes(g.width, g.height)
    tmp = path.with_name(path.name + ".building")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    files = [open(tmp / f"L{k}.f32", "wb") for k in range(1 if l0 else 0, len(sizes))]  # noqa: SIM115
    if l0:
        files.insert(0, open(os.devnull, "wb"))  # noqa: SIM115
    pending: list[array[float] | None] = [None] * len(sizes)
    stride = max(1, g.width * g.height // SAMPLE)
    sample: list[float] = []
    seen = valid = 0
    lo, hi = math.inf, -math.inf

    def put(k: int, row: "array[float]") -> None:
        if _SWAP:  # the file little-endian; ``row`` stays as it is for the next level
            swapped = array("f", row)
            swapped.byteswap()
            files[k].write(swapped.tobytes())
        else:
            files[k].write(row.tobytes())
        if k + 1 < len(sizes):
            if pending[k] is None:
                pending[k] = row
            else:
                put(k + 1, _half(pending[k], row))  # type: ignore[arg-type]
                pending[k] = None

    try:
        rows = 0
        for _, block in reader.blocks():
            for i in range(len(block) // g.width):
                row = block[i * g.width : (i + 1) * g.width]
                vals = [v for v in row if v == v]
                if vals:
                    valid += len(vals)
                    lo, hi = min(lo, min(vals)), max(hi, max(vals))
                    sample.extend(vals[(-seen) % stride :: stride])
                    seen += len(vals)
                put(0, row)
                rows += 1
            if progress:
                progress(rows / g.height)
        if rows != g.height:
            raise ValueError(f"the file has {rows} rows of data, its header says {g.height}")
        for k in range(len(sizes) - 1):  # rows left over from an odd height
            if (last := pending[k]) is not None:
                pending[k] = None
                put(k + 1, _half(last, None))
    finally:
        for f in files:
            f.close()
    if l0:
        l0.replace(tmp / "L0.f32")
    sample.sort()
    stats: dict[str, Any] = {"cells": g.width * g.height, "valid": valid}
    if valid:
        stats |= {"min": lo, "max": hi, "sample": len(sample)}
        stats |= {f"p{round(p * 100):02d}": _percentile(sample, p) for p in (0.02, 0.5, 0.98)}
    meta = {
        "version": STORE_VERSION,
        "width": g.width,
        "height": g.height,
        "x0": g.x0,
        "dx": g.dx,
        "y0": g.y0,
        "dy": g.dy,
        "epsg": g.epsg,
        "crs_name": g.crs_name,
        "meta": g.meta,
        "levels": sizes,
        "stats": stats,
    }
    (tmp / "meta.json").write_text(json.dumps(meta))
    shutil.rmtree(path, ignore_errors=True)
    tmp.replace(path)
    return StoredGrid(path)


def build_from_tif(
    tif: Path, path: Path, progress: Callable[[float], None] | None = None
) -> "StoredGrid":
    """``build`` from a GeoTIFF file, read a piece at a time."""
    with open(tif, "rb") as f:
        return build(GridReader(FileBytes(f)), path, progress)


class StoredGrid:
    """A grid folder written by ``build``. Opens its files only while reading them, so the
    folder can be deleted at any time (also on Windows)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        m = json.loads((path / "meta.json").read_text())
        self.width: int = m["width"]
        self.height: int = m["height"]
        self.x0: float = m["x0"]
        self.dx: float = m["dx"]
        self.y0: float = m["y0"]
        self.dy: float = m["dy"]
        self.epsg: int = m["epsg"]
        self.crs_name: str = m["crs_name"]
        self.meta: dict[str, Any] = m["meta"]
        self.levels: list[tuple[int, int]] = [(w, h) for w, h in m["levels"]]
        self.stats: dict[str, Any] = m["stats"]
        self.version: int = m["version"]

    def header(self, k: int = 0) -> Grid:
        """Level ``k`` as a Grid without values (size, georeference)."""
        w, h = self.levels[k]
        step = 2**k
        return Grid(
            w, h, array("f"), self.x0, self.dx * step, self.y0, self.dy * step,
            self.epsg, self.crs_name, self.meta,
        )  # fmt: skip

    def level_for(self, max_cells: int | None = None, max_side: int | None = None) -> int:
        """The finest level with at most ``max_cells`` cells and ``max_side`` per side."""
        for k, (w, h) in enumerate(self.levels):
            if (max_cells is None or w * h <= max_cells) and (
                max_side is None or max(w, h) <= max_side
            ):
                return k
        return len(self.levels) - 1

    def to_grid(self, k: int) -> Grid:
        """Level ``k`` with all its values in memory."""
        values = array("f")
        with open(self.path / f"L{k}.f32", "rb") as f:
            values.frombytes(f.read())
        if _SWAP:
            values.byteswap()
        grid = self.header(k)
        grid.values = values
        return grid

    def window(self, k: int, c0: int, r0: int, c1: int, r1: int) -> "array[float]":
        """Columns c0..c1-1 of rows r0..r1-1 of level ``k`` (inside the level), row-major."""
        w = self.levels[k][0]
        out = array("f")
        with open(self.path / f"L{k}.f32", "rb") as f:
            for r in range(r0, r1):
                f.seek((r * w + c0) * 4)
                out.frombytes(f.read((c1 - c0) * 4))
        if _SWAP:
            out.byteswap()
        return out

    def cells(self, k: int, cells: list[tuple[int, int]]) -> list[float]:
        """The values of (column, row) cells of level ``k``; NaN outside the grid."""
        w, h = self.levels[k]
        out = []
        with open(self.path / f"L{k}.f32", "rb") as f:
            for c, r in cells:
                if 0 <= c < w and 0 <= r < h:
                    f.seek((r * w + c) * 4)
                    v = array("f")
                    v.frombytes(f.read(4))
                    if _SWAP:
                        v.byteswap()
                    out.append(v[0])
                else:
                    out.append(math.nan)
        return out

    def guess_values(self) -> str:
        """As core/bathy.py depths(): mostly positive numbers are depths."""
        return "depth" if self.stats.get("valid") and self.stats["p50"] > 0 else "elevation"

    def depth_stats(self, values: str) -> dict[str, float]:
        """min, max, p02, p98 as depths (m, positive down) for ``values`` (elevation:
        negated, so the shallowest depth is the highest elevation)."""
        s = self.stats
        if values == "depth":
            return {"min": s["min"], "max": s["max"], "p02": s["p02"], "p98": s["p98"]}
        return {"min": -s["max"], "max": -s["min"], "p02": -s["p98"], "p98": -s["p02"]}


_locks: dict[Path, threading.Lock] = {}
_guard = threading.Lock()


def ensure(folder: Path, layer_id: str) -> StoredGrid:
    """The layer's stored grid, built from its ``<id>.tif`` first if it has none yet
    (layers imported before the store; one build at a time per layer). Raises
    FileNotFoundError when there is neither."""
    path = folder / layer_id
    if (path / "meta.json").exists():
        return StoredGrid(path)
    with _guard:
        lock = _locks.setdefault(path, threading.Lock())
    with lock:
        if (path / "meta.json").exists():  # built while waiting
            return StoredGrid(path)
        tif = folder / f"{layer_id}.tif"
        if not tif.exists():
            raise FileNotFoundError(f"{layer_id}: no stored grid and no original file")
        return build_from_tif(tif, path)
