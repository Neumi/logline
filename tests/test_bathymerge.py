"""All depth grids merged into one (core/bathymerge.py, api/bathy.py /api/bathy/_merged)."""

import math
import time
from array import array
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from logline.api.app import create_app
from logline.config import AppConfig, StorageConfig
from logline.core.bathymerge import Part, merge
from logline.core.chartdepth import ChartDepth, _Grid
from logline.core.geotiff import Grid
from logline.core.runtime import Runtime
from logline.plugins import Registry
from test_bathy import HDR, make_tiff

CELL = 0.001  # degrees, about 110 x 64 m at 54.5 N


def geo(values: list[float], width: int, height: int, west: float, north: float,
        cell: float = CELL) -> Grid:  # fmt: skip
    return Grid(width, height, array("f", values), west, cell, north, -cell, 4326)


def at(g: Grid, lat: float, lon: float) -> float:
    c, r = math.floor((lon - g.x0) / g.dx), math.floor((lat - g.y0) / g.dy)
    return float(g.values[r * g.width + c])


def test_the_first_grid_wins_and_the_second_fills_the_rest() -> None:
    fine = geo([5.0] * 400, 20, 20, 10.0, 54.52)  # 10.000-10.020 E, 54.500-54.520 N
    coarse = geo([9.0] * 400, 20, 20, 10.0, 54.54, CELL * 2)  # twice the area each way
    m = merge([Part(fine, fine.values), Part(coarse, coarse.values)])
    assert m.epsg == 4326 and m.dy < 0
    assert at(m, 54.51, 10.01) == pytest.approx(5.0)  # inside the fine grid: its depth
    assert at(m, 54.53, 10.03) == pytest.approx(9.0)  # outside it: the coarse one
    edge = at(m, 54.51, 10.0195)  # the fine grid's last cell: blending into the coarse
    assert 5.0 < edge < 9.0


def test_water_in_any_grid_wins_over_land_in_a_finer_one() -> None:
    """A narrow fjord the finer grid has as land (the Schlei in GMRT) stays water."""
    fine = geo([-2.0 if 28 <= c <= 31 else 7.0 for r in range(40) for c in range(40)],
               40, 40, 10.0, 54.54)  # fmt: skip
    coarse = geo([4.0] * 1600, 40, 40, 10.0, 54.54)
    m = merge([Part(fine, fine.values), Part(coarse, coarse.values)])
    assert at(m, 54.52, 10.0295) == pytest.approx(4.0)  # the fjord: the coarse grid's water
    assert at(m, 54.52, 10.0155) == pytest.approx(7.0)  # elsewhere the fine grid
    only_land = geo([-3.0] * 400, 20, 20, 10.0, 54.52)
    m = merge([Part(only_land, only_land.values), Part(only_land, only_land.values)])
    assert at(m, 54.51, 10.01) == pytest.approx(-3.0)  # land where no grid has water


def test_cursor_depth_takes_water_from_any_grid() -> None:
    chart = ChartDepth(Path("/nonexistent/bathy.json"), Path("/nonexistent"))
    chart._checked = time.monotonic() + 1e9  # no reloading in this test
    land = _Grid("Fine", 4, 4, array("f", [-2.0] * 16), 10.0, CELL, 54.504, -CELL, 4326, 64.0)
    water = _Grid("Coarse", 4, 4, array("f", [6.0] * 16), 10.0, CELL, 54.504, -CELL, 4326, 64.0)
    chart._grids = [land, water]
    assert chart.at(54.502, 10.002) == (6.0, "Coarse")
    chart._grids = [land]
    assert chart.at(54.502, 10.002) == (0.0, "Fine")


def test_merged_api(tmp_path: Path) -> None:
    config = AppConfig(storage=StorageConfig(data_dir=tmp_path))
    rt = Runtime(config, registry=Registry.default(load_entry_points=False))

    def tiff(depth: float, west: float, cell: float) -> bytes:
        return make_tiff([-depth] * 400, 20, 20, epsg=4326, origin=(west, 54.52), cell=cell)

    with TestClient(create_app(rt)) as client:
        post = {**HDR, "Content-Type": "image/tiff"}
        r = client.post("/api/bathy?name=A&file=a.tif", content=tiff(5, 10.0, CELL), headers=post)
        assert r.status_code == 201, r.text
        assert client.get("/api/bathy/_merged").json() == {"state": "off"}  # one grid
        r = client.post("/api/bathy?name=B&file=b.tif", content=tiff(9, 10.01, CELL * 2),
                        headers=post)  # fmt: skip
        assert r.status_code == 201, r.text
        for _ in range(300):
            m = client.get("/api/bathy/_merged").json()
            if m["state"] != "building":
                break
            time.sleep(0.02)
        assert m["state"] == "ready", m
        assert m["layers"] == ["a", "b"]  # the finer first
        (_, w), (_, e) = m["bounds"]
        assert w == pytest.approx(10.0, abs=1e-3) and e == pytest.approx(10.05, abs=1e-3)
        image = client.get("/api/bathy/_merged.png")
        assert image.status_code == 200 and image.content.startswith(b"\x89PNG")
        assert client.get("/api/bathy/_merged/contours").json()["type"] == "FeatureCollection"
        key = m["key"]
        b = next(x for x in client.get("/api/bathy").json() if x["id"] == "b")
        assert client.put("/api/bathy/b", json={**b, "show_map": False}, headers=HDR).is_success
        assert client.get("/api/bathy/_merged").json() == {"state": "off"}  # one shown
        assert client.put("/api/bathy/b", json={**b, "show_map": True}, headers=HDR).is_success
        assert client.get("/api/bathy/_merged").json()["key"] == key  # kept on disk
