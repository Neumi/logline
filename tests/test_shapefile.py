"""Shapefile overlays (core/shapefile.py, POST /api/overlays/shapefile)."""

import base64
import io
import struct
import zipfile
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from logline.api.app import create_app
from logline.config import AppConfig
from logline.core.geotiff import from_latlon
from logline.core.runtime import Runtime
from logline.core.shapefile import ShapefileError, crs_from_prj, read_shapefile
from logline.plugins import Registry

UTM32N_ETRS89 = (
    'PROJCS["ETRS_1989_UTM_Zone_32N",GEOGCS["GCS_ETRS_1989",DATUM["D_ETRS_1989",'
    'SPHEROID["GRS_1980",6378137.0,298.257222101]],PRIMEM["Greenwich",0.0],'
    'UNIT["Degree",0.0174532925199433]],PROJECTION["Transverse_Mercator"],'
    'PARAMETER["False_Easting",500000.0],PARAMETER["False_Northing",0.0],'
    'PARAMETER["Central_Meridian",9.0],PARAMETER["Scale_Factor",0.9996],'
    'PARAMETER["Latitude_Of_Origin",0.0],UNIT["Meter",1.0]]'
)
WGS84 = (
    'GEOGCS["GCS_WGS_1984",DATUM["D_WGS_1984",SPHEROID["WGS_1984",6378137.0,298.257223563]],'
    'PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]]'
)
ED50_UTM = 'PROJCS["ED50 / UTM zone 32N",GEOGCS["ED50",DATUM["European_Datum_1950"]]]'


def shp(shape_type: int, shapes: list[list[list[tuple[float, float]]]]) -> bytes:
    """A minimal .shp: each shape is a list of parts (points for type 1: one part, one point)."""
    records = b""
    for i, parts in enumerate(shapes, 1):
        if shape_type == 1:
            content = struct.pack("<i2d", 1, *parts[0][0])
        else:
            pts = [p for part in parts for p in part]
            starts, n = [], 0
            for part in parts:
                starts.append(n)
                n += len(part)
            content = struct.pack("<i4d2i", shape_type, 0, 0, 0, 0, len(parts), len(pts))
            content += struct.pack(f"<{len(parts)}i", *starts)
            content += b"".join(struct.pack("<2d", *p) for p in pts)
        records += struct.pack(">2i", i, len(content) // 2) + content
    header = struct.pack(">i20xi", 9994, (100 + len(records)) // 2)
    header += struct.pack("<2i4d4d", 1000, shape_type, 0, 0, 0, 0, 0, 0, 0, 0)
    return header + records


def dbf(fields: list[tuple[str, str, int, int]], rows: list[list[str]], enc: str) -> bytes:
    rec_len = 1 + sum(f[2] for f in fields)
    header_len = 32 + 32 * len(fields) + 1
    out = struct.pack("<B3xIHH20x", 3, len(rows), header_len, rec_len)
    for name, kind, length, dec in fields:
        out += name.encode().ljust(11, b"\0") + kind.encode() + b"\0" * 4
        out += bytes([length, dec]) + b"\0" * 14
    out += b"\x0d"
    for i, row in enumerate(rows):
        out += b"*" if i == 2 else b" "  # the third row is deleted
        for (_, _, length, _), v in zip(fields, row, strict=True):
            out += v.encode(enc).ljust(length, b" ")[:length]
    return out + b"\x1a"


def utm(lat: float, lon: float) -> tuple[float, float]:
    return from_latlon(32632, lat, lon)


def test_utm_points_with_attributes() -> None:
    pts = [utm(54.33, 10.15), utm(54.34, 10.16), utm(54.35, 10.17)]
    fields = [("NAME", "C", 20, 0), ("DEPTH", "N", 8, 1), ("N", "N", 4, 0), ("D", "D", 8, 0)]
    rows = [
        ["Förde 1", "  12.5", "   3", "20261110"],
        ["Station B", "", "  4", ""],
        ["gone", "1", "1", ""],
    ]
    gj = read_shapefile(
        shp(1, [[[p]] for p in pts]), dbf(fields, rows, "cp1252"), UTM32N_ETRS89, "1252"
    )
    assert [f["properties"]["NAME"] for f in gj["features"]] == ["Förde 1", "Station B"]
    first = gj["features"][0]
    assert first["properties"] == {"NAME": "Förde 1", "DEPTH": 12.5, "N": 3, "D": "2026-11-10"}
    lon, lat = first["geometry"]["coordinates"]
    assert abs(lat - 54.33) < 1e-6 and abs(lon - 10.15) < 1e-6
    assert gj["features"][1]["properties"]["DEPTH"] is None


def test_polygons_lines_and_crs() -> None:
    outer = [(10.0, 54.0), (10.0, 54.1), (10.1, 54.1), (10.1, 54.0), (10.0, 54.0)]  # clockwise
    hole = [(10.02, 54.02), (10.05, 54.02), (10.05, 54.05), (10.02, 54.05), (10.02, 54.02)]
    other = [(11.0, 54.0), (11.0, 54.1), (11.1, 54.1), (11.0, 54.0)]
    [poly, multi] = read_shapefile(shp(5, [[outer, hole], [outer, hole, other]]), prj=WGS84)[
        "features"
    ]
    assert poly["geometry"]["type"] == "Polygon" and len(poly["geometry"]["coordinates"]) == 2
    assert multi["geometry"]["type"] == "MultiPolygon"
    assert [len(p) for p in multi["geometry"]["coordinates"]] == [2, 1]
    [line] = read_shapefile(shp(3, [[outer[:2], outer[2:]]]))["features"]
    assert line["geometry"]["type"] == "MultiLineString"

    assert crs_from_prj(UTM32N_ETRS89) == 32632
    assert (
        crs_from_prj('PROJCS["WGS 84 / UTM zone 33S",GEOGCS["WGS 84",DATUM["WGS_1984"]]]') == 32733
    )
    with pytest.raises(ShapefileError, match="not supported"):
        crs_from_prj(ED50_UTM)
    with pytest.raises(ShapefileError, match=r"no \.prj"):
        read_shapefile(shp(1, [[[utm(54.3, 10.1)]]]))


@pytest.fixture
def client(sim_config: AppConfig) -> Iterator[TestClient]:
    runtime = Runtime(sim_config, registry=Registry.default(load_entry_points=False))
    with TestClient(create_app(runtime)) as c:
        yield c


def test_upload_files_and_zip(client: TestClient) -> None:
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    point = shp(1, [[[utm(54.33, 10.15)]]])
    files = {
        "stations.shp": b64(point),
        "stations.prj": b64(UTM32N_ETRS89.encode()),
        "stations.shx": b64(b"index, not needed"),
        "stations.sbn": b64(b""),
    }
    overlay = {"id": "stations", "name": "Stations"}
    r = client.post("/api/overlays/shapefile", json={"overlay": overlay, "files": files})
    assert r.status_code == 201 and r.json()["features"] == 1
    gj = client.get("/api/overlays/stations.geojson").json()
    assert abs(gj["features"][0]["geometry"]["coordinates"][1] - 54.33) < 1e-6

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("export/areas.shp", point)
        z.writestr("export/areas.prj", UTM32N_ETRS89)
        z.writestr("__MACOSX/._areas.shp", b"junk")
    body = {
        "overlay": {"id": "areas", "name": "Areas"},
        "files": {"areas.zip": b64(buf.getvalue())},
    }
    assert client.post("/api/overlays/shapefile", json=body).status_code == 201

    bad = {"overlay": overlay, "files": {"a.shp": b64(point), "b.dbf": b64(b"")}}
    assert "several" in client.post("/api/overlays/shapefile", json=bad).json()["detail"]
    ed50 = {"overlay": overlay, "files": {"a.shp": b64(point), "a.prj": b64(ED50_UTM.encode())}}
    assert client.post("/api/overlays/shapefile", json=ed50).status_code == 422
