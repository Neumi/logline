"""Seamarks downloaded for offline use (core/seamarks.py): the areas, downloading one from
the Overpass API (needs internet, once), and the marks for the chart (no internet)."""

import asyncio
import itertools
import logging
import re
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from logline import __version__
from logline.api.deps import AuthorDep, RuntimeDep
from logline.core import seamarks as sm
from logline.core import shore as sh
from logline.core.bus import TOPIC_SETTINGS
from logline.core.clock import isoformat, utc_now
from logline.core.runtime import Runtime

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/seamarks")

_jobs: dict[str, dict[str, Any]] = {}
_tasks: dict[str, asyncio.Task[None]] = {}
_job_ids = itertools.count(1)
KEEP_JOBS = 20


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    south: float = Field(ge=-90, le=90)
    west: float = Field(ge=-180, le=180)
    north: float = Field(ge=-90, le=90)
    east: float = Field(ge=-180, le=180)
    name: str = Field(default="", max_length=100)
    area_id: str | None = None  # refresh this area (its bounds are used)


@router.get("/areas")
async def list_areas(rt: RuntimeDep) -> list[sm.SeamarkArea]:
    return rt.seamarks.areas


@router.delete("/areas/{area_id}", status_code=204)
async def delete_area(rt: RuntimeDep, area_id: str) -> Response:
    try:
        await asyncio.to_thread(rt.seamarks.delete_area, area_id)
    except KeyError:
        raise HTTPException(404, "area not found") from None
    rt.bus.publish(TOPIC_SETTINGS, {"doc": "seamarks"})
    return Response(status_code=204)


@router.get("/areas/{area_id}/shore")
async def area_shore(rt: RuntimeDep, area_id: str) -> FileResponse:
    """The shoreline, inland water, piers and fairways of an area (core/shore.py)."""
    try:
        rt.seamarks.area(area_id)
    except KeyError:
        raise HTTPException(404, "area not found") from None
    path = rt.seamarks.shore_path(area_id)
    if not path.exists():
        raise HTTPException(404, "no shoreline for this area yet: refresh it (needs internet)")
    return FileResponse(path, media_type="application/json", headers={"Cache-Control": "no-cache"})


@router.get("")
async def marks_in_view(
    rt: RuntimeDep,
    south: Annotated[float, Query(ge=-90, le=90)],
    west: Annotated[float, Query(ge=-180, le=180)],
    north: Annotated[float, Query(ge=-90, le=90)],
    east: Annotated[float, Query(ge=-180, le=180)],
    limit: Annotated[int, Query(ge=1, le=20000)] = 5000,
    major: bool = False,
) -> dict[str, Any]:
    """The marks in a box (from the downloaded areas). ``major``: only lights with a long
    range, light vessels and harbours (for the chart zoomed out)."""
    marks, more = rt.seamarks.query(south, west, north, east, limit, major)
    return {"marks": marks, "more": more, "areas": len(rt.seamarks.areas)}


@router.get("/search")
async def search(
    rt: RuntimeDep,
    q: Annotated[str, Query(min_length=1, max_length=100)],
    limit: Annotated[int, Query(ge=1, le=200)] = 30,
) -> list[dict[str, Any]]:
    """Marks by name, nearest to the boat first."""
    boat = rt.nav.state.get("boat") or {}
    near = (boat["lat"], boat["lon"]) if boat.get("lat") is not None else None
    return rt.seamarks.search(q, near, limit)


@router.get("/downloads")
async def list_downloads() -> list[dict[str, Any]]:
    return sorted(_jobs.values(), key=lambda j: int(j["id"]), reverse=True)


@router.post("/downloads", status_code=202)
async def start_download(
    rt: RuntimeDep, author: AuthorDep, body: DownloadRequest
) -> dict[str, Any]:
    s, w, n, e = body.south, body.west, body.north, body.east
    area_id = body.area_id
    if area_id:
        try:
            area = rt.seamarks.area(area_id)
        except KeyError:
            raise HTTPException(404, "area not found") from None
        (s, w), (n, e) = area.bounds
        name = area.name
    else:
        name = body.name.strip() or f"Seamarks {s:.2f}…{n:.2f} N {w:.2f}…{e:.2f} E"
    try:
        sm.check_area(s, w, n, e)
    except ValueError as err:
        raise HTTPException(422, str(err)) from None
    busy = (j for j in _jobs.values() if j["state"] in ("downloading", "importing"))
    if area_id and any(j["area_id"] == area_id for j in busy):
        raise HTTPException(409, f"{name} is being downloaded already")
    job_id = str(next(_job_ids))
    job: dict[str, Any] = {
        "id": job_id,
        "name": name,
        "area": [[s, w], [n, e]],
        "area_id": area_id or "",
        "state": "downloading",
        "step": "seamarks",
        "received": 0,
        "count": 0,
        "error": "",
        "started": isoformat(utc_now()),
        "by": author,
    }
    _jobs[job_id] = job
    for old in sorted(_jobs, key=int)[:-KEEP_JOBS]:
        if _jobs[old]["state"] not in ("downloading", "importing"):
            del _jobs[old]
    _tasks[job_id] = asyncio.create_task(_download(rt, job))
    return job


@router.delete("/downloads/{job_id}", status_code=204)
async def cancel_download(job_id: str) -> Response:
    job = _jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "download not found")
    task = _tasks.get(job_id)
    if task and not task.done():
        task.cancel()
    elif job["state"] not in ("downloading", "importing"):
        del _jobs[job_id]
    return Response(status_code=204)


RETRY_WAITS = (15.0, 45.0)  # seconds before the 2nd and 3rd round over all servers
# Overpass sends nothing until its answer is ready (its own limit: [timeout:180] in the
# queries); a busy server may also just keep the connection open: give up on it after
# this, and on the whole download after MAX_TOTAL_S
READ_TIMEOUT_S = 200.0
MAX_TOTAL_S = 15 * 60
BUSY = (429, 502, 503, 504)


def overpass_error(body: bytes) -> str | None:
    """What is wrong with an Overpass answer sent with 200, or None if it is data.
    Some servers send an HTML error page with 200; a JSON answer whose ``remark`` says
    "runtime error" (timeout, out of memory) is incomplete."""
    head = body[:4096].lstrip()
    if not head.startswith(b"{"):
        text = re.sub(rb"<[^>]+>", b" ", body[:4096]).decode(errors="replace")
        found = re.search(r"(?:runtime )?error:?\s*(.{0,160})", text, re.I)
        return "error page: " + (found.group(0).strip() if found else "not JSON")[:200]
    remark = re.search(rb'"remark"\s*:\s*"([^"]{0,300})', body[-4096:])
    if remark and b"error" in remark.group(1).lower():
        return "incomplete answer: " + remark.group(1).decode(errors="replace")[:200]
    return None


async def fetch_overpass(query: str, job: dict[str, Any]) -> bytes:
    """The answer of the first Overpass server that gives one. The public servers are
    often busy (429/50x): then the next one, and a few rounds with pauses."""
    headers = {"User-Agent": f"Logline/{__version__} (chart plotter; seamark area download)"}
    timeout = httpx.Timeout(30.0, read=READ_TIMEOUT_S)
    deadline = asyncio.get_running_loop().time() + MAX_TOTAL_S
    errors: list[str] = []
    async with httpx.AsyncClient(timeout=timeout, headers=headers, follow_redirects=True) as c:
        for attempt, wait in enumerate((0.0, *RETRY_WAITS)):
            if wait:
                job["retry"] = f"servers busy, trying again in {wait:.0f} s (round {attempt + 1})"
                await asyncio.sleep(wait)
            job["retry"] = ""
            errors = []
            for url in sm.OVERPASS_URLS:
                host = url.split("/")[2]
                if asyncio.get_running_loop().time() > deadline:
                    errors.append("gave up after 15 minutes")
                    break
                job["server"] = host
                try:
                    chunks: list[bytes] = []
                    job["received"] = 0
                    async with c.stream("POST", url, data={"data": query}) as r:
                        async for chunk in r.aiter_bytes():
                            chunks.append(chunk)
                            job["received"] += len(chunk)
                            if job["received"] > sm.MAX_RESPONSE_BYTES:
                                raise ValueError("Overpass sent more than 200 MB: a smaller area")
                        status = r.status_code
                    body = b"".join(chunks)
                    if status == 200 and (problem := overpass_error(body)) is None:
                        return body
                    if status == 200:  # an error page or a broken answer: try the next one
                        errors.append(f"{host}: {problem}")
                        continue
                    errors.append(f"{host} answered {status}")
                    if status not in BUSY:  # a bad query: no other server will like it either
                        raise ValueError("Overpass refused the request: " + "; ".join(errors))
                except httpx.HTTPError as err:
                    errors.append(f"{host}: {type(err).__name__}")
    raise ValueError(
        "no Overpass server answered (busy, or is this computer offline?): " + "; ".join(errors)
    )


async def _download(rt: Runtime, job: dict[str, Any]) -> None:
    try:
        (s, w), (n, e) = job["area"]
        job["step"] = "seamarks"
        data = await fetch_overpass(sm.overpass_query(s, w, n, e), job)
        marks = await asyncio.to_thread(sm.parse_overpass, data)
        job["step"] = "shoreline"
        data = await fetch_overpass(sh.overpass_query(s, w, n, e), job)
        job["state"] = "importing"
        shore = await asyncio.to_thread(sh.parse_shore, data, s, w, n, e)
        del data
        area_id = job["area_id"] or rt.seamarks.new_id(job["name"])
        area = sm.SeamarkArea(
            id=area_id,
            name=job["name"],
            bounds=job["area"],
            shore=True,
            shore_km=sh.shore_km(shore),
        )
        area = await asyncio.to_thread(rt.seamarks.save_area, area, marks, shore)
        job.update(state="done", count=area.count, area_id=area.id)
        rt.bus.publish(TOPIC_SETTINGS, {"doc": "seamarks"})
    except asyncio.CancelledError:
        job.update(state="cancelled")
    except Exception as err:
        log.warning("seamark download %s failed: %s", job["name"], err)
        job.update(state="failed", error=str(err))
    finally:
        _tasks.pop(job["id"], None)
