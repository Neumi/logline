"""Waypoints, routes, what the boat navigates to, and GPX export (for OpenCPN & co)."""

from datetime import UTC, datetime
from typing import Any, Literal
from xml.sax.saxutils import escape, quoteattr

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from logline import __version__
from logline.api.deps import AuthorDep, RuntimeDep
from logline.api.mapdata import Body, _data, get_record, parse, record_out
from logline.core.clock import isoformat
from logline.core.gpx import MAX_GPX_BYTES, GpxError, parse_gpx
from logline.core.mapdata import Track
from logline.core.route import ActiveNav, Route, Waypoint, route_summary
from logline.storage.records import Record

router = APIRouter(prefix="/api")


# --- waypoints ----------------------------------------------------------------------


@router.get("/waypoints")
async def list_waypoints(rt: RuntimeDep) -> list[dict[str, Any]]:
    return [record_out(r) for r in await rt.records.query("waypoint")]


@router.post("/waypoints", status_code=201)
async def create_waypoint(rt: RuntimeDep, author: AuthorDep, body: Body) -> dict[str, Any]:
    rec = await rt.records.create("waypoint", parse(Waypoint, _data(body)), author)
    return record_out(rt.record_changed(rec))


@router.put("/waypoints/{waypoint_id}")
async def update_waypoint(
    rt: RuntimeDep, author: AuthorDep, waypoint_id: str, body: Body
) -> dict[str, Any]:
    await get_record(rt, "waypoint", waypoint_id)
    rec = await rt.records.update(waypoint_id, author, parse(Waypoint, _data(body)))
    return record_out(rt.record_changed(rec))


@router.delete("/waypoints/{waypoint_id}", status_code=204)
async def delete_waypoint(rt: RuntimeDep, author: AuthorDep, waypoint_id: str) -> Response:
    await get_record(rt, "waypoint", waypoint_id)
    rt.record_changed(await rt.records.void(waypoint_id, author, "deleted"))
    return Response(status_code=204)


# --- routes -------------------------------------------------------------------------


def _route_out(rec: Record) -> dict[str, Any]:
    return record_out(rec) | route_summary(Route.model_validate(rec.data))


@router.get("/routes")
async def list_routes(rt: RuntimeDep) -> list[dict[str, Any]]:
    return [_route_out(r) for r in await rt.records.query("route")]


@router.get("/routes/{route_id}")
async def get_route(rt: RuntimeDep, route_id: str) -> dict[str, Any]:
    return _route_out(await get_record(rt, "route", route_id))


@router.post("/routes", status_code=201)
async def create_route(rt: RuntimeDep, author: AuthorDep, body: Body) -> dict[str, Any]:
    rec = await rt.records.create("route", parse(Route, _data(body)), author)
    return _route_out(rt.record_changed(rec))


@router.put("/routes/{route_id}")
async def update_route(
    rt: RuntimeDep, author: AuthorDep, route_id: str, body: Body
) -> dict[str, Any]:
    await get_record(rt, "route", route_id)
    rec = await rt.records.update(route_id, author, parse(Route, _data(body)))
    return _route_out(rt.record_changed(rec))


@router.post("/routes/{route_id}/reverse")
async def reverse_route(rt: RuntimeDep, author: AuthorDep, route_id: str) -> dict[str, Any]:
    """The same route the other way round (a new revision)."""
    rec = await get_record(rt, "route", route_id)
    data = {**rec.data, "points": list(reversed(rec.data["points"]))}
    return _route_out(rt.record_changed(await rt.records.update(route_id, author, data)))


@router.delete("/routes/{route_id}", status_code=204)
async def delete_route(rt: RuntimeDep, author: AuthorDep, route_id: str) -> Response:
    await get_record(rt, "route", route_id)
    if rt.active.id == route_id:
        await rt.activate(None, None)
    rt.record_changed(await rt.records.void(route_id, author, "deleted"))
    return Response(status_code=204)


# --- active navigation ----------------------------------------------------------------


class Activate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["route", "waypoint", "position"] | None = None  # None: stop navigating
    id: str | None = None
    leg: int = Field(default=1, ge=1)  # route: the point to head for first (1 = the second)
    reverse: bool = False
    lat: float | None = Field(default=None, ge=-90, le=90)  # kind "position"
    lon: float | None = Field(default=None, ge=-180, le=180)
    name: str = Field(default="", max_length=100)


@router.get("/navigate")
async def get_active(rt: RuntimeDep) -> ActiveNav:
    return rt.active


@router.put("/navigate")
async def set_active(rt: RuntimeDep, body: Activate) -> dict[str, Any]:
    """Follow a route, go to a waypoint or a position (``kind`` "position" with ``lat``,
    ``lon``), or stop (``kind`` null). Returns what is active and the navigation state
    right away."""
    point = None
    if body.kind == "position":
        if body.lat is None or body.lon is None:
            raise HTTPException(422, "lat and lon are required")
        point = (body.lat, body.lon, body.name.strip())
    elif body.kind and not body.id:
        raise HTTPException(422, "id is required")
    active = await rt.activate(body.kind, body.id, body.leg, body.reverse, point)
    return {"active": active.model_dump(), "navigation": rt.nav.state.get("navigation")}


@router.post("/navigate/next")
async def next_leg(rt: RuntimeDep, step: int = 1) -> dict[str, Any]:
    """Skip to the next (``step`` -1: previous) waypoint of the active route."""
    a = rt.active
    if a.kind != "route" or a.id is None:
        raise HTTPException(409, "no route is active")
    rec = await get_record(rt, "route", a.id)
    leg = max(1, min(a.leg + step, len(rec.data["points"]) - 1))
    active = await rt.activate("route", a.id, leg, a.reverse)
    return {"active": active.model_dump(), "navigation": rt.nav.state.get("navigation")}


# --- GPX ---------------------------------------------------------------------------------


@router.post("/import/gpx", status_code=201)
async def import_gpx(rt: RuntimeDep, author: AuthorDep, request: Request) -> dict[str, Any]:
    """Waypoints, routes and tracks from a GPX file (the request body)."""
    data = await request.body()
    if len(data) > MAX_GPX_BYTES:
        raise HTTPException(413, "file too large")
    try:
        found = parse_gpx(data)
    except GpxError as e:
        raise HTTPException(422, str(e)) from None
    counts = {"waypoints": 0, "routes": 0, "tracks": 0}
    skipped = list(found["skipped"])
    for kind, key, model in (
        ("waypoint", "waypoints", Waypoint),
        ("route", "routes", Route),
        ("track", "tracks", Track),
    ):
        for item in found[key]:
            try:
                rec = await rt.records.create(kind, parse(model, item), author)
            except HTTPException as e:
                skipped.append(f"{kind} {item.get('name')}: {e.detail}")
                continue
            rt.record_changed(rec)
            counts[key] += 1
    return {**counts, "skipped": skipped}


def _pt(tag: str, lat: float, lon: float, name: str, extra: str = "") -> str:
    return f'<{tag} lat="{lat:.7f}" lon="{lon:.7f}"><name>{escape(name)}</name>{extra}</{tag}>'


@router.get("/export/gpx")
async def export_gpx(rt: RuntimeDep) -> Response:
    """All waypoints, routes and saved tracks as one GPX 1.1 file."""
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<gpx version="1.1" creator={quoteattr("Logline " + __version__)}'
        ' xmlns="http://www.topografix.com/GPX/1/1">',
        f"<metadata><time>{isoformat(datetime.now(UTC))}</time></metadata>",
    ]
    for r in await rt.records.query("waypoint"):
        w = Waypoint.model_validate(r.data)
        note = f"<desc>{escape(w.notes)}</desc>" if w.notes else ""
        out.append(_pt("wpt", w.lat, w.lon, w.name, note + f"<sym>{w.symbol}</sym>"))
    for r in await rt.records.query("route"):
        route = Route.model_validate(r.data)
        pts = "".join(_pt("rtept", p.lat, p.lon, p.name) for p in route.points)
        out.append(f"<rte><name>{escape(route.name)}</name>{pts}</rte>")
    for r in await rt.records.query("track"):
        seg = []
        for t, lat, lon, _ in r.data.get("points", []):
            when = f"<time>{isoformat(datetime.fromtimestamp(t, UTC))}</time>" if t else ""
            seg.append(f'<trkpt lat="{lat:.7f}" lon="{lon:.7f}">{when}</trkpt>')
        name = escape(str(r.data.get("name", "track")))
        out.append(f"<trk><name>{name}</name><trkseg>{''.join(seg)}</trkseg></trk>")
    out.append("</gpx>")
    return Response(
        "\n".join(out),
        media_type="application/gpx+xml",
        headers={"Content-Disposition": 'attachment; filename="logline.gpx"'},
    )
