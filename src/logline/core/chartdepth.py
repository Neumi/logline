"""Chart depth at a position, from the bathymetry depth grids (Settings → Map & charts).

The depth under the cursor on the plotter. Grids are read in a background thread (a large
GeoTIFF takes seconds) and kept thinned to at most MAX_CELLS; they are read again when the
layer list (``bathy.json``) changes. Where several grids cover a position, uploaded grids win over
downloaded ones (Settings → Map & charts, as on the map), then the finest one.
"""

import logging
import math
import threading
import time
from array import array
from dataclasses import dataclass
from pathlib import Path

from pydantic import TypeAdapter

from logline.core.bathy import BathyLayer, depths
from logline.core.geotiff import from_latlon, read_geotiff
from logline.storage.settings import JsonDocument

log = logging.getLogger(__name__)

MAX_CELLS = 4_000_000  # per grid in memory (16 MB as float32)
CHECK_EVERY_S = 5.0  # how often to look for a changed layer list
# deeper than any ocean (or far above sea level): a no-data value the file does not declare,
# e.g. 3.4e38 (the largest float32)
PLAUSIBLE_M = (-1_000.0, 11_500.0)


@dataclass
class _Grid:
    name: str
    width: int
    height: int
    depth: array  # type: ignore[type-arg]  # m, positive down, NaN = no data
    x0: float
    dx: float
    y0: float
    dy: float
    epsg: int
    cell_m: float
    downloaded: bool = False  # from an online source: below uploaded grids

    def at(self, lat: float, lon: float) -> float | None:
        """Bilinear between the four nearest cell centres, skipping cells without data.
        Cells at or above sea level count as 0 m (near the shore the grid is too coarse to
        say more): 0 = the grid has no water here, a small depth = close to its shore."""
        try:
            x, y = from_latlon(self.epsg, lat, lon)
        except ValueError:
            return None
        fc, fr = (x - self.x0) / self.dx - 0.5, (y - self.y0) / self.dy - 0.5
        c0, r0 = math.floor(fc), math.floor(fr)
        if c0 < -1 or r0 < -1 or c0 >= self.width or r0 >= self.height:
            return None
        total = weight = 0.0
        for c, r, w in (
            (c0, r0, (1 - (fc - c0)) * (1 - (fr - r0))),
            (c0 + 1, r0, (fc - c0) * (1 - (fr - r0))),
            (c0, r0 + 1, (1 - (fc - c0)) * (fr - r0)),
            (c0 + 1, r0 + 1, (fc - c0) * (fr - r0)),
        ):
            if 0 <= c < self.width and 0 <= r < self.height and w > 0:
                v = self.depth[r * self.width + c]
                if PLAUSIBLE_M[0] <= v <= PLAUSIBLE_M[1]:  # also False for NaN
                    total += max(v, 0.0) * w
                    weight += w
        # mostly in a gap: no answer; to the cm (land cells give exactly 0, not 1e-12)
        return round(total / weight, 2) if weight > 0.25 else None


def load_grid(tif: Path, name: str, values: str | None, cell_m: float) -> _Grid:
    grid = read_geotiff(tif.read_bytes())
    d, _ = depths(grid, values if values in ("elevation", "depth") else None)  # type: ignore[arg-type]
    step = max(1, math.ceil(math.sqrt(grid.width * grid.height / MAX_CELLS)))
    if step > 1:  # every step-th cell; the cells get step times larger
        w, h = math.ceil(grid.width / step), math.ceil(grid.height / step)
        thin = array("f", (d[r * step * grid.width + c * step] for r in range(h) for c in range(w)))
        d = thin
    else:
        w, h = grid.width, grid.height
    return _Grid(
        name, w, h, d, grid.x0, grid.dx * step, grid.y0, grid.dy * step, grid.epsg, cell_m * step
    )


class ChartDepth:
    """``at(lat, lon)`` → (depth m, layer name) or None. Never blocks on file reads."""

    def __init__(self, layers_doc: Path, folder: Path) -> None:
        self.layers_doc = layers_doc
        self.folder = folder
        self._grids: list[_Grid] = []  # uploaded first, then finest first
        self._stamp: int | None = -1  # bathy.json mtime of the loaded grids
        self._checked = 0.0
        self._loading = False

    def at(self, lat: float | None, lon: float | None) -> tuple[float, str] | None:
        if lat is None or lon is None:
            return None
        self._maybe_reload()
        land: tuple[float, str] | None = None
        for g in self._grids:
            v = g.at(lat, lon)
            if v is not None and v > 0:
                return v, g.name
            if v is not None and land is None:
                land = v, g.name
        # no grid has water here: the first one's 0 (land). Water in any grid wins, as on
        # the chart (core/bathymerge.py): a finer grid can miss a narrow fjord
        return land

    def _maybe_reload(self) -> None:
        now = time.monotonic()
        if self._loading or now - self._checked < CHECK_EVERY_S:
            return
        self._checked = now
        try:
            stamp: int | None = self.layers_doc.stat().st_mtime_ns
        except OSError:
            stamp = None
        if stamp == self._stamp:
            return
        self._loading = True
        threading.Thread(target=self._load, args=(stamp,), daemon=True).start()

    def _load(self, stamp: int | None) -> None:
        grids: list[_Grid] = []
        try:
            doc = JsonDocument(self.layers_doc, TypeAdapter(list[BathyLayer]))
            for layer in doc.load() if stamp is not None else []:
                if layer.kind != "depth":
                    continue
                tif = self.folder / f"{layer.id}.tif"
                try:
                    grid = load_grid(tif, layer.name, layer.values, layer.cell_m)
                    grid.downloaded = layer.file.startswith("download:")
                    grids.append(grid)
                except Exception as e:  # one bad file must not stop the rest
                    log.warning("chart depth: cannot read %s: %s", tif.name, e)
        except Exception as e:
            log.warning("chart depth: cannot read the bathymetry list: %s", e)
        finally:  # also on errors: else it would never look again
            grids.sort(key=lambda g: (g.downloaded, g.cell_m or math.inf))
            self._grids, self._stamp, self._loading = grids, stamp, False
        log.info("chart depth: %d grid(s): %s", len(grids), ", ".join(g.name for g in grids))
