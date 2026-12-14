"""GeoTIFF depth grids (bathymetry) and images (sidescan mosaics, photo mosaics, RGB
maps), read with the standard library only.

Supported: classic TIFF (not BigTIFF), strips or tiles, no compression, Deflate or LZW
(with predictor 1, 2 or 3). Grids: one band, integer or float samples. Images: grey,
grey + alpha, palette, RGB or RGBA with 8 or 16 bits, read already reduced
(``read_image``). Georeference
from ModelPixelScale + ModelTiepoint or a non-rotated ModelTransformation; CRS
WGS 84 geographic (EPSG:4326), UTM on WGS 84 (EPSG:326xx/327xx) or Web Mercator
(EPSG:3857). GDAL's ``GDAL_NODATA`` tag marks empty cells. Anything else raises
``GeoTiffError`` with a hint (e.g. "reproject to UTM or WGS 84 in QGIS").
"""

import math
import re
import struct
import zlib
from array import array
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from itertools import accumulate, repeat
from math import isnan
from operator import and_, eq, getitem, mul, or_, sub
from typing import Any, BinaryIO

# TIFF tags used here
WIDTH, HEIGHT, BITS, COMPRESSION, PHOTOMETRIC, SAMPLES = 256, 257, 258, 259, 262, 277
PLANAR, COLORMAP, EXTRA_SAMPLES = 284, 320, 338
STRIP_OFFSETS, ROWS_PER_STRIP, STRIP_BYTES = 273, 278, 279
PREDICTOR, TILE_W, TILE_H, TILE_OFFSETS, TILE_BYTES, SAMPLE_FORMAT = 317, 322, 323, 324, 325, 339
PIXEL_SCALE, TIEPOINT, TRANSFORM = 33550, 33922, 34264
GEOKEYS, GEO_DOUBLES, GEO_ASCII = 34735, 34736, 34737
GDAL_METADATA, GDAL_NODATA = 42112, 42113

_TYPES = {1: "B", 2: "s", 3: "H", 4: "I", 5: "II", 6: "b", 7: "B", 8: "h", 9: "i", 11: "f", 12: "d"}
_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 11: 4, 12: 8}


class GeoTiffError(ValueError):
    pass


@dataclass
class Grid:
    """``values[row * width + col]``, NaN = no data. Cell (col, row) has its centre at
    ``x = x0 + (col + 0.5) * dx``, ``y = y0 + (row + 0.5) * dy`` in the CRS ``epsg``."""

    width: int
    height: int
    values: array  # type: ignore[type-arg]
    x0: float
    dx: float
    y0: float
    dy: float
    epsg: int
    crs_name: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    def center(self, col: float, row: float) -> tuple[float, float]:
        return self.x0 + (col + 0.5) * self.dx, self.y0 + (row + 0.5) * self.dy

    def to_latlon(self, x: float, y: float) -> tuple[float, float]:
        return to_latlon(self.epsg, x, y)

    def from_latlon(self, lat: float, lon: float) -> tuple[float, float]:
        return from_latlon(self.epsg, lat, lon)

    def cell_size_m(self) -> tuple[float, float]:
        """Cell size in metres (geographic grids: at the grid centre)."""
        if self.epsg == 4326:
            lat = self.y0 + self.height / 2 * self.dy
            return abs(self.dx) * 111_320 * math.cos(math.radians(lat)), abs(self.dy) * 110_574
        return abs(self.dx), abs(self.dy)


# --- reading ------------------------------------------------------------------


def _tags(data: bytes) -> tuple[str, dict[int, Any]]:
    if data[:4] in (b"II\x2b\x00", b"MM\x00\x2b"):
        raise GeoTiffError("BigTIFF is not supported — save as a classic GeoTIFF (< 4 GB)")
    if data[:4] not in (b"II\x2a\x00", b"MM\x00\x2a"):
        raise GeoTiffError("not a TIFF file")
    bo = "<" if data[:2] == b"II" else ">"
    ifd = struct.unpack(bo + "I", data[4:8])[0]
    (count,) = struct.unpack(bo + "H", data[ifd : ifd + 2])
    tags: dict[int, Any] = {}
    for i in range(count):
        entry = data[ifd + 2 + 12 * i : ifd + 14 + 12 * i]
        tag, typ, n = struct.unpack(bo + "HHI", entry[:8])
        if typ not in _TYPES:
            continue
        size = _SIZES[typ] * n
        if size <= 4:
            raw = entry[8:12]
        else:  # data[at:][:size] would copy the rest of the file (an mmap of a large one)
            at = struct.unpack(bo + "I", entry[8:12])[0]
            raw = data[at : at + size]
        if typ == 2:
            tags[tag] = raw[:n].rstrip(b"\0").decode("latin-1")
        elif typ == 5:
            v = struct.unpack(bo + "I" * (2 * n), raw[:size])
            tags[tag] = [v[j] / v[j + 1] if v[j + 1] else 0.0 for j in range(0, len(v), 2)]
        else:
            tags[tag] = list(struct.unpack(bo + _TYPES[typ] * n, raw[:size]))
    return bo, tags


def _lzw(data: bytes) -> bytes:
    """TIFF LZW (MSB first, "early change")."""
    out = bytearray()
    table: list[bytes] = [bytes([i]) for i in range(256)] + [b"", b""]
    bits, pos, nbits = 0, 0, 9
    acc = 0
    prev: bytes | None = None
    total = len(data) * 8
    while pos + nbits <= total:
        while bits < nbits:
            acc = (acc << 8) | data[pos // 8]
            bits += 8
            pos += 8
        bits -= nbits
        code = (acc >> bits) & ((1 << nbits) - 1)
        acc &= (1 << bits) - 1
        if code == 256:  # clear
            table = table[:258]
            nbits, prev = 9, None
            continue
        if code == 257:  # end of information
            break
        if code < len(table):
            entry = table[code]
            if prev is not None:
                table.append(prev + entry[:1])
        elif prev is not None:
            entry = prev + prev[:1]
            table.append(entry)
        else:
            raise GeoTiffError("corrupt LZW data")
        out += entry
        prev = entry
        if len(table) + 1 >= (1 << nbits) and nbits < 12:
            nbits += 1
    return bytes(out)


def _decode(chunk: bytes, compression: int) -> bytes:
    if compression == 1:
        return chunk
    if compression in (8, 32946):
        return zlib.decompress(chunk)
    if compression == 5:
        return _lzw(chunk)
    names = {7: "JPEG", 34887: "LERC", 50000: "ZSTD", 34925: "LZMA", 32773: "PackBits"}
    raise GeoTiffError(
        f"compression {names.get(compression, compression)} is not supported — "
        "save without compression, or with Deflate or LZW"
    )


def _unpredict(
    raw: bytearray, predictor: int, width: int, rows: int, nbytes: int, bo: str
) -> bytes:
    """Undo TIFF predictors 2 (horizontal differencing) and 3 (floating point)."""
    if predictor == 2:
        fmt = {1: "B", 2: "H", 4: "I", 8: "Q"}[nbytes]
        a = array(fmt, raw)
        if (bo == "<") != (struct.pack("=H", 1) == b"\x01\x00"):
            a.byteswap()
        mask = (1 << (8 * nbytes)) - 1
        for r in range(rows):
            base = r * width
            for c in range(1, width):
                a[base + c] = (a[base + c] + a[base + c - 1]) & mask
        if (bo == "<") != (struct.pack("=H", 1) == b"\x01\x00"):
            a.byteswap()
        return a.tobytes()
    if predictor == 3:
        out = bytearray(len(raw))
        row_bytes = width * nbytes
        for r in range(rows):
            row = bytearray(raw[r * row_bytes : (r + 1) * row_bytes])
            for i in range(1, row_bytes):
                row[i] = (row[i] + row[i - 1]) & 0xFF
            # bytes are stored most significant first, per sample "plane"
            for c in range(width):
                sample = bytes(row[k * width + c] for k in range(nbytes))
                out[r * row_bytes + c * nbytes : r * row_bytes + (c + 1) * nbytes] = (
                    sample if bo == ">" else sample[::-1]
                )
        return bytes(out)
    return bytes(raw)


class FileBytes:
    """A file read as bytes, a slice at a time (``data[a:b]``, ``len(data)``): for
    GridReader on a large file without holding it, or mapping it (an mmap's pages count
    as the program's memory once read)."""

    def __init__(self, f: BinaryIO) -> None:
        self.f = f
        f.seek(0, 2)
        self.size = f.tell()

    def __len__(self) -> int:
        return self.size

    def __getitem__(self, key: slice) -> bytes:
        start, stop, _ = key.indices(self.size)
        self.f.seek(start)
        return self.f.read(max(0, stop - start))


class GridReader:
    """A one-band GeoTIFF grid read a block of rows at a time (``blocks()``), so a large
    file needs little memory: ``data`` may be an mmap of the file. ``grid`` is the
    header: size, georeference and CRS, with no values."""

    def __init__(self, data: Any) -> None:
        self.data = data
        bo, t = _tags(data)
        width, height = t[WIDTH][0], t[HEIGHT][0]
        samples = t.get(SAMPLES, [1])[0]
        if samples != 1:
            raise GeoTiffError(
                f"{samples} bands — this looks like a picture (e.g. RGB), not a depth grid; "
                "import it as an image overlay, or export the depth band as a single-band GeoTIFF"
            )
        bits = t.get(BITS, [8])[0]
        fmt_code = t.get(SAMPLE_FORMAT, [1])[0]
        typecode = {
            (3, 32): "f", (3, 64): "d", (1, 8): "B", (2, 8): "b", (1, 16): "H",
            (2, 16): "h", (1, 32): "I", (2, 32): "i",
        }.get((fmt_code, bits))  # fmt: skip
        if typecode is None:
            raise GeoTiffError(f"sample format {fmt_code} with {bits} bits is not supported")
        if TILE_OFFSETS not in t and STRIP_OFFSETS not in t:
            raise GeoTiffError("no image data (neither strips nor tiles)")
        self.bo, self.tags, self.typecode, self.nbytes = bo, t, typecode, bits // 8
        self.compression = t.get(COMPRESSION, [1])[0]
        self.predictor = t.get(PREDICTOR, [1])[0]
        nodata = _float(t.get(GDAL_NODATA))
        if (
            nodata is not None
            and typecode == "f"
            and math.isfinite(nodata)
            and abs(nodata) < 3.5e38
        ):
            # GDAL writes the float64 text of the value; float32 pixels hold it rounded.
            nodata = struct.unpack("f", struct.pack("f", nodata))[0]
        self.nodata = nodata
        x0, dx, y0, dy = _georeference(t)
        epsg, crs_name = _crs(t)
        if t.get(GEOKEYS) and _geokey(t, 1025) == 2:  # PixelIsPoint: tiepoint at a cell centre
            x0 -= dx / 2
            y0 -= dy / 2
        meta = {"compression": self.compression, "sample": f"{typecode}{bits}", "nodata": nodata}
        if GDAL_METADATA in t:
            meta["gdal"] = dict(
                re.findall(r'<Item name="([^"]+)"[^>]*>([^<]*)</Item>', t[GDAL_METADATA])
            )
        self.grid = Grid(width, height, array("f"), x0, dx, y0, dy, epsg, crs_name, meta)

    def _values(self, raw: bytes | bytearray) -> "array[float]":
        """Samples → float32 with NaN for no data."""
        values = array(self.typecode, bytes(raw))
        if (self.bo == "<") != (struct.pack("=H", 1) == b"\x01\x00"):
            values.byteswap()
        nodata = self.nodata
        return array("f", (math.nan if _empty(v, nodata) else float(v) for v in values))

    def blocks(self) -> Iterator[tuple[int, "array[float]"]]:
        """(first row, the values of whole rows from there), top to bottom."""
        t, data, nb = self.tags, self.data, self.nbytes
        width, height = self.grid.width, self.grid.height
        if TILE_OFFSETS in t:
            tw, th = t[TILE_W][0], t[TILE_H][0]
            across = math.ceil(width / tw)
            offsets, sizes = t[TILE_OFFSETS], t[TILE_BYTES]
            for tr in range(math.ceil(height / th)):
                rows = min(th, height - tr * th)
                raw = bytearray(width * rows * nb)
                for tc in range(across):
                    i = tr * across + tc
                    off, n = offsets[i], sizes[i]
                    tile = _unpredict(
                        bytearray(_decode(data[off : off + n], self.compression)),
                        self.predictor, tw, th, nb, self.bo,
                    )  # fmt: skip
                    cols = min(tw, width - tc * tw)
                    for r in range(rows):
                        src = tile[r * tw * nb : (r * tw + cols) * nb]
                        dst = (r * width + tc * tw) * nb
                        raw[dst : dst + len(src)] = src
                yield tr * th, self._values(raw)
        else:
            rps = t.get(ROWS_PER_STRIP, [height])[0]
            for i, (off, n) in enumerate(zip(t[STRIP_OFFSETS], t[STRIP_BYTES], strict=False)):
                rows = min(rps, height - i * rps)
                if rows <= 0:
                    break
                strip = _decode(data[off : off + n], self.compression)
                strip = _unpredict(bytearray(strip), self.predictor, width, rows, nb, self.bo)
                need = rows * width * nb
                if len(strip) < need:
                    raise GeoTiffError("the file ends early (a strip is shorter than its rows)")
                yield i * rps, self._values(strip[:need])


def read_geotiff(data: bytes) -> Grid:
    """The whole grid in memory (small files; large ones: GridReader.blocks())."""
    reader = GridReader(data)
    values = array("f")
    for _, block in reader.blocks():
        values.extend(block)
    return replace(reader.grid, values=values)


@dataclass
class Image:
    """An image reduced to at most ``max_pixels``: RGBA bytes, ``width`` x ``height``,
    with the georeference of the reduced pixels (pixel (c, r) spans x0 + c*dx ...)."""

    width: int
    height: int
    rgba: bytearray
    x0: float
    dx: float
    y0: float
    dy: float
    epsg: int
    crs_name: str
    source_width: int
    source_height: int
    step: int  # every step-th source pixel and row was kept
    kind: str  # "RGB", "grey", ...

    def to_latlon(self, x: float, y: float) -> tuple[float, float]:
        return to_latlon(self.epsg, x, y)


def image_info(data: Any) -> dict[str, Any]:  # bytes, or an mmap of the file
    """Bands and photometric interpretation, to tell an image from a depth grid."""
    _, t = _tags(data)
    return {
        "samples": t.get(SAMPLES, [1])[0],
        "bits": t.get(BITS, [8])[0],
        "photometric": t.get(PHOTOMETRIC, [1])[0],
        "sample_format": t.get(SAMPLE_FORMAT, [1])[0],
    }


_IMAGE_TYPES = {
    (1, 8): "B", (1, 16): "H", (1, 32): "I", (2, 8): "b", (2, 16): "h", (2, 32): "i",
    (3, 32): "f", (3, 64): "d",
}  # fmt: skip


def read_image(data: bytes, max_pixels: int) -> Image:
    """Read an image GeoTIFF, keeping every ``step``-th pixel of every ``step``-th row so
    the result has at most ``max_pixels``. Only the strips/tiles holding kept rows are
    decoded. 8/16-bit unsigned bands are used as they are (16 bit: the high byte); wider,
    signed or float bands are converted to 8 bit (values in 0..255 kept, others stretched).
    Three or more bands are RGB. Transparent: the alpha band, else pixels whose colour
    bands are all the nodata value (``GDAL_NODATA``) or NaN."""
    bo, t = _tags(data)
    width, height = t[WIDTH][0], t[HEIGHT][0]
    spp = t.get(SAMPLES, [1])[0]
    bits_all = t.get(BITS, [8] * spp)
    bits = bits_all[0]
    fmt = t.get(SAMPLE_FORMAT, [1])[0]
    photometric = t.get(PHOTOMETRIC, [1])[0]
    typecode = _IMAGE_TYPES.get((fmt, bits))
    if any(b != bits for b in bits_all) or typecode is None:
        raise GeoTiffError(f"{bits_all} bits per band, sample format {fmt}, is not supported")
    if photometric not in (0, 1, 2, 3):
        names = {5: "CMYK", 6: "YCbCr (JPEG)", 8: "CIELab"}
        raise GeoTiffError(
            f"colour model {names.get(photometric, photometric)} is not supported — "
            "save as RGB or greyscale (e.g. QGIS Export → Save as, or "
            "gdal_translate -co COMPRESS=DEFLATE)"
        )
    if photometric == 2 and spp < 3:
        raise GeoTiffError(f"{spp} bands do not fit an RGB image")
    # GDAL tags multi-band float/32-bit data "grey" (min-is-black): 3+ bands are RGB anyway
    colour = 3 if spp >= 3 and photometric != 3 else 1
    extra = t.get(EXTRA_SAMPLES, [])
    alpha_band = colour if spp > colour else None  # alpha if declared or mask-like (below)
    nb = bits // 8
    fast = fmt == 1 and bits in (8, 16)  # bytes straight from the file
    if photometric == 3 and typecode != "B":
        raise GeoTiffError("palette images need 8-bit indices")
    compression = t.get(COMPRESSION, [1])[0]
    predictor = t.get(PREDICTOR, [1])[0]
    planar = t.get(PLANAR, [1])[0] == 2
    planes = range(spp) if planar else [0]
    cs = 1 if planar else spp
    if predictor not in (1, 2, 3) or (predictor == 2 and fmt != 1):
        raise GeoTiffError(f"predictor {predictor} with sample format {fmt} is not supported")
    if predictor == 3 and (fmt != 3 or cs != 1):
        raise GeoTiffError("floating-point predictor only for one band or separate band planes")

    step = max(1, math.ceil(math.sqrt(width * height / max_pixels)))
    first = (step - 1) // 2  # sample near the middle of each step x step block
    ow, oh = len(range(first, width, step)), len(range(first, height, step))
    wanted = set(range(first, height, step))
    bands = [bytearray() for _ in range(spp)]  # fast path: 8-bit values
    nums: list[array] = [array("d") for _ in range(spp)]  # type: ignore[type-arg]
    swap = (bo == "<") != (struct.pack("=H", 1) == b"\x01\x00")
    mask = (1 << bits) - 1

    def unpredict(seg: bytes, cs: int) -> bytes:
        """Undo the predictor on one row of a strip or tile: horizontal differencing
        (a running sum per band, wrapped to the sample size) or floating point."""
        if predictor == 1:
            return seg
        if predictor == 3:
            return _unpredict(bytearray(seg), 3, len(seg) // nb, 1, nb, bo)
        if nb == 1:
            out = bytearray(seg)
            for b in range(cs):
                out[b::cs] = bytes(map(and_, accumulate(seg[b::cs]), repeat(0xFF)))
            return bytes(out)
        a = array({2: "H", 4: "I"}[nb], seg)
        if swap:
            a.byteswap()
        for b in range(cs):
            a[b::cs] = array(a.typecode, map(and_, accumulate(a[b::cs]), repeat(mask)))
        if swap:
            a.byteswap()
        return a.tobytes()

    def take(row: bytes, cs: int, plane: int) -> None:
        """Every step-th pixel of a full source row with ``cs`` interleaved samples
        (from ``plane`` on), into the bands."""
        if fast:
            hi = 0 if bo == ">" or nb == 1 else 1
            for b in range(cs):
                bands[plane + b] += row[(first * cs + b) * nb + hi :: step * cs * nb][:ow]
            return
        a = array(typecode, row)
        if swap:
            a.byteswap()
        for b in range(cs):
            nums[plane + b].extend(iter(a[first * cs + b :: step * cs][:ow]))  # as float

    row_bytes = width * cs * nb
    if TILE_OFFSETS in t:
        tw, th = t[TILE_W][0], t[TILE_H][0]
        across, down = math.ceil(width / tw), math.ceil(height / th)
        offsets, sizes = t[TILE_OFFSETS], t[TILE_BYTES]
        for plane in planes:
            base = plane * across * down if planar else 0
            for tr in range(down):
                rows = [r for r in range(tr * th, min((tr + 1) * th, height)) if r in wanted]
                if not rows:
                    continue
                tiles = []
                for tc in range(across):
                    i = base + tr * across + tc
                    tile = _decode(data[offsets[i] : offsets[i] + sizes[i]], compression)
                    tiles.append(tile)
                for r in rows:
                    rr = r - tr * th
                    parts = []
                    for tc, tile in enumerate(tiles):
                        cols = min(tw, width - tc * tw)
                        start = rr * tw * cs * nb
                        seg = unpredict(tile[start : start + tw * cs * nb], cs)
                        parts.append(seg[: cols * cs * nb])
                    take(b"".join(parts), cs, plane)
    elif STRIP_OFFSETS in t:
        rps = t.get(ROWS_PER_STRIP, [height])[0]
        offsets, sizes = t[STRIP_OFFSETS], t[STRIP_BYTES]
        per_plane = math.ceil(height / rps)
        for plane in planes:
            base = plane * per_plane if planar else 0
            for i in range(per_plane):
                rows = [r for r in range(i * rps, min((i + 1) * rps, height)) if r in wanted]
                if not rows:
                    continue
                k = base + i
                if compression == 1:  # read just the rows
                    for r in rows:
                        start = offsets[k] + (r - i * rps) * row_bytes
                        take(unpredict(data[start : start + row_bytes], cs), cs, plane)
                    continue
                strip = _decode(data[offsets[k] : offsets[k] + sizes[k]], compression)
                for r in rows:
                    start = (r - i * rps) * row_bytes
                    take(unpredict(strip[start : start + row_bytes], cs), cs, plane)
    else:
        raise GeoTiffError("no image data (neither strips nor tiles)")
    n = ow * oh
    if any(len(b) != n for b in (bands if fast else nums)):
        raise GeoTiffError("image data is shorter than the image size says")

    nodata = _float(str(t.get(GDAL_NODATA, "")).replace(",", "."))
    has_data = None  # 255 where any colour band has a value, 0 where none has
    if not fast:
        has_data = _has_data(nums[:colour], nodata)
        lo, hi = _stretch(nums[:colour], nodata)
        bands = [_to_bytes(v, lo, hi) for v in nums[:colour]]
        if alpha_band is not None:
            a = nums[alpha_band]
            top = max((v for v in a if v == v), default=0.0)  # NaN-safe
            bands.append(_to_bytes(a, 0.0, 1.0 if top <= 1 else 255.0 if top <= 255 else top))
    elif nodata is not None and nodata.is_integer() and 0 <= nodata <= mask:
        nd = int(nodata) >> (8 * (nb - 1))  # compared on the 8 bits kept
        table = bytes(0 if v == nd else 255 for v in range(256))
        flags = 0
        for b in bands[:colour]:
            flags |= int.from_bytes(b.translate(table))
        has_data = bytearray(flags.to_bytes(n))
    if alpha_band is not None:
        declared = bool(extra) and extra[0] in (1, 2)
        values = set(bands[alpha_band][:: max(1, n // 100_000)])
        if not declared and not (values <= {0, 255} or values <= {0, 1} or len(values) <= 1):
            alpha_band = None  # a fourth band that is not a mask (e.g. near infrared)
        elif values <= {0, 1} and not declared:
            bands[alpha_band] = bands[alpha_band].translate(bytes([0, 255] + [255] * 254))

    if photometric == 3:  # palette: 16-bit colour map, 2^bits entries per channel
        cmap = t.get(COLORMAP)
        if not cmap:
            raise GeoTiffError("palette image without a colour map")
        size = len(cmap) // 3
        tables = [bytes(v >> 8 for v in (cmap[c * size : c * size + 256] + [0] * 256)[:256])
                  for c in range(3)]  # fmt: skip
        colours = [bands[0].translate(tab) for tab in tables]
    elif colour == 1:
        grey = bands[0] if photometric != 0 else bands[0].translate(bytes(range(255, -1, -1)))
        colours = [grey, grey, grey]
    else:
        colours = bands[:3]
    alpha = bands[alpha_band] if alpha_band is not None else bytearray(b"\xff") * n
    if has_data is not None:
        alpha = bytearray((int.from_bytes(alpha) & int.from_bytes(has_data)).to_bytes(n))
    rgba = bytearray(4 * n)
    for i, chan in enumerate([*colours, alpha]):
        rgba[i::4] = chan

    x0, dx, y0, dy = _georeference(t)
    epsg, crs_name = _crs(t)
    if t.get(GEOKEYS) and _geokey(t, 1025) == 2:
        x0 -= dx / 2
        y0 -= dy / 2
    kind = {3: "palette"}.get(photometric) or ("RGB" if colour == 3 else "grey")
    kind += " + alpha" if alpha_band is not None else ""
    kind += "" if fast else f", {bits}-bit {['', 'unsigned', 'signed', 'float'][fmt]} → 8 bit"
    # reduced pixel k spans source pixels k*step ... (k+1)*step - 1
    return Image(
        ow, oh, rgba, x0, dx * step, y0, dy * step, epsg, crs_name, width, height, step, kind
    )


def _has_data(bands: "list[array[float]]", nodata: float | None) -> bytearray:
    """255 where any band has a value (not NaN, not ``nodata``), else 0."""
    flags = 0
    for v in bands:
        empty = map(isnan, v)
        if nodata is not None:
            empty = map(or_, empty, map(eq, v, repeat(nodata)))
        flags |= int.from_bytes(bytes(map(getitem, repeat(b"\xff\x00"), empty)))
    return bytearray(flags.to_bytes(len(bands[0])))


def _stretch(bands: "list[array[float]]", nodata: float | None) -> tuple[float, float]:
    """The value range shown as 0..255: 0..1 or 0..255 if all values fit (normalised
    colours, or an 8-bit image stored wider), else the 0.5..99.5 % range of all colour
    bands together (the same for each, so colours keep their balance)."""
    every = max(1, sum(len(v) for v in bands) // 300_000)
    sample = sorted(
        x for v in bands for x in v[::every] if x == x and x != nodata and math.isfinite(x)
    )
    if not sample:
        return 0.0, 255.0
    if sample[0] >= 0 and sample[-1] <= 1:
        return 0.0, 1.0  # normalised colours
    if sample[0] >= 0 and sample[-1] <= 255:
        return 0.0, 255.0
    lo = sample[int(0.005 * (len(sample) - 1))]
    hi = sample[int(0.995 * (len(sample) - 1))]
    return (lo, hi) if hi > lo else (sample[0], max(sample[-1], sample[0] + 1))


def _to_bytes(values: "array[float]", lo: float, hi: float) -> bytearray:
    """Linear lo..hi → 0..255, clamped (NaN → 0). Built from C-level map() calls: fast
    enough for millions of pixels."""
    clamped = map(min, repeat(hi), map(max, repeat(lo), values))  # max(lo, NaN) is lo
    scaled = map(mul, map(sub, clamped, repeat(lo)), repeat(255.0 / (hi - lo)))
    return bytearray(map(round, scaled))


def _float(v: Any) -> float | None:
    try:
        return float(str(v).strip().rstrip("\0")) if v is not None else None
    except ValueError:
        return None


def _empty(v: float, nodata: float | None) -> bool:
    """No data: the nodata value, NaN/inf, or a huge float (e.g. -FLT_MAX, which
    some tools write without declaring it). No real depth comes near 1e30."""
    if isinstance(v, float) and (not math.isfinite(v) or abs(v) >= 1e30):
        return True
    return nodata is not None and v == nodata


def _georeference(t: dict[int, Any]) -> tuple[float, float, float, float]:
    if PIXEL_SCALE in t and TIEPOINT in t:
        sx, sy = t[PIXEL_SCALE][0], t[PIXEL_SCALE][1]
        i, j, _, x, y, _ = t[TIEPOINT][:6]
        return x - i * sx, sx, y + j * sy, -sy
    if TRANSFORM in t:
        m = t[TRANSFORM]
        if abs(m[1]) > 1e-12 or abs(m[4]) > 1e-12:
            raise GeoTiffError("rotated grids are not supported — warp to north-up in QGIS")
        return m[3], m[0], m[7], m[5]
    raise GeoTiffError("no georeference (not a GeoTIFF) — export it from QGIS as GeoTIFF")


def _geokey(t: dict[int, Any], key: int) -> Any:
    gk = t.get(GEOKEYS) or []
    for j in range(4, len(gk), 4):
        k, loc, cnt, off = gk[j : j + 4]
        if k != key:
            continue
        if loc == 0:
            return off
        if loc == GEO_ASCII:
            return str(t.get(GEO_ASCII, ""))[off : off + cnt].rstrip("|")
        if loc == GEO_DOUBLES:
            return t.get(GEO_DOUBLES, [])[off : off + cnt]
    return None


def _crs(t: dict[int, Any]) -> tuple[int, str]:
    projected = _geokey(t, 3072)
    citation = _geokey(t, 1026) or _geokey(t, 3073) or _geokey(t, 2049) or ""
    citation = re.sub(r"^(PCS|GCS) Name = ", "", str(citation)).strip("| ")
    if projected and projected != 32767:
        epsg = int(projected)
    elif _geokey(t, 1024) == 2:  # geographic model
        geog = _geokey(t, 2048)
        if geog not in (4326, 4258, 6326, None, 32767):
            raise GeoTiffError(f"geographic CRS EPSG:{geog} is not supported — use WGS 84")
        epsg = 4326
    else:
        raise GeoTiffError(
            f"unknown CRS ({citation or 'user-defined'}) — reproject to WGS 84 "
            "(EPSG:4326) or WGS 84 / UTM in QGIS"
        )
    if not (epsg in (4326, 3857, 900913) or 32601 <= epsg <= 32660 or 32701 <= epsg <= 32760):
        raise GeoTiffError(
            f"CRS EPSG:{epsg} ({citation}) is not supported — reproject to WGS 84 "
            "(EPSG:4326) or WGS 84 / UTM in QGIS"
        )
    return (3857 if epsg == 900913 else epsg), str(citation)


# --- coordinates ----------------------------------------------------------------

_A = 6378137.0
_F = 1 / 298.257223563
_E2 = _F * (2 - _F)
_EP2 = _E2 / (1 - _E2)
_K0 = 0.9996


def _utm_zone(epsg: int) -> tuple[int, bool]:
    return (epsg - 32600, True) if epsg < 32700 else (epsg - 32700, False)


def to_latlon(epsg: int, x: float, y: float) -> tuple[float, float]:
    if epsg == 4326:
        return y, x
    if epsg == 3857:
        return math.degrees(2 * math.atan(math.exp(y / _A)) - math.pi / 2), math.degrees(x / _A)
    zone, north = _utm_zone(epsg)
    xx, yy = x - 500_000.0, y if north else y - 10_000_000.0
    mu = yy / _K0 / (_A * (1 - _E2 / 4 - 3 * _E2**2 / 64 - 5 * _E2**3 / 256))
    e1 = (1 - math.sqrt(1 - _E2)) / (1 + math.sqrt(1 - _E2))
    p1 = (
        mu
        + (3 * e1 / 2 - 27 * e1**3 / 32) * math.sin(2 * mu)
        + (21 * e1**2 / 16 - 55 * e1**4 / 32) * math.sin(4 * mu)
        + (151 * e1**3 / 96) * math.sin(6 * mu)
        + (1097 * e1**4 / 512) * math.sin(8 * mu)
    )
    c1, t1 = _EP2 * math.cos(p1) ** 2, math.tan(p1) ** 2
    n1 = _A / math.sqrt(1 - _E2 * math.sin(p1) ** 2)
    r1 = _A * (1 - _E2) / (1 - _E2 * math.sin(p1) ** 2) ** 1.5
    d = xx / (n1 * _K0)
    lat = p1 - (n1 * math.tan(p1) / r1) * (
        d**2 / 2
        - (5 + 3 * t1 + 10 * c1 - 4 * c1**2 - 9 * _EP2) * d**4 / 24
        + (61 + 90 * t1 + 298 * c1 + 45 * t1**2 - 252 * _EP2 - 3 * c1**2) * d**6 / 720
    )
    lon = (
        d
        - (1 + 2 * t1 + c1) * d**3 / 6
        + (5 - 2 * c1 + 28 * t1 - 3 * c1**2 + 8 * _EP2 + 24 * t1**2) * d**5 / 120
    ) / math.cos(p1)
    return math.degrees(lat), (zone - 1) * 6 - 177 + math.degrees(lon)


def from_latlon(epsg: int, lat: float, lon: float) -> tuple[float, float]:
    if epsg == 4326:
        return lon, lat
    if epsg == 3857:
        return math.radians(lon) * _A, _A * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    zone, north = _utm_zone(epsg)
    phi, lam = math.radians(lat), math.radians(lon - ((zone - 1) * 6 - 177))
    n = _A / math.sqrt(1 - _E2 * math.sin(phi) ** 2)
    t, c = math.tan(phi) ** 2, _EP2 * math.cos(phi) ** 2
    a = math.cos(phi) * lam
    m = _A * (
        (1 - _E2 / 4 - 3 * _E2**2 / 64 - 5 * _E2**3 / 256) * phi
        - (3 * _E2 / 8 + 3 * _E2**2 / 32 + 45 * _E2**3 / 1024) * math.sin(2 * phi)
        + (15 * _E2**2 / 256 + 45 * _E2**3 / 1024) * math.sin(4 * phi)
        - (35 * _E2**3 / 3072) * math.sin(6 * phi)
    )
    x = 500_000.0 + _K0 * n * (
        a + (1 - t + c) * a**3 / 6 + (5 - 18 * t + t**2 + 72 * c - 58 * _EP2) * a**5 / 120
    )
    y = _K0 * (
        m
        + n
        * math.tan(phi)
        * (
            a**2 / 2
            + (5 - t + 9 * c + 4 * c**2) * a**4 / 24
            + (61 - 58 * t + t**2 + 600 * c - 330 * _EP2) * a**6 / 720
        )
    )
    return x, (y if north else y + 10_000_000.0)
