import json
import math
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from logline.api import bathy as bathy_api
from logline.api.app import create_app
from logline.config import AppConfig, StorageConfig
from logline.core.depthdownload import (
    MAX_CELLS,
    DownloadRequest,
    check,
    default_name,
    grid_size,
    url,
)
from logline.core.runtime import Runtime
from logline.plugins import Registry
from test_bathy import HDR, make_tiff


def req(source: str, **kw: Any) -> DownloadRequest:
    area = {"south": 54.0, "north": 55.0, "west": 7.0, "east": 8.0, "cell_m": 100.0}
    return DownloadRequest(source=source, **{**area, **kw})


def test_requests_per_source() -> None:
    emo = req("emodnet")  # finer than the source: its own ~115 m
    cols, rows = grid_size(emo)
    assert (cols, rows) == (960, 960)  # 1/16 arc-minute, square in degrees
    q = parse_qs(urlsplit(url(emo)).query)
    assert q["coverageId"] == ["emodnet__mean"] and q["subset"] == [
        "Lat(54.0,55.0)",
        "Long(7.0,8.0)",
    ]
    assert "scalefactor" not in q  # full resolution
    coarse = parse_qs(urlsplit(url(req("emodnet", cell_m=460))).query)
    assert float(coarse["scalefactor"][0]) == pytest.approx(0.25, abs=0.01)

    g = parse_qs(urlsplit(url(req("gmrt", cell_m=200))).query)
    assert g["resolution"] == ["256"] and g["format"] == ["geotiff"]  # ~143 m cells at 54.5° N

    e = parse_qs(urlsplit(url(req("etopo", cell_m=900))).query)
    assert e["bbox"] == ["7.0,54.0,8.0,55.0"] and e["size"] == ["72,123"]
    assert default_name(req("etopo", south=-1.5, west=-126.0)) == (
        "ETOPO 1.50°S to 55.00°N, 126.00°W to 8.00°E"
    )


def test_area_checks() -> None:
    with pytest.raises(ValidationError, match="east must be east of west"):
        req("gmrt", west=179.0, east=-179.0)
    with pytest.raises(ValidationError, match="unknown source"):
        req("gebco")
    with pytest.raises(ValueError, match="Europe only"):
        check(req("emodnet", south=14.0, north=15.0, west=-126.0, east=-125.0))
    with pytest.raises(ValueError, match="too large"):
        check(req("gmrt", south=-60.0, north=60.0, west=-100.0, east=100.0, cell_m=50))
    check(req("etopo", south=-60.0, north=60.0, west=-100.0, east=100.0, cell_m=5000))


def test_download_is_imported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tiff = make_tiff(
        [-4000.0 - i for i in range(100)], 10, 10, epsg=4326, origin=(7.0, 55.0), cell=0.1
    )
    asked: list[str] = []

    def service(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if "gmrt" in str(request.url):
            return httpx.Response(404, text="<html><b>Error 404</b>: Invalid Resolution</html>")
        return httpx.Response(200, content=tiff, headers={"Content-Type": "image/tiff"})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        bathy_api.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(service), **kw),
    )
    rt = Runtime(
        AppConfig(storage=StorageConfig(data_dir=tmp_path)),
        registry=Registry.default(load_entry_points=False),
    )
    body = {"south": 54.0, "north": 55.0, "west": 7.0, "east": 8.0, "cell_m": 450}

    def wait(job_id: str) -> dict[str, Any]:
        for _ in range(100):
            job = next(j for j in client.get("/api/bathy/downloads").json() if j["id"] == job_id)
            if job["state"] not in ("downloading", "importing"):
                return job
            time.sleep(0.05)
        raise AssertionError("download did not finish")

    with TestClient(create_app(rt)) as client:
        sources = client.get("/api/bathy/download/sources").json()["sources"]
        assert [s["id"] for s in sources] == ["emodnet", "gmrt", "etopo"]
        r = client.post("/api/bathy/downloads", json={**body, "source": "etopo"}, headers=HDR)
        assert r.status_code == 202, r.text
        job = wait(r.json()["id"])
        assert job["state"] == "done" and job["received"] == len(tiff), job
        layer = next(x for x in client.get("/api/bathy").json() if x["id"] == job["layer"])
        assert layer["name"].startswith("ETOPO") and layer["file"] == "download:etopo"
        assert layer["depth_max"] == pytest.approx(4099)
        assert "exportImage" in asked[0]
        # stored as levels on disk; the download itself is not kept, no temporary files
        folder = tmp_path / "bathy"
        assert (folder / job["layer"] / "meta.json").exists()
        assert not (folder / f"{job['layer']}.tif").exists()
        assert not [p.name for p in folder.iterdir() if p.name.startswith(".")]

        r = client.post("/api/bathy/downloads", json={**body, "source": "gmrt"}, headers=HDR)
        failed = wait(r.json()["id"])
        assert failed["state"] == "failed" and "Invalid Resolution" in failed["error"]
        assert "<" not in failed["error"]

        outside = {**body, "source": "emodnet", "south": -40.0, "north": -39.0}
        r = client.post("/api/bathy/downloads", json=outside, headers=HDR)
        assert r.status_code == 422 and "Europe only" in r.json()["detail"]
        assert client.delete(f"/api/bathy/downloads/{failed['id']}", headers=HDR).status_code == 204
        assert len(client.get("/api/bathy/downloads").json()) == 1


def _pixels(png: bytes) -> list[tuple[int, int, int, int]]:
    """RGBA pixels of a PNG written by core.bathy.png (filter 0 on every row)."""
    import struct
    import zlib

    width, height = struct.unpack(">II", png[16:24])
    raw = zlib.decompress(png[png.index(b"IDAT") + 4 : png.index(b"IEND") - 8])
    rows = [raw[r * (width * 4 + 1) + 1 : (r + 1) * (width * 4 + 1)] for r in range(height)]
    return [tuple(row[i : i + 4]) for row in rows for i in range(0, len(row), 4)]  # type: ignore[misc]


def test_land_is_transparent(tmp_path: Path) -> None:
    import struct

    from logline.core.bathy import IMAGE_STYLE, prepare
    from logline.core.geotiff import read_geotiff

    # elevation: the west half an island (+20 m), the east half sea (-100 ... -190 m)
    values = [20.0 if c < 5 else -100.0 - 10 * r for r in range(10) for c in range(10)]
    grid = read_geotiff(make_tiff(values, 10, 10, epsg=4326, origin=(7.0, 55.0), cell=0.01))
    facts, png, _ = prepare(grid, "elevation")
    assert facts["color_range"][0] >= 0 and facts["image_style"] == IMAGE_STYLE
    pixels = _pixels(png)
    width = struct.unpack(">I", png[16:20])[0]
    west = [p for i, p in enumerate(pixels) if i % width < width // 3]
    east = [p for i, p in enumerate(pixels) if i % width > width * 2 // 3]
    assert all(p[3] == 0 for p in west)  # the island: left to the shoreline / background
    assert all(p[3] == 255 for p in east) and len({p[:3] for p in east}) > 3  # depth colours
    assert facts["values"] == "elevation"


def test_old_images_get_the_new_colours(tmp_path: Path) -> None:
    from logline.core.bathy import IMAGE_STYLE

    rt = Runtime(
        AppConfig(storage=StorageConfig(data_dir=tmp_path)),
        registry=Registry.default(load_entry_points=False),
    )
    values = [30.0 if c < 4 else -50.0 - r for r in range(10) for c in range(10)]
    tiff = make_tiff(values, 10, 10, epsg=4326, origin=(7.0, 55.0), cell=0.01)
    with TestClient(create_app(rt)) as client:
        r = client.post(
            "/api/bathy?name=Old&kind=depth",
            content=tiff,
            headers={**HDR, "Content-Type": "image/tiff"},
        )
        layer = r.json()
        doc = tmp_path / "settings" / "bathy.json"
        if not doc.exists():
            doc = next(tmp_path.rglob("bathy.json"))
        stored = json.loads(doc.read_text())
        stored["data"][0].update(image_style=1, color_range=[-30.0, 59.0])  # as before
        doc.write_text(json.dumps(stored))
        png = client.get(f"/api/bathy/{layer['id']}.png")
        assert png.status_code == 200
        new = client.get("/api/bathy").json()[0]
        assert new["image_style"] == IMAGE_STYLE and new["color_range"] == [0.0, 59.0]


def test_uploaded_grids_win_over_downloaded(tmp_path: Path) -> None:
    from logline.core.chartdepth import ChartDepth

    folder = tmp_path / "bathy"
    folder.mkdir()
    layers = []
    for lid, depth, cell, file in (
        ("fine-dl", -500.0, 0.001, "download:gmrt"),
        ("coarse-up", -400.0, 0.01, "survey.tif"),
    ):
        n = 20 if cell == 0.01 else 200
        tiff = make_tiff([depth] * n * n, n, n, epsg=4326, origin=(7.0, 55.0), cell=cell)
        (folder / f"{lid}.tif").write_bytes(tiff)
        layers.append({"id": lid, "name": lid, "file": file, "cell_m": cell * 64_000})
    (tmp_path / "bathy.json").write_text(json.dumps({"modified": "", "data": layers}))
    chart = ChartDepth(tmp_path / "bathy.json", folder)
    for _ in range(100):
        if (v := chart.at(54.9, 7.1)) is not None:
            break
        time.sleep(0.05)
    assert v == (400.0, "coarse-up")  # the uploaded one, although the download is finer


def test_large_areas_are_fetched_in_pieces() -> None:
    from logline.core.depthdownload import OVERLAP, PIECE_CELLS, lattice, pieces

    r = DownloadRequest(source="etopo", south=40, north=60, west=-10, east=20, cell_m=450)
    cols, rows = grid_size(r)
    assert PIECE_CELLS < cols * rows <= MAX_CELLS
    parts = pieces(r)
    assert len(parts) == math.ceil(cols / 3976) * math.ceil(rows / 3976)
    covered = [[0] * cols for _ in range(rows)]
    g = lattice(r)
    for p in parts:
        pc, pr = grid_size(p.request)
        assert pc * pr <= PIECE_CELLS  # each request within the limit
        c0, r0, c1, r1 = p.window
        for row in covered[r0:r1]:
            row[c0:c1] = [n + 1 for n in row[c0:c1]]
        # the piece's area holds its cells and OVERLAP more (inside the whole area)
        assert p.request.west <= g.x0 + max(0, c0 - OVERLAP) * g.dx + 1e-9
        assert p.request.north >= g.y0 + max(0, r0 - OVERLAP) * g.dy - 1e-9
    assert all(n == 1 for row in covered for n in row)  # every cell exactly once
    # pieces outside the source's coverage are left out
    europe = DownloadRequest(source="emodnet", south=10, north=40, west=-50, east=-30, cell_m=500)
    assert all(p.request.north > 15 and p.request.west < -36 for p in pieces(europe))
    with pytest.raises(ValueError, match="too large"):
        check(DownloadRequest(source="gmrt", south=0, north=40, west=0, east=40, cell_m=50))


def test_download_in_pieces_is_one_grid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fake ETOPO answering any area (depth from the position), pieces of 2500 cells:
    one layer, every cell from the right piece, no seams."""
    from logline.core import depthdownload

    monkeypatch.setattr(depthdownload, "PIECE_CELLS", 2500)

    def depth(lat: float, lon: float) -> float:
        return 10 + (lat - 54) * 100 + (lon - 10) * 50

    asked: list[str] = []

    def service(request: httpx.Request) -> httpx.Response:
        q = parse_qs(urlsplit(str(request.url)).query)
        w, s, e, n = map(float, q["bbox"][0].split(","))
        cols, rows = map(int, q["size"][0].split(","))
        dx, dy = (e - w) / cols, (n - s) / rows
        vals = [
            -depth(n - (r + 0.5) * dy, w + (c + 0.5) * dx) for r in range(rows) for c in range(cols)
        ]
        asked.append(q["bbox"][0])
        return httpx.Response(
            200, content=make_tiff(vals, cols, rows, epsg=4326, origin=(w, n), cell=dx, cell_y=dy)
        )

    real = httpx.AsyncClient
    monkeypatch.setattr(
        bathy_api.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(service), **kw),
    )
    rt = Runtime(
        AppConfig(storage=StorageConfig(data_dir=tmp_path)),
        registry=Registry.default(load_entry_points=False),
    )
    body = {
        "source": "etopo",
        "south": 54.0,
        "north": 54.3,
        "west": 10.0,
        "east": 10.6,
        "cell_m": 450,
    }
    with TestClient(create_app(rt)) as client:
        r = client.post("/api/bathy/downloads", json=body, headers=HDR)
        assert r.status_code == 202, r.text
        assert r.json()["pieces"] == 9
        for _ in range(200):
            job = client.get("/api/bathy/downloads").json()[0]
            if job["state"] not in ("downloading", "importing"):
                break
            time.sleep(0.05)
        assert job["state"] == "done", job
        assert len(asked) == 9 and job["piece"] == 9
        layers = client.get("/api/bathy").json()
        assert len(layers) == 1 and layers[0]["width"] == 87 and layers[0]["height"] == 74
        assert layers[0]["coverage"] == 1.0  # no cell missed at a seam
        for lat, lon in [(54.05, 10.05), (54.1, 10.2), (54.2, 10.4), (54.29, 10.59)]:
            for _ in range(100):
                got = client.get(f"/api/bathy/depth-at?lat={lat}&lon={lon}").json()["depth"]
                if got is not None:
                    break
                time.sleep(0.05)
            assert got == pytest.approx(depth(lat, lon), abs=3)  # within a cell's change
        folder = tmp_path / "bathy"
        assert not [p.name for p in folder.iterdir() if p.name.startswith(".")]
