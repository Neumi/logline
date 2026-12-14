"""Bathymetry layers: GeoTIFF depth grids imported under Settings → Map & charts,
shown on the plotter (colour + hillshade image, depth contours); and
image overlays (sidescan or photo mosaics, RGB charts: GeoTIFFs with colour bands),
shown on the map only.

Files live in ``<data_dir>/bathy/``: the original ``<id>.tif``, the map image
``<id>.png``, the 3D mesh ``<id>.mesh.json.gz`` and the depth contours
``<id>.contours.json.gz`` (built from the TIFF on first use, again when the interval
changes); the list with names and switches is the settings document ``bathy.json``.
"""

import asyncio
import gzip
import hashlib
import itertools
import json
import logging
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import TypeAdapter

from logline.api.deps import AuthorDep, RuntimeDep
from logline.core.bathy import (
    CONTOURS_VERSION,
    IMAGE_STYLE,
    MAX_CONTOUR_SIDE,
    BathyLayer,
    _bounds,
    contours,
    depths,
    nice_interval,
    prepare_image,
    prepare_stored,
    stored_map_image,
    water_range,
)
from logline.core.bathymerge import MERGE_VERSION, Part, merge
from logline.core.bus import TOPIC_SETTINGS
from logline.core.clock import isoformat, utc_now
from logline.core.depthdownload import (
    SOURCES,
    DownloadRequest,
    Mosaic,
    Piece,
    check,
    default_name,
    grid_size,
    lattice,
    pieces,
    url,
)
from logline.core.depthstore import StoredGrid, build, ensure
from logline.core.depthtiles import MAX_ZOOM, TILE_VERSION, TileGrid, max_zoom, render
from logline.core.geotiff import FileBytes, GeoTiffError, GridReader, image_info, read_image
from logline.core.runtime import Runtime
from logline.storage.settings import JsonDocument

router = APIRouter()
log = logging.getLogger(__name__)

MAX_TIFF_BYTES = 4 * 1024**3  # depth grids: classic TIFF's own limit (read a piece at a time)
MAX_IMAGE_BYTES = 200 * 1024 * 1024  # image overlays: read whole
MAX_IMAGE_PIXELS = 16_000_000  # image overlays: about 4000 x 4000 on the map
MAX_CONTOUR_LINES = 300  # levels over the depth range; a tiny interval would make thousands
_contour_locks: dict[str, asyncio.Lock] = {}
_image_locks: dict[str, asyncio.Lock] = {}
_adapter = TypeAdapter(list[BathyLayer])


def _store(rt: Runtime) -> tuple[JsonDocument[list[BathyLayer]], Path]:
    folder = rt.config.storage.data_dir / "bathy"
    return JsonDocument(rt.sources_doc.path.parent / "bathy.json", _adapter), folder


def _layers(rt: Runtime) -> list[BathyLayer]:
    doc, _ = _store(rt)
    return doc.load() if doc.exists() else []


def _layer(rt: Runtime, layer_id: str) -> BathyLayer:
    layer = next((x for x in _layers(rt) if x.id == layer_id), None)
    if layer is None:
        raise HTTPException(404, "bathymetry layer not found")
    return layer


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "bathy"


ImportKind = Literal["auto", "depth", "image"]


def is_image(info: dict[str, Any]) -> bool:
    """Colour bands, a palette, or 8-bit unsigned grey (a sonar mosaic, not depths)."""
    return (
        info["samples"] > 1
        or info["photometric"] in (2, 3)
        or (info["bits"] == 8 and info["sample_format"] == 1)
    )


def _process(
    tif: Path,
    kind: ImportKind,
    values: Literal["elevation", "depth"] | None,
    grid_dir: Path,
) -> tuple[dict[str, Any], bytes, bytes | None]:
    """Facts, map PNG and (depth grids) the gzipped 3D mesh of the GeoTIFF ``tif``. A
    depth grid is written to ``grid_dir`` first (core/depthstore.py), reading the file a
    piece at a time."""
    with open(tif, "rb") as f:
        data = FileBytes(f)
        if kind == "image" or (kind == "auto" and is_image(image_info(data))):
            if len(data) > MAX_IMAGE_BYTES:
                raise ValueError("an image overlay can be at most 200 MB")
            facts, image = prepare_image(read_image(data[:], MAX_IMAGE_PIXELS))
            return facts, image, None
        build(GridReader(data), grid_dir)
    return _describe(grid_dir, values)


def _describe(
    grid_dir: Path, values: Literal["elevation", "depth"] | None
) -> tuple[dict[str, Any], bytes, bytes]:
    """Facts, map PNG and gzipped 3D mesh of a stored grid."""
    facts, image, mesh = prepare_stored(StoredGrid(grid_dir), values)
    return facts, image, gzip.compress(json.dumps(mesh, separators=(",", ":")).encode(), 6)


@router.get("/api/bathy")
async def list_bathy(rt: RuntimeDep) -> list[BathyLayer]:
    return _layers(rt)


@router.get("/api/bathy/depth-at")
async def depth_at(
    rt: RuntimeDep, lat: float = Query(ge=-90, le=90), lon: float = Query(ge=-180, le=180)
) -> dict[str, Any]:
    """Chart depth at a position (the plotter's cursor readout, core/chartdepth.py).
    Where the grids have no water (0, or none): the charted depth of a downloaded area
    (dredged area, harbour basin: core/shore.py), ``charted`` true."""
    hit = rt.chart_depth.at(lat, lon)
    grids = sum(1 for b in _layers(rt) if b.kind == "depth")
    charted = False
    if (hit is None or hit[0] <= 0) and (area := rt.depth_areas.at(lat, lon)):
        hit, charted = area, True
    return {
        "depth": hit[0] if hit else None,
        "layer": hit[1] if hit else None,
        "charted": charted,
        "grids": grids + len(rt.depth_areas),  # 0: the plotter stops asking
    }


# ---------- all depth grids merged into one (core/bathymerge.py) ----------
# The chart shows the depth colours of all grids shown as map tiles (core/depthtiles.py,
# below) and one set of contours over them, so contour lines run on where one grid ends.
# The contours are built in the background when the grids or their settings change;
# until then the chart shows each grid's own. Files: _merged.json (what it was built
# from), _merged.contours.json.gz.
MERGED = "_merged"  # never a layer id (those start with a letter or digit)
MERGED_CONTOUR_SIDE = 1600
_merge: dict[str, Any] = {"task": None, "key": "", "error": ""}


def merge_inputs(layers: list[BathyLayer]) -> list[BathyLayer]:
    """The depth grids shown on the map, most important first (as the chart stacks
    them: uploaded over downloaded, finer over coarser)."""
    shown = [x for x in layers if x.kind == "depth" and x.show_map]
    return sorted(shown, key=lambda x: (x.file.startswith("download:"), x.cell_m))


def merged_interval(layers: list[BathyLayer]) -> float:
    """The finest interval set on one of the grids, else a round one for their depths."""
    chosen = [x.contour_interval for x in layers if x.contour_interval]
    if chosen:
        return min(chosen)
    ranges = [x.color_range or [x.depth_min, x.depth_max] for x in layers]
    return nice_interval(min(r[0] for r in ranges), max(r[1] for r in ranges))


def _merge_key(layers: list[BathyLayer], interval: float) -> str:
    facts = [(x.id, x.imported, x.values) for x in layers]
    versions = (MERGE_VERSION, IMAGE_STYLE, CONTOURS_VERSION, interval)
    return hashlib.sha1(json.dumps([facts, versions]).encode()).hexdigest()[:16]


def _build_merged(folder: Path, layers: list[BathyLayer], interval: float) -> dict[str, Any]:
    cells = MERGED_CONTOUR_SIDE**2  # contours() block-means to this many anyway
    parts = []
    for x in layers:  # each at a level small enough to hold (the result has fewer cells)
        store = ensure(folder, x.id)
        grid = store.to_grid(store.level_for(max_cells=2 * cells))
        parts.append(Part(grid, depths(grid, x.values)[0]))
    grid = merge(parts, cells)
    del parts
    fc = contours(grid, grid.values, interval, MERGED_CONTOUR_SIDE)
    body = gzip.compress(json.dumps(fc, separators=(",", ":")).encode(), 6)
    tmp = folder / f"{MERGED}.contours.json.gz.tmp"
    tmp.write_bytes(body)
    tmp.replace(folder / f"{MERGED}.contours.json.gz")
    (folder / f"{MERGED}.png").unlink(missing_ok=True)  # the merged image before map tiles
    s, w, n, e = _bounds(grid)
    return {
        "bounds": [[round(s, 7), round(w, 7)], [round(n, 7), round(e, 7)]],
        "cell_m": round(grid.cell_size_m()[0], 1),
        "width": grid.width,
        "height": grid.height,
    }


async def _run_merge(rt: Runtime, layers: list[BathyLayer], interval: float, key: str) -> None:
    _, folder = _store(rt)
    try:
        facts = await asyncio.to_thread(_build_merged, folder, layers, interval)
    except (OSError, ValueError) as e:  # GeoTiffError is a ValueError
        log.warning("bathymetry: cannot merge the depth grids: %s", e)
        _merge.update(error=str(e), key=key)
        return
    finally:
        _merge["task"] = None
    meta = {"key": key, "layers": [x.id for x in layers], "interval": interval, **facts}
    tmp = folder / f"{MERGED}.json.tmp"
    tmp.write_text(json.dumps(meta))
    tmp.replace(folder / f"{MERGED}.json")
    _merge.update(error="", key=key)
    log.info("bathymetry: %d depth grids merged, %s m cells", len(layers), facts["cell_m"])
    rt.bus.publish(TOPIC_SETTINGS, {"doc": "bathy"})


def _merged_meta(rt: Runtime) -> dict[str, Any] | None:
    _, folder = _store(rt)
    try:
        meta: dict[str, Any] = json.loads((folder / f"{MERGED}.json").read_text())
    except (OSError, ValueError):
        return None
    return meta


@router.get("/api/bathy/_merged")
async def merged(rt: RuntimeDep) -> dict[str, Any]:
    """The depth grids shown, as one: ``tiles`` (``key``, ``bounds``, ``maxzoom``) for
    the map tiles of their depth colours, absent when no grid is shown; and the merged
    contours' ``state``: "ready" (with ``key``, ``bounds``, ``layers``, ``interval``),
    "building" (started now if needed), "failed" or "off" (fewer than two grids shown:
    each grid's own contours)."""
    layers = merge_inputs(_layers(rt))
    tiles = await _tile_info(rt, layers)
    extra = {"tiles": tiles} if tiles else {}
    if len(layers) < 2:
        return {"state": "off", **extra}
    interval = merged_interval(layers)
    key = _merge_key(layers, interval)
    meta = _merged_meta(rt)
    if meta and meta.get("key") == key:
        return {"state": "ready", **meta, **extra}
    if _merge["task"] is None:
        if _merge["error"] and _merge["key"] == key:
            return {"state": "failed", "error": _merge["error"], **extra}
        _merge["task"] = asyncio.create_task(_run_merge(rt, layers, interval, key))
    return {"state": "building", "layers": [x.id for x in layers], **extra}


# ---------- map tiles of the depth grids shown (core/depthtiles.py) ----------
# Drawn when first asked for, then kept in _tiles/<key>/z/x/y.png until the grids shown
# or their settings change (a new key; the old tiles are deleted then).
TILES = "_tiles"
_tile_grids: dict[str, list[TileGrid]] = {}  # key → the grids to draw (the latest key only)
_tile_turns = asyncio.Semaphore(2)  # tiles drawn at once (pure Python: the rest waits)


def _tile_key(layers: list[BathyLayer]) -> str:
    facts = [(x.id, x.imported, x.values) for x in layers]
    versions = (TILE_VERSION, MERGE_VERSION, IMAGE_STYLE)
    return hashlib.sha1(json.dumps([facts, versions]).encode()).hexdigest()[:16]


def _open_tile_grids(folder: Path, layers: list[BathyLayer]) -> list[TileGrid]:
    grids = []
    for x in layers:
        try:
            grids.append(TileGrid.of(ensure(folder, x.id), x.values))
        except (OSError, ValueError) as e:  # one bad grid must not stop the rest
            log.warning("bathymetry %s: not drawn on the map: %s", x.id, e)
    return grids


async def _tile_grids_for(rt: Runtime, layers: list[BathyLayer]) -> tuple[str, list[TileGrid]]:
    key = _tile_key(layers)
    if key not in _tile_grids:
        _, folder = _store(rt)
        grids = await asyncio.to_thread(_open_tile_grids, folder, layers)
        _tile_grids.clear()
        _tile_grids[key] = grids
    return key, _tile_grids[key]


async def _tile_info(rt: Runtime, layers: list[BathyLayer]) -> dict[str, Any] | None:
    if not layers:
        return None
    key, grids = await _tile_grids_for(rt, layers)
    if not grids:
        return None
    s = min(g.outline[0] for g in grids)
    w = min(g.outline[1] for g in grids)
    n = max(g.outline[2] for g in grids)
    e = max(g.outline[3] for g in grids)
    return {"key": key, "bounds": [[s, w], [n, e]], "maxzoom": max_zoom(grids)}


def _draw_tile(folder: Path, key: str, grids: list[TileGrid], z: int, x: int, y: int) -> bytes:
    path = folder / TILES / key / str(z) / str(x) / f"{y}.png"
    if path.exists():
        return path.read_bytes()
    body = render(grids, z, x, y)
    if not path.parent.exists():
        for old in (folder / TILES).glob("*"):  # tiles of grids no longer shown like this
            if old.name != key:
                shutil.rmtree(old, ignore_errors=True)
        path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{y}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_bytes(body)
    tmp.replace(path)
    return body


@router.get("/api/bathy/tiles/{z}/{x}/{y}.png")
async def depth_tile(rt: RuntimeDep, z: int, x: int, y: int) -> Response:
    """A map tile of the depth grids shown (transparent where none has water). Cached
    by the browser too: the map asks with ``?v=<key>``, a new key when anything changes."""
    if not (0 <= z <= MAX_ZOOM and 0 <= x < 2**z and 0 <= y < 2**z):
        raise HTTPException(404, "no such tile")
    layers = merge_inputs(_layers(rt))
    if not layers:
        raise HTTPException(404, "no depth grid is shown")
    key, grids = await _tile_grids_for(rt, layers)
    _, folder = _store(rt)
    async with _tile_turns:
        body = await asyncio.to_thread(_draw_tile, folder, key, grids, z, x, y)
    return Response(
        body, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"}
    )


@router.get("/api/bathy/_merged/contours")
async def merged_contours(rt: RuntimeDep) -> Response:
    _, folder = _store(rt)
    path = folder / f"{MERGED}.contours.json.gz"
    if not path.exists():
        raise HTTPException(404, "the depth grids are not merged yet")
    return Response(
        path.read_bytes(),
        media_type="application/json",
        headers={"Content-Encoding": "gzip", "Cache-Control": "no-cache"},
    )


@router.post("/api/bathy", status_code=201)
async def import_bathy(
    request: Request,
    rt: RuntimeDep,
    author: AuthorDep,
    name: str = Query(min_length=1, max_length=100),
    file: str = Query(default="", max_length=255),
    kind: ImportKind = "auto",
) -> BathyLayer:
    """Body: the GeoTIFF file itself (``Content-Type: image/tiff``). ``kind`` auto: colour
    bands, a palette or 8-bit grey make an image overlay, anything else a depth grid.
    The file goes to disk as it arrives, never whole into memory."""
    _, folder = _store(rt)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".upload-{uuid.uuid4().hex}.tif"
    try:
        size = 0
        f = await asyncio.to_thread(open, tmp, "wb")
        try:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_TIFF_BYTES:
                    raise HTTPException(413, "file too large (max 4 GB)")
                await asyncio.to_thread(f.write, chunk)
        finally:
            f.close()
        return await _save_layer(rt, author, tmp, name, file, kind)
    except (GeoTiffError, ValueError) as e:
        raise HTTPException(422, f"{file or 'file'}: {e}") from None
    finally:
        tmp.unlink(missing_ok=True)


async def _save_layer(
    rt: Runtime,
    author: str,
    tif: Path | None,
    name: str,
    file: str,
    kind: ImportKind,
    values: Literal["elevation", "depth"] | None = None,
    keep_original: bool = True,
    built: Path | None = None,
) -> BathyLayer:
    """A new layer from the GeoTIFF ``tif`` (a file in the bathy folder, moved to
    ``<id>.tif`` when ``keep_original``): the stored grid, map image, 3D mesh, entry in
    bathy.json. Or, ``tif`` None, from the stored grid ``built`` (a depth grid put
    together from pieces). Raises GeoTiffError / ValueError for a file it cannot read."""
    _, folder = _store(rt)
    building = built or folder / f".import-{uuid.uuid4().hex}"
    try:
        return await _add_layer(rt, author, tif, name, file, kind, values, keep_original, building)
    finally:
        shutil.rmtree(building, ignore_errors=True)


async def _add_layer(
    rt: Runtime,
    author: str,
    tif: Path | None,
    name: str,
    file: str,
    kind: ImportKind,
    values: Literal["elevation", "depth"] | None,
    keep_original: bool,
    building: Path,
) -> BathyLayer:
    mesh: bytes | None
    if tif is None:
        facts, image, mesh = await asyncio.to_thread(_describe, building, values)
    else:
        facts, image, mesh = await asyncio.to_thread(_process, tif, kind, values, building)
    layers = _layers(rt)
    taken = {x.id for x in layers}
    base = _slug(name)
    layer_id, n = base, 2
    while layer_id in taken:
        layer_id, n = f"{base}-{n}", n + 1
    layer = BathyLayer(id=layer_id, name=name, file=file, imported=isoformat(utc_now()), **facts)
    doc, folder = _store(rt)
    keep = keep_original or mesh is None  # image overlays keep theirs (read again later)
    original = tif if keep and tif is not None else None
    await asyncio.to_thread(_place, folder, layer_id, building, original, image, mesh)
    doc.save([*layers, layer], author)
    rt.bus.publish(TOPIC_SETTINGS, {"doc": "bathy"})
    return layer


def _place(
    folder: Path,
    layer_id: str,
    building: Path,
    tif: Path | None,
    image: bytes,
    mesh: bytes | None,
) -> None:
    """A new layer's files under its id: the stored grid (depth grids), the original
    file (``tif``, if kept), map image and mesh."""
    folder.mkdir(parents=True, exist_ok=True)
    if building.exists():
        shutil.rmtree(folder / layer_id, ignore_errors=True)
        building.replace(folder / layer_id)
    if tif is not None:
        tif.replace(folder / f"{layer_id}.tif")
    for suffix, content in ((".png", image), (".mesh.json.gz", mesh)):
        if content is None:
            continue
        tmp = folder / f"{layer_id}{suffix}.tmp"
        tmp.write_bytes(content)
        tmp.replace(folder / f"{layer_id}{suffix}")


@router.put("/api/bathy/{layer_id}")
async def update_bathy(
    rt: RuntimeDep, author: AuthorDep, layer_id: str, body: BathyLayer
) -> BathyLayer:
    """Name, notes and the switches (show on map / in 3D, opacity); the facts from
    the file stay as imported."""
    old = _layer(rt, layer_id)
    if body.id != layer_id:
        raise HTTPException(422, "the id cannot be changed")
    if body.contour_interval and (
        (old.depth_max - old.depth_min) / body.contour_interval > MAX_CONTOUR_LINES
    ):
        raise HTTPException(
            422,
            f"contour interval too small: over {MAX_CONTOUR_LINES} lines for "
            f"{old.depth_max - old.depth_min:.0f} m of depth range",
        )
    editable = ["name", "show_map", "show_3d", "opacity", "notes"]
    editable += ["show_contours", "contour_labels", "contour_interval", "contours_3d"]
    new = old.model_copy(update={k: getattr(body, k) for k in editable})
    doc, _ = _store(rt)
    doc.save([new if x.id == layer_id else x for x in _layers(rt)], author)
    rt.bus.publish(TOPIC_SETTINGS, {"doc": "bathy"})
    return new


@router.delete("/api/bathy/{layer_id}", status_code=204)
async def delete_bathy(rt: RuntimeDep, author: AuthorDep, layer_id: str) -> Response:
    _layer(rt, layer_id)
    doc, folder = _store(rt)
    doc.save([x for x in _layers(rt) if x.id != layer_id], author)
    # The original file is kept, renamed, so a deletion can be undone by importing it again.
    stamp = f"{utc_now():%Y%m%dT%H%M%S}"
    tif = folder / f"{layer_id}.tif"
    if tif.exists():
        tif.replace(folder / f"{layer_id}.deleted-{stamp}.tif")
    for suffix in (".png", ".mesh.json.gz", ".contours.json.gz"):
        (folder / f"{layer_id}{suffix}").unlink(missing_ok=True)
    shutil.rmtree(folder / layer_id, ignore_errors=True)  # the stored grid
    rt.bus.publish(TOPIC_SETTINGS, {"doc": "bathy"})
    return Response(status_code=204)


@router.get("/api/bathy/{layer_id}.png")
async def bathy_image(rt: RuntimeDep, layer_id: str) -> FileResponse:
    layer = _layer(rt, layer_id)
    _, folder = _store(rt)
    if layer.kind == "depth" and (layer.image_style < IMAGE_STYLE or _bogus_range(layer)):
        async with _image_locks.setdefault(layer_id, asyncio.Lock()):
            await _reread(rt, layer_id)
            await _restyle(rt, layer_id)
    return FileResponse(folder / f"{layer_id}.png", media_type="image/png")


def _bogus_range(layer: BathyLayer) -> bool:
    """Imported before huge no-data values (e.g. FLT_MAX) were recognised as empty: a
    depth range no seafloor has, which also spoils colours, mesh and contours."""
    return any(abs(v) >= 1e30 for v in [layer.depth_min, layer.depth_max, *layer.color_range])


async def _reread(rt: Runtime, layer_id: str) -> None:
    """A layer with a bogus range: facts, map image and 3D mesh again from its original
    file (the switches, name and notes stay; contours follow the new range)."""
    layer = _layer(rt, layer_id)
    if not _bogus_range(layer):  # done while waiting for the lock
        return
    doc, folder = _store(rt)

    def again() -> tuple[dict[str, Any], bytes, bytes]:
        facts, image, seafloor = prepare_stored(ensure(folder, layer_id), layer.values)
        return facts, image, gzip.compress(json.dumps(seafloor, separators=(",", ":")).encode(), 6)

    try:
        facts, image, mesh = await asyncio.to_thread(again)
    except (OSError, ValueError) as e:
        log.warning("bathymetry %s: cannot read the original file again: %s", layer_id, e)
        return
    for suffix, content in ((".png", image), (".mesh.json.gz", mesh)):
        if content is not None:
            tmp = folder / f"{layer_id}{suffix}.tmp"
            tmp.write_bytes(content)
            tmp.replace(folder / f"{layer_id}{suffix}")
    new = layer.model_copy(update=facts)
    doc.save([new if x.id == layer_id else x for x in _layers(rt)], "Logline (no-data fix)")
    log.info("bathymetry %s: read again, depth %s-%s m", layer_id, new.depth_min, new.depth_max)
    rt.bus.publish(TOPIC_SETTINGS, {"doc": "bathy"})


async def _restyle(rt: Runtime, layer_id: str) -> None:
    """A depth layer imported with an older IMAGE_STYLE: its map image again from the
    original file, in the current style (the fixed colour scale)."""
    layer = _layer(rt, layer_id)
    if layer.image_style >= IMAGE_STYLE:  # done while waiting for the lock
        return
    doc, folder = _store(rt)
    lo, hi = water_range(*(layer.color_range or [layer.depth_min, layer.depth_max]))

    try:
        image = await asyncio.to_thread(stored_map_image, ensure(folder, layer_id), layer.values)
    except (OSError, ValueError) as e:
        log.warning("bathymetry %s: cannot redraw the map image: %s", layer_id, e)
        return
    tmp = folder / f"{layer_id}.png.tmp"
    tmp.write_bytes(image)
    tmp.replace(folder / f"{layer_id}.png")
    new = layer.model_copy(update={"image_style": IMAGE_STYLE, "color_range": [lo, hi]})
    doc.save([new if x.id == layer_id else x for x in _layers(rt)], "Logline (map colours)")
    rt.bus.publish(TOPIC_SETTINGS, {"doc": "bathy"})


@router.get("/api/bathy/{layer_id}/mesh")
async def bathy_mesh(rt: RuntimeDep, layer_id: str) -> Response:
    """3D seafloor points (see core.bathy.mesh), gzip-compressed JSON."""
    if _bogus_range(_layer(rt, layer_id)):
        async with _image_locks.setdefault(layer_id, asyncio.Lock()):
            await _reread(rt, layer_id)
    _, folder = _store(rt)
    path = folder / f"{layer_id}.mesh.json.gz"
    if not path.exists():
        raise HTTPException(404, "no 3D mesh (an image overlay, or import the file again)")
    return Response(
        path.read_bytes(),
        media_type="application/json",
        headers={"Content-Encoding": "gzip", "Cache-Control": "no-cache"},
    )


def contour_interval(layer: BathyLayer) -> float:
    """The layer's interval, or a round one for its colour range (automatic)."""
    if layer.contour_interval:
        return layer.contour_interval
    lo, hi = layer.color_range or [layer.depth_min, layer.depth_max]
    return nice_interval(lo, hi)


def _build_contours(
    folder: Path, layer_id: str, interval: float, values: Literal["elevation", "depth"] | None
) -> bytes:
    store = ensure(folder, layer_id)  # contours() block-means to MAX_CONTOUR_SIDE anyway
    grid = store.to_grid(store.level_for(max_side=2 * MAX_CONTOUR_SIDE))
    d, _ = depths(grid, values)  # as imported: guessing again can flip land and sea
    fc = contours(grid, d, interval)
    return gzip.compress(json.dumps(fc, separators=(",", ":")).encode(), 6)


@router.get("/api/bathy/{layer_id}/contours")
async def bathy_contours(rt: RuntimeDep, layer_id: str) -> Response:
    """Depth contours, GeoJSON (see core.bathy.contours) with the ``interval`` used,
    gzip-compressed. Built on first use and whenever the interval changed."""
    layer = _layer(rt, layer_id)
    if layer.kind == "image":
        raise HTTPException(404, "an image overlay has no depth contours")
    if _bogus_range(layer):
        async with _image_locks.setdefault(layer_id, asyncio.Lock()):
            await _reread(rt, layer_id)
        layer = _layer(rt, layer_id)
    _, folder = _store(rt)
    path = folder / f"{layer_id}.contours.json.gz"
    interval = contour_interval(layer)
    async with _contour_locks.setdefault(layer_id, asyncio.Lock()):
        body = path.read_bytes() if path.exists() else b""
        old = json.loads(gzip.decompress(body)) if body else {}
        if (old.get("interval"), old.get("version")) != (interval, CONTOURS_VERSION):
            try:
                body = await asyncio.to_thread(
                    _build_contours, folder, layer_id, interval, layer.values
                )
            except FileNotFoundError:
                raise HTTPException(404, "original file missing — import it again") from None
            except (GeoTiffError, ValueError) as e:
                raise HTTPException(422, f"contours: {e}") from None
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_bytes(body)
            tmp.replace(path)
    return Response(
        body,
        media_type="application/json",
        headers={"Content-Encoding": "gzip", "Cache-Control": "no-cache"},
    )


# ---------- downloads from open online sources (core/depthdownload.py) ----------
# Jobs run on the server (it needs internet), one task each; the page polls the list.
_jobs: dict[str, dict[str, Any]] = {}
_tasks: dict[str, asyncio.Task[None]] = {}
_job_ids = itertools.count(1)
KEEP_JOBS = 20  # finished ones listed, newest first


@router.get("/api/bathy/download/sources")
async def download_sources() -> dict[str, Any]:
    from logline.core.depthdownload import MAX_CELLS, PIECE_CELLS

    return {
        "sources": [s.to_dict() for s in SOURCES.values()],
        "max_cells": MAX_CELLS,
        "piece_cells": PIECE_CELLS,
    }


@router.get("/api/bathy/downloads")
async def list_downloads() -> list[dict[str, Any]]:
    return sorted(_jobs.values(), key=lambda j: j["id"], reverse=True)


@router.post("/api/bathy/downloads", status_code=202)
async def start_download(
    rt: RuntimeDep, author: AuthorDep, body: DownloadRequest
) -> dict[str, Any]:
    try:
        check(body)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    cols, rows = grid_size(body)
    parts = pieces(body)
    if not parts:
        raise HTTPException(422, f"{SOURCES[body.source].name} has no data there")
    job_id = str(next(_job_ids))
    job: dict[str, Any] = {
        "id": job_id,
        "name": body.name.strip() or default_name(body),
        "source": body.source,
        "area": [[body.south, body.west], [body.north, body.east]],
        "cells": [cols, rows],
        "state": "downloading",
        "received": 0,
        "expected": cols * rows * 4,  # float32; replaced by the server's length when given
        "pieces": len(parts),  # requests to the service (large areas: several)
        "piece": 0,  # the one being fetched (1-based)
        "error": "",
        "layer": "",
        "started": isoformat(utc_now()),
        "by": author,
    }
    _jobs[job_id] = job
    for old in sorted(_jobs, key=int)[:-KEEP_JOBS]:
        if _jobs[old]["state"] not in ("downloading", "importing"):
            del _jobs[old]
    _tasks[job_id] = asyncio.create_task(_download(rt, author, job, body, parts))
    return job


@router.delete("/api/bathy/downloads/{job_id}", status_code=204)
async def cancel_download(job_id: str) -> Response:
    job = _jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "download not found")
    task = _tasks.get(job_id)
    if task and not task.done():
        task.cancel()
    elif job["state"] not in ("downloading", "importing"):
        del _jobs[job_id]  # a finished one: removed from the list
    return Response(status_code=204)


def _head(path: Path, n: int) -> bytes:
    with open(path, "rb") as f:
        return f.read(n)


async def _fetch(address: str, tmp: Path, job: dict[str, Any], whole: bool) -> None:
    """One GeoTIFF from a service into ``tmp``, to disk as it arrives. ``whole``: the
    only piece (its length replaces the job's estimate)."""
    timeout = httpx.Timeout(30.0, read=180.0)  # a service may think for minutes
    f = await asyncio.to_thread(open, tmp, "wb")
    try:
        async with (
            httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client,
            client.stream("GET", address) as r,
        ):
            if whole and r.headers.get("content-length", "").isdigit():
                job["expected"] = int(r.headers["content-length"])
            got = 0
            async for chunk in r.aiter_bytes():
                await asyncio.to_thread(f.write, chunk)
                got += len(chunk)
                job["received"] += len(chunk)
                if got > MAX_TIFF_BYTES:
                    raise ValueError("the service sent more than 4 GB")
            status = r.status_code
    finally:
        f.close()
    data = await asyncio.to_thread(_head, tmp, 400)
    if status != 200 or data[:4] not in (b"II*\x00", b"MM\x00*"):
        text = data.decode("utf-8", "replace")
        text = re.sub(r"<[^>]+>", " ", text)  # XML / HTML error pages
        reason = " ".join(text.split())[:200] or "no file"
        raise ValueError(f"the service answered {status}: {reason}")


def _new_mosaic(folder: Path, body: DownloadRequest) -> Mosaic:
    return Mosaic(folder / f".mosaic-{uuid.uuid4().hex}.f32", lattice(body))


async def _download(
    rt: Runtime, author: str, job: dict[str, Any], body: DownloadRequest, parts: list[Piece]
) -> None:
    """Fetches the pieces one after the other (kind to the services); one piece is
    imported as it is, several are put together on one grid first (Mosaic)."""
    _, folder = _store(rt)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".download-{uuid.uuid4().hex}.tif"
    mosaic: Mosaic | None = None
    building = folder / f".import-{uuid.uuid4().hex}"
    file = f"download:{job['source']}"
    try:
        if len(parts) == 1:
            job["piece"] = 1
            await _fetch(url(parts[0].request), tmp, job, whole=True)
            job["state"] = "importing"
            # all sources send elevation; a mostly-land area would be guessed as depths
            layer = await _save_layer(
                rt, author, tmp, job["name"], file, "depth", "elevation", keep_original=False
            )
        else:
            mosaic = await asyncio.to_thread(_new_mosaic, folder, body)
            filled = 0
            for i, part in enumerate(parts, 1):
                job["piece"] = i
                await _fetch(url(part.request), tmp, job, whole=False)
                filled += await asyncio.to_thread(mosaic.paste, tmp, part.window)
            if not filled:
                raise ValueError("the service sent no depths for this area")
            job["state"] = "importing"
            await asyncio.to_thread(build, mosaic, building, None, mosaic.path)
            layer = await _save_layer(
                rt, author, None, job["name"], file, "depth", "elevation", built=building
            )
        job.update(state="done", layer=layer.id)
    except asyncio.CancelledError:
        job.update(state="cancelled")
    except httpx.HTTPError as e:
        reason = f"no connection to the service ({type(e).__name__}): is the server online?"
        job.update(state="failed", error=reason)
    except Exception as e:  # GeoTiffError, ValueError, anything: shown on the page
        log.warning("depth download %s failed: %s", job["name"], e)
        job.update(state="failed", error=str(e))
    finally:
        _tasks.pop(job["id"], None)
        tmp.unlink(missing_ok=True)
        if mosaic is not None:
            mosaic.path.unlink(missing_ok=True)
        shutil.rmtree(building, ignore_errors=True)
