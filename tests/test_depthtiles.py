"""Depth grids as map tiles (core/depthtiles.py, api/bathy.py)."""

import math
import struct
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from logline.api.app import create_app
from logline.config import AppConfig, StorageConfig
from logline.core.bathy import depths, map_image
from logline.core.depthstore import build_from_tif
from logline.core.depthtiles import EMPTY, TileGrid, max_zoom, render, tile_bounds
from logline.core.geotiff import read_geotiff
from logline.core.runtime import Runtime
from logline.plugins import Registry
from test_bathy import HDR, make_tiff


def pixels(png: bytes) -> tuple[int, int, list[tuple[int, ...]]]:
    """Width, height and RGBA pixels of a PNG written by core.bathy.png."""
    width, height = struct.unpack(">II", png[16:24])
    raw = zlib.decompress(png[png.index(b"IDAT") + 4 : png.index(b"IEND") - 8])
    rows = [raw[r * (width * 4 + 1) + 1 : (r + 1) * (width * 4 + 1)] for r in range(height)]
    return width, height, [tuple(row[i : i + 4]) for row in rows for i in range(0, len(row), 4)]


def tile_at(lat: float, lon: float, z: int) -> tuple[int, int]:
    n = 2**z
    return int((lon + 180) / 360 * n), int(
        (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    )


def grid(tmp_path: Path, w: int = 400, h: int = 300) -> TileGrid:
    """10 m deep everywhere (flat: evenly shaded), land in the west tenth, 0.001° cells
    from 10° E, 55° N."""
    vals = [5.0 if c < w // 10 else -10.0 for r in range(h) for c in range(w)]
    (tmp_path / "g.tif").write_bytes(
        make_tiff(vals, w, h, epsg=4326, origin=(10.0, 55.0), cell=0.001)
    )
    return TileGrid.of(build_from_tif(tmp_path / "g.tif", tmp_path / "g"), "elevation")


def test_tile_bounds() -> None:
    assert tile_bounds(0, 0, 0) == pytest.approx((-85.0511, -180, 85.0511, 180), abs=1e-4)
    s, w, n, e = tile_bounds(10, *tile_at(54.85, 10.2, 10))
    assert s < 54.85 < n and w < 10.2 < e


def test_tiles_look_like_the_map_image(tmp_path: Path) -> None:
    g = grid(tmp_path)
    assert max_zoom([g]) == 12  # 64 m cells at 55° N: zoom 11 (44 m pixels), and one past it
    width, height, px = pixels(render([g], 13, *tile_at(54.85, 10.2, 13)))
    assert (width, height) == (256, 256)
    full = read_geotiff((tmp_path / "g.tif").read_bytes())
    image, _ = map_image(full, depths(full, "elevation")[0])
    iw, ih, ref = pixels(image)
    water = {p for p in px if p[3]}
    assert water == {ref[ih // 2 * iw + iw // 2]}  # flat water: the image's colour
    # land is transparent: a tile on the land strip in the west
    _, _, land = pixels(render([g], 14, *tile_at(54.85, 10.01, 14)))
    assert {p[3] for p in land} == {0} or land == pixels(EMPTY)[2]
    assert render([g], 13, *tile_at(40.0, 10.2, 13)) == EMPTY  # far away


def test_tile_api_caches_and_follows_the_settings(tmp_path: Path) -> None:
    rt = Runtime(
        AppConfig(storage=StorageConfig(data_dir=tmp_path)),
        registry=Registry.default(load_entry_points=False),
    )
    vals = [-10.0] * (200 * 150)
    tif = make_tiff(vals, 200, 150, epsg=4326, origin=(10.0, 55.0), cell=0.001)
    with TestClient(create_app(rt)) as client:
        assert client.get("/api/bathy/tiles/10/0/0.png").status_code == 404  # no grid
        r = client.post(
            "/api/bathy?name=A&file=a.tif",
            content=tif,
            headers={**HDR, "Content-Type": "image/tiff"},
        )
        assert r.status_code == 201, r.text
        tiles = client.get("/api/bathy/_merged").json()["tiles"]
        (_, w), (n, e) = tiles["bounds"]
        assert (w, n) == pytest.approx((10.0, 55.0)) and e == pytest.approx(10.2)
        z, (x, y) = 12, tile_at(54.95, 10.1, 12)
        r = client.get(f"/api/bathy/tiles/{z}/{x}/{y}.png?v={tiles['key']}")
        assert (
            r.status_code == 200 and r.content != EMPTY and "max-age" in r.headers["cache-control"]
        )
        cached = tmp_path / "bathy" / "_tiles" / tiles["key"] / str(z) / str(x) / f"{y}.png"
        assert cached.read_bytes() == r.content
        assert client.get("/api/bathy/tiles/12/0/0.png").content == EMPTY  # nothing there
        assert client.get("/api/bathy/tiles/12/5000/0.png").status_code == 404  # no such tile
        # a setting that changes the picture: a new key, the old tiles go
        layer = client.get("/api/bathy").json()[0]
        client.put("/api/bathy/a", json={**layer, "values": "depth"}, headers=HDR)  # not editable
        assert client.get("/api/bathy/_merged").json()["tiles"]["key"] == tiles["key"]
        client.put("/api/bathy/a", json={**layer, "show_map": False}, headers=HDR)
        assert "tiles" not in client.get("/api/bathy/_merged").json()
        client.put("/api/bathy/a", json={**layer, "show_map": True}, headers=HDR)
        r = client.post(
            "/api/bathy?name=B&file=b.tif",
            content=tif,
            headers={**HDR, "Content-Type": "image/tiff"},
        )
        new = client.get("/api/bathy/_merged").json()["tiles"]["key"]
        assert new != tiles["key"]
        assert client.get(f"/api/bathy/tiles/{z}/{x}/{y}.png").status_code == 200
        assert [p.name for p in (tmp_path / "bathy" / "_tiles").iterdir()] == [new]
