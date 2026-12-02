"""ESRI Shapefile → GeoJSON (WGS 84) for map overlays (Settings → Map & GIS).

Reads the geometry (.shp), the attributes (.dbf, text encoding from .cpg) and the
coordinate system (.prj). The index files (.shx, .sbn, .sbx) are not needed. Points,
lines, polygons and multipoints, also with Z/M values (dropped). Coordinate systems:
WGS 84 / ETRS89 geographic, UTM on WGS 84 or ETRS89 (ETRS89 is taken as WGS 84: under
1 m apart) and Web Mercator; anything else raises ShapefileError with a hint.
"""

import itertools
import re
import struct
from datetime import date
from typing import Any

from logline.core.geotiff import to_latlon

NULL, POINT, POLYLINE, POLYGON, MULTIPOINT = 0, 1, 3, 5, 8


class ShapefileError(ValueError):
    pass


def read_shapefile(
    shp: bytes, dbf: bytes | None = None, prj: str | None = None, cpg: str | None = None
) -> dict[str, Any]:
    """A GeoJSON FeatureCollection in lon/lat; attributes from the .dbf as properties."""
    epsg = crs_from_prj(prj) if prj and prj.strip() else None
    shapes = _read_shp(shp)
    if epsg is None:  # no .prj: only plain lon/lat is safe to assume
        if any(not (-180 <= x <= 180 and -90 <= y <= 90) for x, y in _all_points(shapes)):
            raise ShapefileError(
                "no .prj file and the coordinates are not longitude/latitude — "
                "add the .prj file or export as WGS 84 (EPSG:4326)"
            )
        epsg = 4326
    records = _read_dbf(dbf, _encoding(cpg)) if dbf else []
    features = []
    for i, geom in enumerate(shapes):
        if geom is None:
            continue
        props = records[i] if i < len(records) else {}
        if props is None:  # deleted in the .dbf
            continue
        features.append({"type": "Feature", "properties": props, "geometry": _project(geom, epsg)})
    return {"type": "FeatureCollection", "features": features}


# --- .shp ------------------------------------------------------------------------

Ring = list[tuple[float, float]]
Geom = dict[str, Any]


def _read_shp(data: bytes) -> list[Geom | None]:
    if len(data) < 100 or struct.unpack(">i", data[:4])[0] != 9994:
        raise ShapefileError("not a shapefile (.shp)")
    end = min(len(data), struct.unpack(">i", data[24:28])[0] * 2)
    out: list[Geom | None] = []
    pos = 100
    while pos + 8 <= end:
        length = struct.unpack(">i", data[pos + 4 : pos + 8])[0] * 2
        rec = data[pos + 8 : pos + 8 + length]
        pos += 8 + length
        if len(rec) < 4:
            break
        out.append(_shape(rec))
    return out


def _shape(rec: bytes) -> Geom | None:
    kind = struct.unpack("<i", rec[:4])[0]
    base = kind % 10  # 11/21 → 1 (Z, M), 13/23 → 3, 15/25 → 5, 18/28 → 8
    if kind == NULL:
        return None
    if base == POINT:
        x, y = struct.unpack("<2d", rec[4:20])
        return {"type": "Point", "coordinates": (x, y)}
    if base == MULTIPOINT:
        n = struct.unpack("<i", rec[36:40])[0]
        pts = list(struct.iter_unpack("<2d", rec[40 : 40 + 16 * n]))
        return {"type": "MultiPoint", "coordinates": pts}
    if base not in (POLYLINE, POLYGON):
        raise ShapefileError(f"shape type {kind} is not supported (MultiPatch?)")
    nparts, npoints = struct.unpack("<2i", rec[36:44])
    parts = [*struct.unpack(f"<{nparts}i", rec[44 : 44 + 4 * nparts]), npoints]
    at = 44 + 4 * nparts
    pts = list(struct.iter_unpack("<2d", rec[at : at + 16 * npoints]))
    rings = [pts[a:b] for a, b in itertools.pairwise(parts) if b > a]
    if base == POLYLINE:
        if len(rings) == 1:
            return {"type": "LineString", "coordinates": rings[0]}
        return {"type": "MultiLineString", "coordinates": rings}
    return _polygons(rings)


def _area2(ring: Ring) -> float:
    """Twice the signed area: < 0 clockwise (a shapefile's outer ring), > 0 a hole."""
    return sum(
        x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1], strict=True)
    )


def _polygons(rings: list[Ring]) -> Geom:
    """Clockwise rings are outer rings, the counter-clockwise ones after them their holes.
    (Files with only counter-clockwise rings: each one is a polygon.)"""
    polys: list[list[Ring]] = []
    any_outer = any(_area2(r) < 0 for r in rings)
    for r in rings:
        if not any_outer or _area2(r) < 0 or not polys:
            polys.append([r])
        else:
            polys[-1].append(r)
    if len(polys) == 1:
        return {"type": "Polygon", "coordinates": polys[0]}
    return {"type": "MultiPolygon", "coordinates": polys}


def _all_points(shapes: list[Geom | None]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []

    def walk(c: Any) -> None:
        if isinstance(c, tuple):
            out.append(c)
        else:
            for x in c:
                walk(x)

    for g in shapes:
        if g is not None:
            walk(g["coordinates"])
    return out


def _project(geom: Geom, epsg: int) -> Geom:
    def conv(c: Any) -> Any:
        if isinstance(c, tuple):
            lat, lon = to_latlon(epsg, c[0], c[1])
            return [round(lon, 8), round(lat, 8)]
        return [conv(x) for x in c]

    return {"type": geom["type"], "coordinates": conv(geom["coordinates"])}


# --- .prj -------------------------------------------------------------------------

_DATUM_OK = re.compile(r"WGS.?(19)?84|ETRS.?(19)?89|GRS.?(19)?80|EUREF", re.I)


def crs_from_prj(wkt: str) -> int:
    """EPSG code (4326, 3857, 326xx/327xx) of a .prj (WKT 1 or 2), or ShapefileError."""
    text = wkt.strip()
    head = text.split("[", 1)[0].upper()
    name = (re.search(r'"([^"]*)"', text) or [None, "?"])[1]
    hint = f"{name}: not supported — reproject to WGS 84 (EPSG:4326) or WGS 84 / UTM in QGIS"
    datum = re.search(r'DATUM\s*\[\s*"([^"]*)"', text, re.I)
    if not datum or not _DATUM_OK.search(datum[1]):
        if "pseudo" in text.lower() or "auxiliary_sphere" in text.lower():
            return 3857
        raise ShapefileError(hint)
    if head in ("GEOGCS", "GEOGCRS", "GEODCRS", "GEOGRAPHICCRS"):
        return 4326
    if head not in ("PROJCS", "PROJCRS", "PROJECTEDCRS"):
        raise ShapefileError(hint)
    low = text.lower()
    if "pseudo" in low or "auxiliary_sphere" in low or "popular visualisation" in low:
        return 3857
    m = re.search(r"UTM[ _]zone[ _](\d{1,2})\s*([NS])?", text, re.I)
    if m:
        zone = int(m[1])
        south = (m[2] or "N").upper() == "S"
    else:
        zone, south = _tm_zone(text)
    if not 1 <= zone <= 60:
        raise ShapefileError(hint)
    return (32700 if south else 32600) + zone


def _tm_zone(text: str) -> tuple[int, bool]:
    """A transverse Mercator with the UTM parameters, by its central meridian."""

    def param(*names: str) -> float | None:
        for n in names:
            m = re.search(rf'"{n}"\s*,\s*(-?[\d.eE+-]+)', text, re.I)
            if m:
                return float(m[1])
        return None

    if "transverse" not in text.lower():
        return 0, False
    cm = param("central_meridian", "Longitude of natural origin")
    k = param("scale_factor", "Scale factor at natural origin")
    fe = param("false_easting")
    fn = param("false_northing") or 0.0
    if cm is None or k is None or abs(k - 0.9996) > 1e-6 or fe != 500_000:
        return 0, False
    zone = (cm + 183) / 6
    return (int(zone) if zone == int(zone) else 0), fn == 10_000_000


# --- .dbf / .cpg ------------------------------------------------------------------


def _encoding(cpg: str | None) -> str:
    name = (cpg or "").strip().lower().replace("-", "").replace("_", "")
    if not name:
        return "utf-8"
    if name.isdigit():  # "1252" → cp1252, "65001" → utf-8
        return "utf-8" if name == "65001" else f"cp{name}"
    known = {"utf8": "utf-8", "latin1": "latin-1", "iso88591": "latin-1", "ansi1252": "cp1252"}
    return known.get(name, (cpg or "").strip())


def _read_dbf(data: bytes, encoding: str) -> list[dict[str, Any] | None]:
    if len(data) < 32:
        raise ShapefileError("the .dbf file is too short")
    nrec, header_len, rec_len = struct.unpack("<IHH", data[4:12])
    fields: list[tuple[str, str, int, int]] = []
    pos = 32
    while pos + 32 <= header_len and data[pos] != 0x0D:
        d = data[pos : pos + 32]
        name = d[:11].split(b"\0", 1)[0].decode("latin-1").strip()
        fields.append((name, chr(d[11]), d[16], d[17]))
        pos += 32
    try:
        b"".decode(encoding)
    except LookupError:
        encoding = "utf-8"
    out: list[dict[str, Any] | None] = []
    for i in range(nrec):
        rec = data[header_len + i * rec_len : header_len + (i + 1) * rec_len]
        if len(rec) < rec_len:
            break
        if rec[:1] == b"*":
            out.append(None)
            continue
        props: dict[str, Any] = {}
        at = 1
        for name, kind, length, decimals in fields:
            props[name] = _dbf_value(rec[at : at + length], kind, decimals, encoding)
            at += length
        out.append(props)
    return out


def _dbf_value(raw: bytes, kind: str, decimals: int, encoding: str) -> Any:
    if kind in "NF":
        s = raw.decode("ascii", "replace").strip().strip("\0")
        if not s or s.startswith("*"):
            return None
        try:
            v = float(s)
        except ValueError:
            return None
        return int(v) if decimals == 0 and v.is_integer() and "." not in s else v
    if kind == "L":
        c = raw[:1].upper()
        return True if c in (b"T", b"Y") else False if c in (b"F", b"N") else None
    if kind == "D":
        s = raw.decode("ascii", "replace").strip()
        try:
            return date(int(s[:4]), int(s[4:6]), int(s[6:8])).isoformat()
        except ValueError:
            return None
    try:
        s = raw.decode(encoding)
    except UnicodeDecodeError:
        s = raw.decode("latin-1")
    return s.rstrip(" \0") or None
