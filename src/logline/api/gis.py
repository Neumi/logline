"""Map overlays and offline tile sets, mainly from QGIS.

* map overlays: GeoJSON (EPSG:4326) or ESRI shapefiles uploaded in Settings → Map &
  charts (anchorages, marinas, a regatta course, areas to avoid ...), shown on the plotter.
* raster maps: QGIS "Generate XYZ tiles (Directory)" into ``<data_dir>/tiles/``,
  served at ``/tiles/...`` for the map's tile URL (works offline).
"""

import asyncio
import base64
import binascii
import io
import json
import struct
import zipfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, TypeAdapter

from logline.api.deps import AuthorDep, RuntimeDep
from logline.core.bus import TOPIC_SETTINGS
from logline.core.clock import utc_now
from logline.core.runtime import Runtime
from logline.core.shapefile import ShapefileError, read_shapefile
from logline.storage.settings import JsonDocument

router = APIRouter()

GEOJSON = "application/geo+json"


# --- map overlays ----------------------------------------------------------------

MAX_OVERLAY_BYTES = 20 * 1024 * 1024


class MapOverlay(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    name: str = Field(min_length=1, max_length=100)
    color: str = Field(default="#ff4fd8", pattern=r"^#[0-9a-fA-F]{6}$")
    show: bool = True
    features: int = 0
    notes: str = ""


class OverlayUpload(BaseModel):
    overlay: MapOverlay
    geojson: dict[str, Any]


_overlays_adapter = TypeAdapter(list[MapOverlay])


def _overlays(rt: Runtime) -> tuple[JsonDocument[list[MapOverlay]], Path]:
    settings_dir = rt.sources_doc.path.parent
    return JsonDocument(
        settings_dir / "overlays.json", _overlays_adapter
    ), settings_dir / "overlays"


def _load_overlays(rt: Runtime) -> list[MapOverlay]:
    doc, _ = _overlays(rt)
    return doc.load() if doc.exists() else []


def _check_geojson(data: dict[str, Any]) -> int:
    """Validate the bits that matter for the map; returns the number of features."""
    kind = data.get("type")
    if kind == "FeatureCollection":
        features = data.get("features")
        if not isinstance(features, list):
            raise HTTPException(422, "FeatureCollection without a features list")
    elif kind == "Feature":
        features = [data]
    elif kind in (
        "Point",
        "LineString",
        "Polygon",
        "MultiPoint",
        "MultiLineString",
        "MultiPolygon",
    ):
        features = [{"type": "Feature", "geometry": data}]
    else:
        raise HTTPException(422, "not GeoJSON (expected a FeatureCollection)")
    crs = json.dumps(data.get("crs") or {})
    if crs != "{}" and not any(k in crs for k in ("CRS84", "4326")):
        raise HTTPException(
            422, f"the GeoJSON uses another CRS ({crs[:120]}); export it from QGIS as EPSG:4326"
        )

    def coords(c: Any) -> Any:
        if isinstance(c, list) and c and isinstance(c[0], int | float):
            yield c
        elif isinstance(c, list):
            for x in c:
                yield from coords(x)

    for f in features:
        geom = (f or {}).get("geometry") or {}
        for xy in coords(geom.get("coordinates")):
            if not (-180 <= xy[0] <= 180 and -90 <= xy[1] <= 90):
                raise HTTPException(
                    422,
                    "coordinates are not longitude/latitude — export from QGIS with CRS EPSG:4326",
                )
    return len(features)


@router.get("/api/overlays")
async def list_overlays(rt: RuntimeDep) -> list[MapOverlay]:
    return _load_overlays(rt)


@router.get("/api/overlays/{overlay_id}.geojson")
async def overlay_data(rt: RuntimeDep, overlay_id: str) -> FileResponse:
    _, folder = _overlays(rt)
    path = folder / f"{overlay_id}.geojson"
    if not any(o.id == overlay_id for o in _load_overlays(rt)) or not path.exists():
        raise HTTPException(404, "overlay not found")
    return FileResponse(path, media_type=GEOJSON)


@router.post("/api/overlays", status_code=201)
async def upload_overlay(
    request: Request, rt: RuntimeDep, author: AuthorDep, body: OverlayUpload
) -> MapOverlay:
    if int(request.headers.get("content-length") or 0) > MAX_OVERLAY_BYTES:
        raise HTTPException(413, "overlay too large (max 20 MB)")
    return _save_overlay(rt, author, body.overlay, body.geojson)


def _save_overlay(
    rt: Runtime, author: str, overlay: MapOverlay, geojson: dict[str, Any]
) -> MapOverlay:
    overlays = [o for o in _load_overlays(rt) if o.id != overlay.id]
    overlay = overlay.model_copy(update={"features": _check_geojson(geojson)})
    doc, folder = _overlays(rt)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{overlay.id}.tmp"
    tmp.write_text(json.dumps(geojson), "utf-8")
    tmp.replace(folder / f"{overlay.id}.geojson")
    doc.save([*overlays, overlay], author)
    rt.bus.publish(TOPIC_SETTINGS, {"doc": "overlays"})
    return overlay


MAX_SHAPEFILE_BYTES = 80 * 1024 * 1024  # base64 of up to about 60 MB of files
SHAPEFILE_PARTS = {".shp", ".shx", ".dbf", ".prj", ".cpg", ".sbn", ".sbx"}


class ShapefileUpload(BaseModel):
    overlay: MapOverlay
    files: dict[str, str]  # file name → base64: the parts of one shapefile, or a .zip


def _shapefile_parts(files: dict[str, str]) -> dict[str, bytes]:
    """By extension (.shp, .dbf, ...); a .zip is unpacked. One shapefile at a time."""
    raw: dict[str, bytes] = {}
    for name, b64 in files.items():
        try:
            raw[name] = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(422, f"{name}: not base64") from None
    for name in [n for n in raw if n.lower().endswith(".zip")]:
        try:
            with zipfile.ZipFile(io.BytesIO(raw.pop(name))) as z:
                for info in z.infolist():
                    if not info.is_dir() and not Path(info.filename).name.startswith("."):
                        raw[Path(info.filename).name] = z.read(info)
        except zipfile.BadZipFile:
            raise HTTPException(422, f"{name}: not a zip file") from None
    parts: dict[str, bytes] = {}
    stems: set[str] = set()
    for name, data in raw.items():
        ext = Path(name).suffix.lower()
        if ext == ".xml":  # e.g. .shp.xml metadata
            continue
        if ext not in SHAPEFILE_PARTS:
            raise HTTPException(422, f"{name}: not part of a shapefile")
        stems.add(Path(name).stem.split(".")[0].lower())
        parts[ext] = data
    if len(stems) > 1:
        raise HTTPException(422, f"files of several shapefiles ({', '.join(sorted(stems))})")
    if ".shp" not in parts:
        raise HTTPException(422, "the .shp file is missing")
    return parts


@router.post("/api/overlays/shapefile", status_code=201)
async def upload_shapefile(
    request: Request, rt: RuntimeDep, author: AuthorDep, body: ShapefileUpload
) -> MapOverlay:
    """An ESRI shapefile (.shp with .dbf, .prj, .cpg; .shx/.sbn/.sbx are accepted and
    not needed), converted to a GeoJSON overlay in WGS 84 (core.shapefile)."""
    if int(request.headers.get("content-length") or 0) > MAX_SHAPEFILE_BYTES:
        raise HTTPException(413, "shapefile too large (max 60 MB)")
    parts = _shapefile_parts(body.files)

    def text(ext: str) -> str | None:
        return parts[ext].decode("utf-8", "replace") if ext in parts else None

    try:
        geojson = await asyncio.to_thread(
            read_shapefile, parts[".shp"], parts.get(".dbf"), text(".prj"), text(".cpg")
        )
    except (ShapefileError, struct.error) as e:
        raise HTTPException(422, f"shapefile: {e}") from None
    if not geojson["features"]:
        raise HTTPException(422, "the shapefile has no shapes")
    return _save_overlay(rt, author, body.overlay, geojson)


@router.put("/api/overlays/{overlay_id}")
async def update_overlay(
    rt: RuntimeDep, author: AuthorDep, overlay_id: str, body: MapOverlay
) -> MapOverlay:
    overlays = _load_overlays(rt)
    old = next((o for o in overlays if o.id == overlay_id), None)
    if old is None or body.id != overlay_id:
        raise HTTPException(404 if old is None else 422, "overlay not found or id changed")
    new = body.model_copy(update={"features": old.features})
    doc, _ = _overlays(rt)
    doc.save([new if o.id == overlay_id else o for o in overlays], author)
    rt.bus.publish(TOPIC_SETTINGS, {"doc": "overlays"})
    return new


@router.delete("/api/overlays/{overlay_id}", status_code=204)
async def delete_overlay(rt: RuntimeDep, author: AuthorDep, overlay_id: str) -> Response:
    overlays = _load_overlays(rt)
    if not any(o.id == overlay_id for o in overlays):
        raise HTTPException(404, "overlay not found")
    doc, folder = _overlays(rt)
    doc.save([o for o in overlays if o.id != overlay_id], author)
    # keep the data file next to the history, renamed, so a deletion can be undone
    path = folder / f"{overlay_id}.geojson"
    if path.exists():
        path.replace(folder / f"{overlay_id}.deleted-{utc_now():%Y%m%dT%H%M%S}.geojson")
    rt.bus.publish(TOPIC_SETTINGS, {"doc": "overlays"})
    return Response(status_code=204)


MAX_TILE_ZOOM = 24
TILE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def _zoom_dirs(d: Path) -> list[Path]:
    """Children of ``d`` that look like XYZ zoom folders (0..24)."""
    return sorted(
        (
            z
            for z in d.iterdir()
            if z.is_dir() and z.name.isdigit() and int(z.name) <= MAX_TILE_ZOOM
        ),
        key=lambda z: int(z.name),
    )


def _is_tile_set(d: Path) -> bool:
    """``d/<z>/<x>/<y>.<ext>``: a zoom folder holding numeric x folders that hold files.
    (A zoom folder itself fails this: its x folders hold files, not folders.)"""
    for z in _zoom_dirs(d):
        for x in z.iterdir():
            if x.is_dir() and x.name.isdigit():
                return any(f.suffix.lower() in TILE_EXTS for f in x.iterdir())
    return False


def _tile_set(d: Path, name: str, prefix: str) -> dict[str, Any]:
    zooms = [int(z.name) for z in _zoom_dirs(d)]
    sample = next(
        (f for f in (d / str(zooms[0])).rglob("*") if f.suffix.lower() in TILE_EXTS), None
    )
    ext = sample.suffix if sample else ".png"
    return {"name": name, "zooms": [zooms[0], zooms[-1]], "url": f"{prefix}/{{z}}/{{x}}/{{y}}{ext}"}


@router.get("/api/gis/tiles")
async def tile_sets(rt: RuntimeDep) -> dict[str, Any]:
    """XYZ tile folders in ``<data_dir>/tiles`` (e.g. from QGIS), usable as map background:
    ``tiles/<name>/<z>/<x>/<y>.png`` per set, or ``tiles/<z>/<x>/<y>.png`` as one set."""
    root = rt.config.storage.data_dir / "tiles"
    out: list[dict[str, Any]] = []
    if root.exists():
        if _is_tile_set(root):
            out.append(_tile_set(root, "tiles", "/tiles"))
        for d in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.isdigit()):
            if _is_tile_set(d):
                out.append(_tile_set(d, d.name, f"/tiles/{d.name}"))
    return {"dir": str(root.resolve()), "sets": out}
