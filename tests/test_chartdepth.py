"""Chart depth from the bathymetry grids (the cursor readout) and the world basemap."""

import json
import time
from pathlib import Path

from logline.core.chartdepth import ChartDepth
from logline.core.geotiff import to_latlon
from test_bathy import make_tiff

ORIGIN = (500_000.0, 6_000_000.0)  # UTM 32N, top-left corner


def grid_dir(tmp_path: Path) -> Path:
    """A 10 x 10 grid of 100 m cells, elevation -1000 - 10 * column (deeper to the east);
    the two bottom-right cells have no data."""
    values = [-1000.0 - 10 * c for r in range(10) for c in range(10)]
    values[-1] = -99999
    values[-2] = -3.4028230607370965e38  # no data the file does not declare
    folder = tmp_path / "bathy"
    folder.mkdir()
    tiff = make_tiff(values, 10, 10, epsg=32632, origin=ORIGIN, cell=100.0)
    (folder / "ridge.tif").write_bytes(tiff)
    layers = [
        {"id": "ridge", "name": "Ridge", "values": "elevation", "cell_m": 100.0},
        {"id": "mosaic", "name": "Mosaic", "kind": "image"},
    ]
    # as api/bathy.py saves it: a settings document around the list
    (tmp_path / "bathy.json").write_text(json.dumps({"modified": "", "data": layers}))
    return folder


def wait_loaded(chart: ChartDepth, lat: float, lon: float) -> tuple[float, str] | None:
    for _ in range(100):
        v = chart.at(lat, lon)
        if v is not None or (not chart._loading and chart._stamp != -1):
            return v
        time.sleep(0.02)
    return chart.at(lat, lon)


def test_chart_depth_at_position(tmp_path: Path) -> None:
    chart = ChartDepth(tmp_path / "bathy.json", grid_dir(tmp_path))
    # centre of cell (col 3, row 2) → 1030 m; halfway to col 4 → 1035 m
    lat, lon = to_latlon(32632, ORIGIN[0] + 350, ORIGIN[1] - 250)
    v = wait_loaded(chart, lat, lon)
    assert v is not None and abs(v[0] - 1030) < 0.01 and v[1] == "Ridge"
    lat, lon = to_latlon(32632, ORIGIN[0] + 400, ORIGIN[1] - 250)
    assert abs(chart.at(lat, lon)[0] - 1035) < 0.01  # type: ignore[index]
    lat, lon = to_latlon(32632, ORIGIN[0] + 960, ORIGIN[1] - 960)
    assert chart.at(lat, lon) is None  # the cells without data
    lat, lon = to_latlon(32632, ORIGIN[0] + 850, ORIGIN[1] - 950)
    assert chart.at(lat, lon) is None
    lat, lon = to_latlon(32632, ORIGIN[0] + 5000, ORIGIN[1] - 250)
    assert chart.at(lat, lon) is None  # off the grid
    assert ChartDepth(tmp_path / "none.json", tmp_path).at(lat, lon) is None


def test_world_basemap_is_served(tmp_path: Path) -> None:
    import gzip

    from logline.api.app import WORLD_BASEMAP

    world = json.loads(gzip.decompress(WORLD_BASEMAP.read_bytes()))
    assert len(world["land"]["features"]) > 1000 and world["borders"]["features"]
    depths = [b["depth"] for b in world["depth"]]  # the depth bands, shallow first
    assert depths == sorted(depths) and depths[0] == 0 and depths[-1] == 10_000
    assert all(b["shape"]["coordinates"] for b in world["depth"])


def test_land_in_the_grid_is_0_m_never_negative() -> None:
    """A harbour a coarse grid takes for land (+4.8 m): no "-4.8 m", but 0 (unknown);
    next to its shore the depth is blended towards 0 (shallower: the safe side)."""
    from array import array

    from logline.core.chartdepth import _Grid

    # 2 x 1 cells of 100 m (geographic: x = lon, y = lat; one cell 0.001°): land, water
    g = _Grid("g", 2, 1, array("f", [-4.8, 6.0]), 10.0, 0.001, 54.001, -0.001, 4326, 100.0)
    assert g.at(54.0005, 10.0005) == 0.0  # the land cell's centre
    assert g.at(54.0005, 10.0015) == 6.0  # the water cell's centre
    assert g.at(54.0005, 10.001) == 3.0  # between them: half of 6, not (6 - 4.8) / 2
