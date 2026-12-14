import json
import math
import struct
import time
import zlib
from array import array
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from logline.api.app import create_app
from logline.api.bathy import is_image
from logline.config import AppConfig, StorageConfig
from logline.core.bathy import BathyLayer, contours, depths, nice_interval, prepare
from logline.core.geo import to_enu
from logline.core.geotiff import (
    GeoTiffError,
    Image,
    from_latlon,
    image_info,
    read_geotiff,
    read_image,
    to_latlon,
)
from logline.core.runtime import Runtime
from logline.plugins import Registry

HDR = {"X-Logline-User": "test"}

# --- a minimal GeoTIFF writer (little-endian, one band) --------------------------


def _lzw_encode(data: bytes) -> bytes:
    table = {bytes([i]): i for i in range(256)}
    nbits, out, acc, accbits = 9, bytearray(), 0, 0

    def put(code: int) -> None:
        nonlocal acc, accbits
        acc = (acc << nbits) | code
        accbits += nbits
        while accbits >= 8:
            accbits -= 8
            out.append((acc >> accbits) & 0xFF)

    put(256)
    w = b""
    for byte in data:
        wc = w + bytes([byte])
        if wc in table:
            w = wc
            continue
        put(table[w])
        table[wc] = len(table) + 2  # codes 256/257 are clear / end
        next_code = len(table) + 2
        if next_code >= 4094:  # table full: clear and start again (as libtiff)
            put(256)
            table = {bytes([i]): i for i in range(256)}
            nbits = 9
        elif next_code > (1 << nbits) - 1:  # the decoder widens one code earlier
            nbits += 1
        w = bytes([byte])
    if w:
        put(table[w])
    put(257)
    if accbits:
        out.append((acc << (8 - accbits)) & 0xFF)
    return bytes(out)


def _predict_unsigned(raw: bytes, width: int, rows: int, cs: int, typecode: str) -> bytes:
    """Horizontal differencing per band, ``cs`` interleaved unsigned samples."""
    a = array(typecode, raw)
    mod = 2 ** (8 * a.itemsize)
    out = array(typecode, a)
    for i in range(len(a)):
        if (i // cs) % width:
            out[i] = (a[i] - a[i - cs]) % mod
    return out.tobytes()


def _predict(raw: bytes, predictor: int, width: int, rows: int, nbytes: int) -> bytes:
    if predictor == 2:
        fmt = {2: "h", 4: "i"}[nbytes]
        a = array(fmt, raw)
        out = array(fmt, a)
        for r in range(rows):
            for c in range(width - 1, 0, -1):
                i = r * width + c
                out[i] = ((a[i] - a[i - 1] + 2 ** (8 * nbytes - 1)) % 2 ** (8 * nbytes)) - 2 ** (
                    8 * nbytes - 1
                )
        return out.tobytes()
    if predictor == 3:
        res = bytearray()
        rb = width * nbytes
        for r in range(rows):
            row = raw[r * rb : (r + 1) * rb]
            planes = bytearray(
                row[c * nbytes + (nbytes - 1 - k)] for k in range(nbytes) for c in range(width)
            )
            diff = bytearray(planes[:1]) + bytearray(
                (planes[i] - planes[i - 1]) & 0xFF for i in range(1, len(planes))
            )
            res += diff
        return bytes(res)
    return raw


def make_tiff(
    values: list[float],
    width: int,
    height: int,
    *,
    typecode: str = "f",
    compression: int = 1,
    predictor: int = 1,
    tile: int | None = None,
    epsg: int = 32610,
    origin: tuple[float, float] = (189313.65, 1562583.55),
    cell: float = 4.0,
    cell_y: float | None = None,  # rows, when not ``cell`` (degrees: cells not square)
    nodata: str | None = "-99999",
    samples: int = 1,
    photometric: int = 1,
    planar: bool = False,
    extra: list[tuple[int, int, list[float] | bytes]] | None = None,
) -> bytes:
    """``values``: row-major, the bands of a pixel interleaved."""
    nbytes = array(typecode).itemsize
    fmt = 3 if typecode in "fd" else 1 if typecode in "BHI" else 2
    planes = (
        [array(typecode, values[b::samples]).tobytes() for b in range(samples)]
        if planar
        else [array(typecode, values).tobytes()]
    )
    cs = 1 if planar else samples  # samples per pixel in a chunk

    def pack(chunk: bytes, w: int, rows: int) -> bytes:
        if typecode in "BHI" and predictor == 2:
            chunk = _predict_unsigned(chunk, w, rows, cs, typecode)
        else:
            chunk = _predict(chunk, predictor, w, rows, nbytes)
        return {1: chunk, 8: zlib.compress(chunk), 5: _lzw_encode(chunk)}[compression]

    px = cs * nbytes
    chunks: list[bytes] = []
    for raw in planes:
        if tile:
            for tr in range(math.ceil(height / tile)):
                for tc in range(math.ceil(width / tile)):
                    buf = bytearray(tile * tile * px)
                    for r in range(tile):
                        row = tr * tile + r
                        if row >= height:
                            break
                        cols = min(tile, width - tc * tile)
                        start = (row * width + tc * tile) * px
                        src = raw[start : start + cols * px]
                        buf[r * tile * px : r * tile * px + len(src)] = src
                    chunks.append(pack(bytes(buf), tile, tile))
        else:
            chunks += [
                pack(raw[r * width * px : (r + 1) * width * px], width, 1) for r in range(height)
            ]

    geographic = epsg == 4326
    keys = [1, 1, 0, 3, 1024, 0, 1, 2 if geographic else 1, 1025, 0, 1, 1]
    keys += [2048, 0, 1, 4326] if geographic else [3072, 0, 1, epsg]
    entries: list[tuple[int, int, list[float] | bytes]] = [
        (256, 3, [width]),
        (257, 3, [height]),
        (258, 3, [8 * nbytes] * samples),
        (259, 3, [compression]),
        (262, 3, [photometric]),
        (277, 3, [samples]),
        (284, 3, [2 if planar else 1]),
        (317, 3, [predictor]),
        (339, 3, [fmt]),
        (33550, 12, [cell, cell_y or cell, 0.0]),
        (33922, 12, [0.0, 0.0, 0.0, origin[0], origin[1], 0.0]),
        (34735, 3, keys),
    ]
    if nodata is not None:
        entries.append((42113, 2, nodata.encode() + b"\0"))
    entries += extra or []
    data_offsets_tag = (324, 325) if tile else (273, 279)
    if tile:
        entries += [(322, 3, [tile]), (323, 3, [tile])]
    else:
        entries.append((278, 3, [1]))
    # layout: header, chunk data, then values of long entries, then the IFD
    body = bytearray(b"II*\0\0\0\0\0")
    offsets = []
    for c in chunks:
        offsets.append(len(body))
        body += c
    entries += [
        (data_offsets_tag[0], 4, offsets),
        (data_offsets_tag[1], 4, [len(c) for c in chunks]),
    ]
    entries.sort()
    ifd_entries = []
    codes = {3: "H", 4: "I", 12: "d"}
    for tag, typ, val in entries:
        payload = val if isinstance(val, bytes) else struct.pack("<" + codes[typ] * len(val), *val)
        count = len(val)
        if len(payload) <= 4:
            ifd_entries.append(struct.pack("<HHI", tag, typ, count) + payload.ljust(4, b"\0"))
        else:
            off = len(body)
            body += payload + (b"\0" if len(payload) % 2 else b"")
            ifd_entries.append(struct.pack("<HHII", tag, typ, count, off))
    ifd = len(body)
    body += struct.pack("<H", len(ifd_entries)) + b"".join(ifd_entries) + b"\0\0\0\0"
    body[4:8] = struct.pack("<I", ifd)
    return bytes(body)


def _ramp(width: int, height: int) -> list[float]:
    """Seafloor sloping down to the east, with a gap in one corner."""
    out = []
    for r in range(height):
        for c in range(width):
            out.append(-99999.0 if (r < 3 and c < 3) else -4500.0 - c * 0.5 - r * 0.1)
    return out


# --- tests -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"compression": 8, "predictor": 3},
        {"compression": 5},
        {"compression": 8, "tile": 16},
    ],
    ids=["plain", "deflate+float-predictor", "lzw", "deflate-tiles"],
)
def test_reads_float_grids(kwargs: dict[str, int]) -> None:
    w, h = 23, 17
    g = read_geotiff(make_tiff(_ramp(w, h), w, h, **kwargs))
    assert (g.width, g.height, g.epsg) == (w, h, 32610)
    assert math.isnan(g.values[0]) and math.isnan(g.values[2 * w + 2])
    assert g.values[5 * w + 10] == pytest.approx(-4500 - 5.0 - 0.5)
    assert g.center(0, 0) == pytest.approx((189313.65 + 2, 1562583.55 - 2))


def test_lzw_with_long_strips() -> None:
    # One strip with thousands of codes: code widths 9→12 bits and table resets.
    w, h = 300, 40
    vals = [
        -4500.0 - math.sin(c / 7) * 20 - math.cos(r / 3) * 5 - (c * r % 13)
        for r in range(h)
        for c in range(w)
    ]
    tiff = make_tiff(vals, w, h, compression=5, tile=None)
    g = read_geotiff(tiff)
    assert list(g.values) == pytest.approx(list(array("f", vals)))


def test_reads_integer_grid_with_horizontal_predictor() -> None:
    w, h = 9, 4
    vals = [-4500 - c * 3 - r for r in range(h) for c in range(w)]
    g = read_geotiff(make_tiff(vals, w, h, typecode="h", compression=5, predictor=2, nodata=None))
    assert list(g.values) == vals


@pytest.mark.parametrize(
    "nodata",
    ["0.1", None],  # 0.1 is not exact in float32; undeclared: -FLT_MAX filler
    ids=["float64-text-of-float32-value", "undeclared-huge-filler"],
)
def test_float_nodata_cells_are_empty(nodata: str | None) -> None:
    fill = 0.1 if nodata else -3.4028234663852886e38
    vals = [-4100.0, fill, -4120.5, fill]
    g = read_geotiff(make_tiff(vals, 2, 2, nodata=nodata))
    assert [None if math.isnan(v) else v for v in g.values] == [-4100.0, None, -4120.5, None]


def test_utm_and_geographic_coordinates() -> None:
    lat, lon = to_latlon(32610, 189751.65, 1562145.55)
    assert (lat, lon) == pytest.approx((14.113216, -125.873259), abs=1e-6)
    assert from_latlon(32610, lat, lon) == pytest.approx((189751.65, 1562145.55), abs=0.01)
    assert to_latlon(32733, *from_latlon(32733, -20.5, 14.2)) == pytest.approx((-20.5, 14.2))
    g = read_geotiff(make_tiff(_ramp(4, 4), 4, 4, epsg=4326, origin=(-125.88, 14.12), cell=0.001))
    assert g.to_latlon(*g.center(0, 0)) == pytest.approx((14.1195, -125.8795))


def test_unsupported_files_say_what_to_do() -> None:
    with pytest.raises(GeoTiffError, match="not a TIFF"):
        read_geotiff(b"PK\x03\x04 a zip file")
    with pytest.raises(GeoTiffError, match="UTM in QGIS"):
        read_geotiff(make_tiff(_ramp(4, 4), 4, 4, epsg=25832))


def test_prepare_makes_image_and_mesh() -> None:
    w, h = 40, 30
    facts, image, mesh = prepare(read_geotiff(make_tiff(_ramp(w, h), w, h)))
    assert facts["values"] == "elevation"
    assert facts["depth_min"] == pytest.approx(4500.3) and facts["depth_max"] == pytest.approx(
        4522.4
    )
    assert facts["coverage"] == pytest.approx(1 - 9 / (w * h), abs=0.001)
    (s, west), (n, e) = facts["bounds"]
    assert s < n and west < e and (n - s) * 110_574 == pytest.approx(h * 4, rel=0.05)
    assert image[:8] == b"\x89PNG\r\n\x1a\n"
    assert (mesh["cols"], mesh["rows"]) == (w, h)
    assert mesh["depth"][0] is None and mesh["depth"][-1] == pytest.approx(
        4500 + 39 * 0.5 + 29 * 0.1
    )
    # east/north around the grid centre, 4 m apart
    assert mesh["east"][1] - mesh["east"][0] == pytest.approx(4.0, abs=0.1)
    assert mesh["north"][0] - mesh["north"][w] == pytest.approx(4.0, abs=0.1)


@pytest.mark.parametrize(
    ("lo", "hi", "step"), [(4111, 4143, 2), (3951, 4293, 20), (0, 1.5, 0.1), (100, 4000, 200)]
)
def test_nice_interval(lo: float, hi: float, step: float) -> None:
    assert nice_interval(lo, hi) == pytest.approx(step)


def test_contours_of_a_slope_are_one_line_per_level() -> None:
    w, h = 30, 20
    g = read_geotiff(make_tiff([-4000.0 - c for r in range(h) for c in range(w)], w, h))
    fc = contours(g, depths(g)[0], 5)
    assert [f["properties"]["depth"] for f in fc["features"]] == [4005, 4010, 4015, 4020, 4025]
    assert [f["properties"]["index"] for f in fc["features"]] == [False, False, False, False, True]
    for f in fc["features"]:  # straight lines along grid north, one cell (4 m) per metre
        xs = [g.from_latlon(lat, lon)[0] for lon, lat in f["geometry"]["coordinates"]]
        col = f["properties"]["depth"] - 4000
        assert xs == pytest.approx([g.center(col, 0)[0]] * len(xs), abs=0.01)


@pytest.mark.parametrize("sign", [1, -1])  # a hole, a hill (with the depths mirrored)
def test_contours_of_a_hole_are_rings_around_it(sign: int) -> None:
    n, cell = 41, 4.0
    vals = [-4000 - sign * (25 - math.hypot(r - 20, c - 20)) for r in range(n) for c in range(n)]
    vals[0] = -99999.0  # a gap does not break anything
    g = read_geotiff(make_tiff(vals, n, n, cell=cell))
    fc = contours(g, depths(g)[0], 10)
    rings = [f for f in fc["features"] if f["properties"]["depth"] != 4000]  # 4000: corner arcs
    assert [f["properties"]["depth"] for f in rings] == ([4010, 4020] if sign > 0 else [3980, 3990])
    centre = g.to_latlon(*g.center(20, 20))
    for f in rings:
        ring = f["geometry"]["coordinates"]
        assert ring[0] == ring[-1] and len(ring) >= 8  # closed, round (not collapsed)
        radius = 25 - abs(f["properties"]["depth"] - 4000)  # cells
        angles = set()
        for lon, lat in ring:
            e, nn = to_enu(*centre, lat, lon)
            assert math.hypot(e, nn) == pytest.approx(radius * cell, abs=cell)
            angles.add(int((math.degrees(math.atan2(nn, e)) + 180) // 90) % 4)
        assert angles == {0, 1, 2, 3}  # all the way round


def test_import_api(tmp_path: Path) -> None:
    config = AppConfig(storage=StorageConfig(data_dir=tmp_path))
    rt = Runtime(config, registry=Registry.default(load_entry_points=False))
    tiff = make_tiff(_ramp(20, 20), 20, 20, compression=8)
    with TestClient(create_app(rt)) as client:
        r = client.post(
            "/api/bathy?name=Trial%20site&file=site.tif",
            content=tiff,
            headers={**HDR, "Content-Type": "image/tiff"},
        )
        assert r.status_code == 201, r.text
        layer = r.json()
        assert layer["id"] == "trial-site" and layer["file"] == "site.tif"
        assert client.get("/api/bathy").json()[0]["depth_max"] == pytest.approx(4511.4)
        (s, w), (n, e) = layer["bounds"]
        here = {"lat": (s + n) / 2, "lon": (w + e) / 2}
        for _ in range(200):  # the map's cursor readout: the grid is read in the background
            rt.chart_depth._checked = 0.0
            at = client.get("/api/bathy/depth-at", params=here).json()
            if at["depth"] is not None:
                break
            time.sleep(0.02)
        assert 4500 <= at["depth"] <= 4511.4 and at["layer"] == "Trial site" and at["grids"] == 1
        away = client.get("/api/bathy/depth-at", params={"lat": s - 1, "lon": w}).json()
        assert away == {"depth": None, "layer": None, "charted": False, "grids": 1}
        assert client.get("/api/bathy/depth-at", params={"lat": 91, "lon": 0}).status_code == 422
        png = client.get("/api/bathy/trial-site.png")
        assert png.headers["content-type"] == "image/png"
        mesh = client.get("/api/bathy/trial-site/mesh").json()
        assert mesh["cols"] == 20
        r = client.put(
            "/api/bathy/trial-site",
            json={**layer, "show_3d": False, "contours_3d": False, "depth_min": 0},
            headers=HDR,
        )
        assert r.json()["show_3d"] is False and r.json()["depth_min"] == layer["depth_min"]
        assert layer["contours_3d"] is True and r.json()["contours_3d"] is False
        auto = client.get("/api/bathy/trial-site/contours").json()
        assert auto["interval"] == 0.5 and auto["features"]  # depths 4500..4511
        too_fine = client.put(
            "/api/bathy/trial-site", json={**layer, "contour_interval": 0.01}, headers=HDR
        )
        assert too_fine.status_code == 422 and "too small" in too_fine.json()["detail"]
        client.put("/api/bathy/trial-site", json={**layer, "contour_interval": 5}, headers=HDR)
        fc = client.get("/api/bathy/trial-site/contours").json()
        assert fc["interval"] == 5 and {f["properties"]["depth"] for f in fc["features"]} == {
            4505,
            4510,
        }
        bad = client.post("/api/bathy?name=x", content=b"not a tiff", headers=HDR)
        assert bad.status_code == 422 and "not a TIFF" in bad.json()["detail"]
        assert client.delete("/api/bathy/trial-site", headers=HDR).status_code == 204
        assert client.get("/api/bathy").json() == []
        assert list((tmp_path / "bathy").glob("trial-site.deleted-*.tif"))
        assert client.get("/settings/map").status_code == 200


def test_older_layers_get_contours_where_the_image_is_shown() -> None:
    old = {"id": "a", "name": "A", "show_map": False}
    assert BathyLayer.model_validate(old).show_contours is False
    assert BathyLayer.model_validate({**old, "show_map": True}).show_contours is True
    assert BathyLayer.model_validate({**old, "show_contours": True}).show_contours is True


# --- image overlays (sidescan / photo mosaics, RGB charts) -------------------------

IMG_W, IMG_H = 37, 23


def _rgb(c: int, r: int) -> tuple[int, int, int]:
    return (c * 6) % 256, (r * 10) % 256, 100


def _pixels(alpha: bool = False, hole: bool = False) -> list[float]:
    """RGB(A) test picture; ``hole``: the top-left 5x5 pixels are 0,0,0 (no data)."""
    out: list[float] = []
    for r in range(IMG_H):
        for c in range(IMG_W):
            px = (0, 0, 0) if hole and r < 5 and c < 5 else _rgb(c, r)
            out += [*px, 200] if alpha else px
    return out


def _px(img: Image, c: int, r: int) -> tuple[int, ...]:
    i = (r * img.width + c) * 4
    return tuple(img.rgba[i : i + 4])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"compression": 8},
        {"compression": 5, "tile": 16},
        {"compression": 8, "predictor": 2},
        {"compression": 5, "predictor": 2, "tile": 16},
        {"planar": True, "compression": 8, "tile": 16},
        {"planar": True, "predictor": 2},
    ],
)
def test_reads_rgba_images(kwargs: dict[str, Any]) -> None:
    data = make_tiff(_pixels(alpha=True), IMG_W, IMG_H, typecode="B", samples=4,
                     photometric=2, nodata=None, **kwargs)  # fmt: skip
    assert is_image(image_info(data))
    img = read_image(data, 10_000)
    assert (img.width, img.height, img.step, img.kind) == (IMG_W, IMG_H, 1, "RGB + alpha")
    for c, r in ((0, 0), (36, 0), (5, 17), (36, 22)):
        assert _px(img, c, r) == (*_rgb(c, r), 200)


@pytest.mark.parametrize("kwargs", [{}, {"tile": 16, "compression": 5, "predictor": 2}])
def test_large_images_are_reduced_and_nodata_is_transparent(kwargs: dict[str, Any]) -> None:
    data = make_tiff(_pixels(hole=True), IMG_W, IMG_H, typecode="B", samples=3,
                     photometric=2, nodata="0", **kwargs)  # fmt: skip
    img = read_image(data, 100)  # 851 pixels → every 3rd
    assert (img.step, img.width, img.height) == (3, 12, 8)
    assert img.dx == 12.0 and img.dy == -12.0  # 4 m cells
    assert _px(img, 0, 0) == (0, 0, 0, 0)  # source (1, 1): in the hole
    assert _px(img, 2, 1) == (*_rgb(7, 4), 255)  # source (7, 4)
    assert _px(img, 11, 7) == (*_rgb(34, 22), 255)  # source (34, 22)


def test_grey_palette_and_16_bit_images() -> None:
    grey16 = [c * 1000 + r for r in range(IMG_H) for c in range(IMG_W)]
    img = read_image(make_tiff(grey16, IMG_W, IMG_H, typecode="H", nodata=None), 10_000)
    assert img.kind == "grey" and _px(img, 10, 3) == (39, 39, 39, 255)  # 10003 >> 8
    index = [(c + r) % 4 for r in range(IMG_H) for c in range(IMG_W)]
    cmap = [v << 8 for v in [255, 0, 0, 9] + [0] * 252 + [0, 255, 0, 9] + [0] * 252
            + [0, 0, 255, 9] + [0] * 252]  # fmt: skip
    pal = make_tiff(index, IMG_W, IMG_H, typecode="B", photometric=3, nodata=None,
                    extra=[(320, 3, cmap)])  # fmt: skip
    assert is_image(image_info(pal))
    img = read_image(pal, 10_000)
    assert img.kind == "palette"
    assert [_px(img, c, 0) for c in range(4)] == [
        (255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255), (9, 9, 9, 255)
    ]  # fmt: skip


def test_unsupported_images_say_what_to_do() -> None:
    ycbcr = make_tiff(_pixels(), IMG_W, IMG_H, typecode="B", samples=3, photometric=6)
    with pytest.raises(GeoTiffError, match="save as RGB"):
        read_image(ycbcr, 10_000)
    with pytest.raises(GeoTiffError, match="bits per band"):
        read_image(make_tiff([1] * 16, 4, 4, typecode="q"), 10_000)  # 64-bit integers
    assert not is_image(image_info(make_tiff(_ramp(4, 4), 4, 4)))


def test_import_image_overlay(tmp_path: Path) -> None:
    config = AppConfig(storage=StorageConfig(data_dir=tmp_path))
    rt = Runtime(config, registry=Registry.default(load_entry_points=False))
    rgba = make_tiff(_pixels(alpha=True), IMG_W, IMG_H, typecode="B", samples=4,
                     photometric=2, nodata=None, compression=8)  # fmt: skip
    post = {"content": rgba, "headers": {**HDR, "Content-Type": "image/tiff"}}
    with TestClient(create_app(rt)) as client:
        r = client.post("/api/bathy?name=SSS%20mosaic&file=sss.tif", **post)
        assert r.status_code == 201, r.text
        layer = r.json()
        assert layer["kind"] == "image" and layer["image_size"] == [IMG_W, IMG_H]
        assert layer["image_kind"] == "RGB + alpha" and layer["cell_m"] == 4.0
        assert not (layer["show_3d"] or layer["show_contours"] or layer["contours_3d"])
        nw, ne, sw = layer["corners"]
        # UTM zone 10 west of its central meridian: the grid is turned against north
        assert ne[0] > nw[0] and sw[1] > nw[1]
        assert to_enu(nw[0], nw[1], ne[0], ne[1])[0] == pytest.approx(IMG_W * 4, abs=0.5)
        png = client.get(f"/api/bathy/{layer['id']}.png").content
        assert png.startswith(b"\x89PNG") and struct.unpack(">II", png[16:24]) == (IMG_W, IMG_H)
        assert client.get(f"/api/bathy/{layer['id']}/contours").status_code == 404
        assert client.get(f"/api/bathy/{layer['id']}/mesh").status_code == 404
        forced = client.post("/api/bathy?name=x&kind=depth", **post)
        assert forced.status_code == 422 and "image overlay" in forced.json()["detail"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"typecode": "I", "photometric": 1},  # 4 x 32 bit, tagged grey (GDAL)
        {"typecode": "I", "photometric": 2, "tile": 16, "predictor": 2, "compression": 8},
        {"typecode": "f", "photometric": 2, "extra": [(338, 3, [2])]},
        {"typecode": "f", "photometric": 1, "planar": True, "predictor": 3, "compression": 8},
    ],
)
def test_wide_rgba_images_are_read_as_8_bit(kwargs: dict[str, Any]) -> None:
    """E.g. a mosaic exported with four 32-bit bands holding 0..255 and a 0/255 mask."""
    px = [v if i % 4 < 3 else (0 if i < 40 else 255) for i, v in enumerate(_pixels(alpha=True))]
    data = make_tiff(px, IMG_W, IMG_H, samples=4, nodata=None, **kwargs)
    assert is_image(image_info(data))
    img = read_image(data, 10_000)
    assert img.kind.startswith("RGB + alpha") and "→ 8 bit" in img.kind
    assert _px(img, 0, 0) == (*_rgb(0, 0), 0)  # masked
    assert _px(img, 20, 10) == (*_rgb(20, 10), 255)


def test_float_images_are_stretched_and_nan_is_transparent() -> None:
    nan = float("nan")
    px: list[float] = []
    for r in range(IMG_H):
        for c in range(IMG_W):
            px += [nan] * 3 if r < 2 else [1000.0 + c * 10, 1000.0 + r * 10, 1300.0]
    img = read_image(make_tiff(px, IMG_W, IMG_H, samples=3, photometric=2, nodata=None), 10_000)
    assert img.kind == "RGB, 32-bit float → 8 bit"
    assert _px(img, 5, 0)[3] == 0 and _px(img, 5, 5)[3] == 255
    lo, hi = _px(img, 0, 2), _px(img, IMG_W - 1, IMG_H - 1)
    assert lo[0] < 5 and hi[0] > 250 and lo[2] == hi[2]  # stretched together
    # a fourth band that is not a mask (e.g. near infrared) is ignored
    nir = [v for i in range(0, len(px), 3) for v in (*px[i : i + 3], float(i % 97))]
    img = read_image(make_tiff(nir, IMG_W, IMG_H, samples=4, photometric=1, nodata=None), 10_000)
    assert img.kind.startswith("RGB,") and _px(img, 5, 5)[3] == 255


def test_float_rgb_in_0_to_1() -> None:
    px = [v / 255 for v in _pixels()]
    img = read_image(make_tiff(px, IMG_W, IMG_H, samples=3, photometric=2, nodata=None), 10_000)
    assert _px(img, 20, 10) == (*_rgb(20, 10), 255)


def test_layers_with_a_bogus_range_are_read_again(tmp_path: Path) -> None:
    """Imported before FLT_MAX no-data was recognised: fixed from the original file."""
    config = AppConfig(storage=StorageConfig(data_dir=tmp_path))
    rt = Runtime(config, registry=Registry.default(load_entry_points=False))
    tiff = make_tiff(_ramp(20, 20), 20, 20, compression=8)
    with TestClient(create_app(rt)) as client:
        client.post(
            "/api/bathy?name=Old", content=tiff, headers={**HDR, "Content-Type": "image/tiff"}
        )
        doc = tmp_path / "settings" / "bathy.json"
        stored = json.loads(doc.read_text())
        stored["data"][0].update(depth_max=3.4028230607370965e38, show_3d=False)
        doc.write_text(json.dumps(stored))
        before = client.get("/api/bathy").json()[0]
        assert before["depth_max"] > 1e30 and before["show_3d"] is False
        assert client.get("/api/bathy/old/contours").json()["interval"] == 0.5
        again = client.get("/api/bathy").json()[0]
        assert again["depth_max"] == pytest.approx(4511.4) and max(again["color_range"]) < 5000
        assert again["show_3d"] is False and again["name"] == "Old"  # the switches stay


def test_land_is_flat_and_has_no_contours() -> None:
    """Above sea level: transparent (the shoreline or the background shows the land),
    no contour lines."""
    from logline.core.bathy import map_image

    w, h = 30, 20  # elevation: a bumpy hill on the left (land), deepening sea on the right
    vals = [(15 - c) * 3.0 + (r % 3) * 7 if c < 15 else -(c - 14) * 2.0
            for r in range(h) for c in range(w)]  # fmt: skip
    g = read_geotiff(make_tiff(vals, w, h))
    d = depths(g, "elevation")[0]
    fc = contours(g, d, 5)
    assert fc["features"] and min(f["properties"]["depth"] for f in fc["features"]) > 0
    image, _ = map_image(g, d)
    raw = zlib.decompress(image[33:-12][8:])  # IDAT body
    ow, oh = struct.unpack(">II", image[16:24])
    row = 1 + ow * 4
    alpha = [raw[r * row + 4 + c * 4] for r in range(oh) for c in range(ow)]
    assert {alpha[r * ow + c] for r in range(oh) for c in range(ow // 3)} == {0}  # land
    assert {alpha[r * ow + c] for r in range(oh) for c in range(ow - ow // 4, ow)} == {255}


def test_contours_keep_the_imported_values_on_mostly_land_grids(tmp_path: Path) -> None:
    """Elevation grid, mostly land (median above sea level): a new guess would read it as
    depths and draw the hills as water. The layer's ``values`` decide."""
    import gzip

    from logline.api.bathy import _build_contours

    w, h = 30, 20  # land rising to +50 m on 2/3, sea to -18 m on the right third
    vals = [(20 - c) * 2.5 if c < 20 else -(c - 19) * 2.0 for r in range(h) for c in range(w)]
    tif = tmp_path / "grid.tif"
    tif.write_bytes(make_tiff(vals, w, h))
    # an older layer: only its .tif, the stored grid is built from it on first use
    fc = json.loads(gzip.decompress(_build_contours(tmp_path, "grid", 5, "elevation")))
    levels = {f["properties"]["depth"] for f in fc["features"]}
    assert levels and max(levels) <= 20  # under water only: 5, 10, 15 (sea down to 18 m)


def test_one_fixed_colour_scale_for_all_grids() -> None:
    """A depth has the same colour in every grid, whatever the grid's own depth range."""
    from logline.core.bathy import DEPTH_STOPS, depth_colour, map_image

    assert depth_colour(-3) == depth_colour(0) == DEPTH_STOPS[0][1]
    assert depth_colour(5) == DEPTH_STOPS[2][1] and depth_colour(4000) == DEPTH_STOPS[-1][1]

    def pixel(right_depth: float) -> tuple[int, ...]:
        w, h = 30, 20  # flat 10 m on the left, another depth on the right
        vals = [-10.0 if c < 15 else -right_depth for r in range(h) for c in range(w)]
        g = read_geotiff(make_tiff(vals, w, h))
        image, _ = map_image(g, depths(g, "elevation")[0])
        raw = zlib.decompress(image[33:-12][8:])
        ow, oh = struct.unpack(">II", image[16:24])
        i = (oh // 2) * (1 + ow * 4) + 1 + (ow // 6) * 4
        return tuple(raw[i : i + 4])

    assert pixel(3.0) == pixel(150.0)
