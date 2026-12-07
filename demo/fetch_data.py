"""Download the demo's depth grid and seamarks for Kiel Bay into demo/data/ (run by hand;
the results are committed, so the demo needs no internet for them).

    python demo/fetch_data.py [--area SOUTH WEST NORTH EAST] [--cell 50]

Uses the server's own code, so the demo shows what the server would after the same
downloads under Settings → Map & charts:

- depth: GMRT (www.gmrt.org) through ``core/depthdownload.py``, imported like on the
  server (``api/bathy.py``): the map image, contours, the 3D mesh, and a grid for the
  depth under the cursor. CC BY 4.0: see demo/data/depth/LICENSE.md.
- seamarks and shoreline: OpenStreetMap through the Overpass API
  (``api/seamarks.py``, ``core/seamarks.py``, ``core/shore.py``). ODbL: see
  demo/data/seamarks/LICENSE.md.

The downloaded GeoTIFF is kept in demo/.cache/ (not committed): a second run does not
download it again.
"""

import argparse
import asyncio
import gzip
import json
import math
import shutil
import sys
import tempfile
from array import array
from pathlib import Path
from typing import Any

import httpx

from logline.api.bathy import _process, contour_interval
from logline.api.seamarks import fetch_overpass
from logline.core import seamarks as sm
from logline.core import shore as sh
from logline.core.bathy import BathyLayer, contours, depths
from logline.core.clock import isoformat, utc_now
from logline.core.depthdownload import DownloadRequest, check, url
from logline.core.geotiff import read_geotiff

DEMO = Path(__file__).resolve().parent
DATA = DEMO / "data"
CACHE = DEMO / ".cache"
KIEL_BAY = (54.30, 9.80, 54.75, 10.75)  # south, west, north, east: around the sim boat
GRID_MAX_CELLS = 1_500_000  # the depth readout's grid (int16 decimetres, gzipped)
NO_DEPTH = -32768


def write_gz(path: Path, data: bytes) -> None:
    path.write_bytes(gzip.compress(data, 9, mtime=0))  # mtime 0: same bytes, same file


def compact(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode()


def fetch_depth(area: tuple[float, float, float, float], cell_m: float) -> None:
    s, w, n, e = area
    req = DownloadRequest(
        source="gmrt", south=s, west=w, north=n, east=e, cell_m=cell_m, name="GMRT Kiel Bay"
    )
    check(req)
    CACHE.mkdir(exist_ok=True)
    tif = CACHE / f"gmrt-{s}-{w}-{n}-{e}-{cell_m:g}.tif"
    if not tif.exists():
        print(f"GMRT: downloading {url(req)}")
        headers = {"User-Agent": "Logline demo data (github.com, open-source chart plotter)"}
        r = httpx.get(url(req), timeout=httpx.Timeout(30, read=300), headers=headers)
        r.raise_for_status()
        if r.content[:4] not in (b"II*\x00", b"MM\x00*"):
            sys.exit(f"GMRT sent no GeoTIFF: {r.text[:300]}")
        tif.write_bytes(r.content)
    data = tif.read_bytes()
    print(f"GMRT: {len(data) / 1e6:.1f} MB, importing")
    facts, image, mesh = _process(data, "depth", "elevation")
    layer = BathyLayer(
        id="gmrt-kiel-bay",
        name="GMRT Kiel Bay",
        file="download:gmrt",
        imported=isoformat(utc_now()),
        notes="GMRT (Global Multi-Resolution Topography), CC BY 4.0. Not for navigation.",
        **facts,
    )
    grid = read_geotiff(data)
    if grid.epsg != 4326:
        sys.exit(f"expected a latitude/longitude grid from GMRT, got EPSG:{grid.epsg}")
    d, _ = depths(grid, layer.values)
    fc = contours(grid, d, contour_interval(layer))

    out = DATA / "depth"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    (out / f"{layer.id}.png").write_bytes(image)
    write_gz(out / f"{layer.id}.contours.json.gz", compact(fc))
    if mesh:
        (out / f"{layer.id}.mesh.json.gz").write_bytes(
            gzip.compress(gzip.decompress(mesh), 9, mtime=0)
        )

    # the depth readout: every k-th cell, as int16 decimetres (NO_DEPTH: none), rows from
    # the north
    k = max(1, math.ceil(math.sqrt(grid.width * grid.height / GRID_MAX_CELLS)))
    cols, rows = range(0, grid.width, k), range(0, grid.height, k)
    cells = array("h")
    for r in rows:
        base = r * grid.width
        for c in cols:
            v = d[base + c]
            cells.append(NO_DEPTH if math.isnan(v) else max(-32767, min(32767, round(v * 10))))
    if sys.byteorder != "little":
        cells.byteswap()
    write_gz(out / f"{layer.id}.grid.bin.gz", cells.tobytes())
    meta = {
        "width": len(cols),
        "height": len(rows),
        "x0": grid.x0,  # west edge of the first column
        "dx": grid.dx * k,
        "y0": grid.y0,  # north edge of the first row
        "dy": grid.dy * k,  # negative: rows go south
        "scale": 0.1,  # metres per unit
        "nodata": NO_DEPTH,
    }
    layers = [{**layer.model_dump(), "grid": f"{layer.id}.grid.bin.gz", "grid_meta": meta}]
    (out / "layers.json").write_text(json.dumps(layers, indent=1) + "\n")
    print(
        f"GMRT: {grid.width} x {grid.height} cells of {layer.cell_m} m, "
        f"depth {layer.depth_min}…{layer.depth_max} m, readout grid {meta['width']} x "
        f"{meta['height']}"
    )


async def fetch_seamarks(area: tuple[float, float, float, float]) -> None:
    s, w, n, e = area
    sm.check_area(s, w, n, e)
    job: dict[str, Any] = {}
    print("OpenStreetMap: seamarks (Overpass API)")
    marks = sm.parse_overpass(await fetch_overpass(sm.overpass_query(s, w, n, e), job))
    print("OpenStreetMap: shoreline, harbours, fairways (Overpass API)")
    shore = sh.parse_shore(await fetch_overpass(sh.overpass_query(s, w, n, e), job), s, w, n, e)
    with tempfile.TemporaryDirectory() as tmp:  # saved like the server saves an area
        store = sm.SeamarkStore(Path(tmp))
        a = store.save_area(
            sm.SeamarkArea(
                id="kiel-bay",
                name="Kiel Bay (OpenStreetMap)",
                bounds=[[s, w], [n, e]],
                shore=True,
                shore_km=sh.shore_km(shore),
            ),
            marks,
            shore,
        )
    out = DATA / "seamarks"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    write_gz(out / f"{a.id}.json.gz", compact(marks))
    write_gz(out / f"{a.id}.shore.json.gz", compact(shore))
    (out / "areas.json").write_text(json.dumps([a.model_dump()], indent=1) + "\n")
    print(f"OpenStreetMap: {a.count} seamarks, {a.shore_km} km of shoreline")


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--area", type=float, nargs=4, default=KIEL_BAY, metavar=("SOUTH", "WEST", "NORTH", "EAST")
    )
    ap.add_argument("--cell", type=float, default=50.0, help="GMRT cell size, m (finest: 50)")
    ap.add_argument("--only", choices=["depth", "seamarks"], help="download only this")
    a = ap.parse_args()
    area = tuple(a.area)
    if a.only != "seamarks":
        fetch_depth(area, a.cell)  # type: ignore[arg-type]
    if a.only != "depth":
        asyncio.run(fetch_seamarks(area))  # type: ignore[arg-type]
    (DATA / "depth" / "LICENSE.md").write_text(DEPTH_LICENSE)
    (DATA / "seamarks" / "LICENSE.md").write_text(SEAMARKS_LICENSE)


DEPTH_LICENSE = """\
# Depth data: GMRT

`gmrt-kiel-bay.*` are made from a grid of the **Global Multi-Resolution Topography
(GMRT) synthesis**, downloaded from the GMRT GridServer with `demo/fetch_data.py`:
the map image, the depth contours, the 3D mesh and a thinned grid for the depth readout.

Licence: [Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/),
per the [GMRT terms of use](https://www.gmrt.org/about/terms_of_use.php). Changes: resampled,
coloured, contoured, thinned (by Logline's import, `src/logline/core/bathy.py`).

Credit: Global Multi-Resolution Topography (GMRT) synthesis, Lamont-Doherty Earth
Observatory, https://www.gmrt.org. Ryan, W. B. F., S. M. Carbotte, J. Coplan, S. O'Hara,
A. Melkonian, R. Arko, R. A. Weissel, V. Ferrini, A. Goodwillie, F. Nitsche,
J. Bonczkowski, and R. Zemsky (2009), Global Multi-Resolution Topography synthesis,
Geochem. Geophys. Geosyst., 10, Q03014, doi:10.1029/2008GC002332. Data DOI:
10.1594/IEDA/100001. Where GMRT has no ship surveys it uses the GEBCO grid (GEBCO
Compilation Group, public domain with attribution).

**Not for navigation** (GMRT's terms say so too).
"""

SEAMARKS_LICENSE = """\
# Seamarks and shoreline: OpenStreetMap

`kiel-bay.json.gz` (seamarks) and `kiel-bay.shore.json.gz` (shoreline, land, inland
water, piers, fairways, charted depth areas) are extracts of **OpenStreetMap** data,
downloaded through the Overpass API with `demo/fetch_data.py` and converted by
Logline's own code (`src/logline/core/seamarks.py`, `src/logline/core/shore.py`).

© OpenStreetMap contributors. These files are a database derived from OpenStreetMap
and are made available under the
[Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/),
like OpenStreetMap itself (https://www.openstreetmap.org/copyright). Maps drawn from
them credit "© OpenStreetMap contributors" (the demo shows it on the map).

This licence covers these data files only; Logline's code is under the MIT licence.

Crowd-sourced and possibly out of date. **Not for navigation**.
"""


if __name__ == "__main__":
    main()
