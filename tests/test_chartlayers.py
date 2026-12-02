"""Nautical charts as layers (core/chartlayers.py, api/charts.py): MBTiles served as
XYZ tiles, S-57/S-63/KAP recognised as not supported yet."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from logline.api.app import create_app
from logline.config import AppConfig
from logline.core.chartlayers import BUILTIN_PROVIDERS, ChartLibrary
from logline.core.runtime import Runtime
from logline.plugins import Registry

PNG = b"\x89PNG\r\n\x1a\n-tile-"


def make_mbtiles(path: Path, fmt: str = "png") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    db.execute("CREATE TABLE tiles (zoom_level INT, tile_column INT, tile_row INT, tile_data BLOB)")
    meta = {
        "name": "Kieler Förde",
        "format": fmt,
        "bounds": "10.1,54.3,10.4,54.6",
        "minzoom": "10",
        "maxzoom": "12",
    }
    db.executemany("INSERT INTO metadata VALUES (?, ?)", meta.items())
    # z 10, x 541, XYZ y 324 → TMS row 1023 - 324 = 699
    db.execute("INSERT INTO tiles VALUES (10, 541, 699, ?)", (PNG,))
    db.commit()
    db.close()


def test_library_scans_and_serves_mbtiles(tmp_path: Path) -> None:
    make_mbtiles(tmp_path / "baltic" / "kiel.mbtiles")
    make_mbtiles(tmp_path / "vector.mbtiles", fmt="pbf")
    (tmp_path / "enc" / "DE421010.000").parent.mkdir()
    (tmp_path / "enc" / "DE421010.000").write_bytes(b"cell")
    (tmp_path / "s63" / "ENC_ROOT").mkdir(parents=True)
    (tmp_path / "s63" / "PERMIT.TXT").write_text("permit")
    (tmp_path / "s63" / "ENC_ROOT" / "GB100001.000").write_bytes(b"encrypted")
    (tmp_path / "old.kap").write_bytes(b"kap")
    (tmp_path / "notes.txt").write_text("ignored")

    lib = ChartLibrary(tmp_path, BUILTIN_PROVIDERS)
    charts = {c.path: c for c in lib.scan()}
    assert set(charts) == {
        "baltic/kiel.mbtiles",
        "vector.mbtiles",
        "enc/DE421010.000",
        "s63/ENC_ROOT/GB100001.000",
        "old.kap",
    }
    kiel = charts["baltic/kiel.mbtiles"]
    assert (kiel.status, kiel.name, kiel.minzoom, kiel.maxzoom) == ("ready", "Kieler Förde", 10, 12)
    assert kiel.bounds == (10.1, 54.3, 10.4, 54.6) and kiel.id == "baltic-kiel-mbtiles"
    assert charts["vector.mbtiles"].status == "unsupported"
    assert (charts["enc/DE421010.000"].format, charts["enc/DE421010.000"].status) == (
        "s57",
        "unsupported",
    )
    assert charts["s63/ENC_ROOT/GB100001.000"].format == "s63"
    assert charts["old.kap"].format == "kap"

    chart = lib.get(kiel.id)
    assert chart is not None
    assert chart.tile(10, 541, 324) == (PNG, "image/png")
    assert chart.tile(10, 541, 325) is None
    lib.close()


def test_broken_mbtiles_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "broken.mbtiles").write_bytes(b"not sqlite at all, really not")
    [c] = ChartLibrary(tmp_path, BUILTIN_PROVIDERS).scan()
    assert c.status == "error" and "MBTiles" in c.message


@pytest.fixture
def client(sim_config: AppConfig) -> Iterator[TestClient]:
    make_mbtiles(sim_config.storage.data_dir / "charts" / "kiel.mbtiles")
    runtime = Runtime(sim_config, registry=Registry.default(load_entry_points=False))
    with TestClient(create_app(runtime)) as c:
        yield c


def test_charts_api(client: TestClient, sim_config: AppConfig) -> None:
    body = client.get("/api/charts").json()
    assert {f["format"] for f in body["formats"]} == {"mbtiles", "s57", "s63", "kap"}
    [chart] = body["charts"]
    assert chart["status"] == "ready"
    r = client.get(f"/api/charts/{chart['id']}/tiles/10/541/324")
    assert r.status_code == 200 and r.content == PNG and r.headers["content-type"] == "image/png"
    empty = client.get(f"/api/charts/{chart['id']}/tiles/10/0/0")
    assert empty.status_code == 200 and empty.headers["content-type"] == "image/png"
    assert client.get("/api/charts/nope/tiles/1/0/0").status_code == 404

    (sim_config.storage.data_dir / "charts" / "harbour.kap").write_bytes(b"kap")
    found = client.post("/api/charts/rescan").json()
    assert sorted(c["format"] for c in found) == ["kap", "mbtiles"]
