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
import itertools
import json
import logging
import re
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
    BathyLayer,
    contours,
    depths,
    map_image,
    nice_interval,
    prepare,
    prepare_image,
    water_range,
)
from logline.core.bus import TOPIC_SETTINGS
from logline.core.clock import isoformat, utc_now
from logline.core.depthdownload import (
    SOURCES,
    DownloadRequest,
    check,
    default_name,
    grid_size,
    url,
)
from logline.core.geotiff import GeoTiffError, image_info, read_geotiff, read_image
from logline.core.runtime import Runtime
from logline.storage.settings import JsonDocument

router = APIRouter()
log = logging.getLogger(__name__)

MAX_TIFF_BYTES = 200 * 1024 * 1024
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
    data: bytes, kind: ImportKind, values: Literal["elevation", "depth"] | None = None
) -> tuple[dict[str, Any], bytes, bytes | None]:
    """Facts, map PNG and (depth grids) the gzipped 3D mesh."""
    if kind == "image" or (kind == "auto" and is_image(image_info(data))):
        facts, image = prepare_image(read_image(data, MAX_IMAGE_PIXELS))
        return facts, image, None
    grid = read_geotiff(data)
    facts, image, mesh = prepare(grid, values)
    return facts, image, gzip.compress(json.dumps(mesh, separators=(",", ":")).encode(), 6)


@router.get("/api/bathy")
async def list_bathy(rt: RuntimeDep) -> list[BathyLayer]:
    return _layers(rt)


@router.get("/api/bathy/depth-at")
async def depth_at(
    rt: RuntimeDep, lat: float = Query(ge=-90, le=90), lon: float = Query(ge=-180, le=180)
) -> dict[str, Any]:
    """Chart depth at a position (the plotter's cursor readout, core/chartdepth.py)."""
    hit = rt.chart_depth.at(lat, lon)
    grids = sum(1 for b in _layers(rt) if b.kind == "depth")
    return {"depth": hit[0] if hit else None, "layer": hit[1] if hit else None, "grids": grids}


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
    bands, a palette or 8-bit grey make an image overlay, anything else a depth grid."""
    data = await request.body()
    if len(data) > MAX_TIFF_BYTES:
        raise HTTPException(413, "file too large (max 200 MB)")
    try:
        return await _save_layer(rt, author, data, name, file, kind)
    except (GeoTiffError, ValueError) as e:
        raise HTTPException(422, f"{file or 'file'}: {e}") from None


async def _save_layer(
    rt: Runtime,
    author: str,
    data: bytes,
    name: str,
    file: str,
    kind: ImportKind,
    values: Literal["elevation", "depth"] | None = None,
) -> BathyLayer:
    """A new layer from a GeoTIFF: map image, 3D mesh, entry in bathy.json. Raises
    GeoTiffError / ValueError for a file it cannot read."""
    facts, image, mesh = await asyncio.to_thread(_process, data, kind, values)
    layers = _layers(rt)
    taken = {x.id for x in layers}
    base = _slug(name)
    layer_id, n = base, 2
    while layer_id in taken:
        layer_id, n = f"{base}-{n}", n + 1
    layer = BathyLayer(id=layer_id, name=name, file=file, imported=isoformat(utc_now()), **facts)
    doc, folder = _store(rt)
    folder.mkdir(parents=True, exist_ok=True)
    for suffix, content in ((".tif", data), (".png", image), (".mesh.json.gz", mesh)):
        if content is None:
            continue
        tmp = folder / f"{layer_id}{suffix}.tmp"
        tmp.write_bytes(content)
        tmp.replace(folder / f"{layer_id}{suffix}")
    doc.save([*layers, layer], author)
    rt.bus.publish(TOPIC_SETTINGS, {"doc": "bathy"})
    return layer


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
    try:
        data = await asyncio.to_thread((folder / f"{layer_id}.tif").read_bytes)
        facts, image, mesh = await asyncio.to_thread(_process, data, "depth", layer.values)
    except (OSError, GeoTiffError, ValueError) as e:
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
    original file, with the colour range over the water only."""
    layer = _layer(rt, layer_id)
    if layer.image_style >= IMAGE_STYLE:  # done while waiting for the lock
        return
    doc, folder = _store(rt)
    lo, hi = water_range(*(layer.color_range or [layer.depth_min, layer.depth_max]))

    def build() -> bytes:
        grid = read_geotiff((folder / f"{layer_id}.tif").read_bytes())
        d, _ = depths(grid, layer.values)
        return map_image(grid, d, lo, hi)[0]

    try:
        image = await asyncio.to_thread(build)
    except (OSError, GeoTiffError, ValueError) as e:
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


def _build_contours(tif: Path, interval: float) -> bytes:
    grid = read_geotiff(tif.read_bytes())
    d, _ = depths(grid)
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
    path, tif = folder / f"{layer_id}.contours.json.gz", folder / f"{layer_id}.tif"
    interval = contour_interval(layer)
    async with _contour_locks.setdefault(layer_id, asyncio.Lock()):
        body = path.read_bytes() if path.exists() else b""
        old = json.loads(gzip.decompress(body)) if body else {}
        if (old.get("interval"), old.get("version")) != (interval, CONTOURS_VERSION):
            if not tif.exists():
                raise HTTPException(404, "original file missing — import it again")
            try:
                body = await asyncio.to_thread(_build_contours, tif, interval)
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
    from logline.core.depthdownload import MAX_CELLS

    return {"sources": [s.to_dict() for s in SOURCES.values()], "max_cells": MAX_CELLS}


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
        "error": "",
        "layer": "",
        "started": isoformat(utc_now()),
        "by": author,
    }
    _jobs[job_id] = job
    for old in sorted(_jobs, key=int)[:-KEEP_JOBS]:
        if _jobs[old]["state"] not in ("downloading", "importing"):
            del _jobs[old]
    _tasks[job_id] = asyncio.create_task(_download(rt, author, job, url(body)))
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


async def _download(rt: Runtime, author: str, job: dict[str, Any], address: str) -> None:
    try:
        chunks: list[bytes] = []
        timeout = httpx.Timeout(30.0, read=180.0)  # a service may think for minutes
        async with (
            httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client,
            client.stream("GET", address) as r,
        ):
            if r.headers.get("content-length", "").isdigit():
                job["expected"] = int(r.headers["content-length"])
            async for chunk in r.aiter_bytes():
                chunks.append(chunk)
                job["received"] += len(chunk)
                if job["received"] > MAX_TIFF_BYTES:
                    raise ValueError("the service sent more than 200 MB")
            status = r.status_code
        data = b"".join(chunks)
        if status != 200 or data[:4] not in (b"II*\x00", b"MM\x00*"):
            text = data[:400].decode("utf-8", "replace")
            text = re.sub(r"<[^>]+>", " ", text)  # XML / HTML error pages
            reason = " ".join(text.split())[:200] or "no file"
            raise ValueError(f"the service answered {status}: {reason}")
        job["state"] = "importing"
        file = f"download:{job['source']}"
        # all sources send elevation; a mostly-land area would be guessed as depths
        layer = await _save_layer(rt, author, data, job["name"], file, "depth", "elevation")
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
