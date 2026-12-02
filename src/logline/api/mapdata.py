"""Map drawings and saved tracks (see core.mapdata). All versioned: ``DELETE`` voids
(kept in the database), every edit can be undone (``restore``)."""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from logline.api.deps import AuthorDep, RuntimeDep
from logline.core.clock import isoformat, utc_now
from logline.core.mapdata import MapFeature, Track, despike, simplify, smooth, track_length_m
from logline.core.runtime import Runtime
from logline.storage.records import Record, RecordNotFound

router = APIRouter(prefix="/api")

GEOJSON = "application/geo+json"
Kind = Literal["feature", "track", "waypoint", "route"]


def record_out(rec: Record) -> dict[str, Any]:
    """API shape: the body's fields plus id and version info."""
    return {
        **rec.data,
        "id": rec.id,
        "void": rec.void,
        "void_reason": rec.void_reason,
        "revision": rec.revision,
        "created": rec.created,
        "created_by": rec.created_by,
        "modified": rec.modified,
        "modified_by": rec.modified_by,
    }


async def get_record(rt: Runtime, kind: str, record_id: str) -> Record:
    try:
        rec = await rt.records.get(record_id)
    except RecordNotFound:
        raise HTTPException(404, f"{kind} not found") from None
    if rec.kind != kind:
        raise HTTPException(404, f"{kind} not found")
    return rec


def parse(model: type[BaseModel], data: dict[str, Any]) -> dict[str, Any]:
    try:
        return model.model_validate(data).model_dump(mode="json")
    except ValidationError as e:
        raise HTTPException(422, e.errors(include_url=False, include_context=False)) from None


class Body(BaseModel):
    """The record's fields (validated by the model of its kind)."""

    model_config = ConfigDict(extra="allow")


def _data(body: Body) -> dict[str, Any]:
    return {k: v for k, v in (body.model_extra or {}).items() if k not in ("id", "revision")}


# --- drawings ------------------------------------------------------------------------


@router.get("/features")
async def list_features(rt: RuntimeDep) -> list[dict[str, Any]]:
    return [record_out(r) for r in await rt.records.query("feature")]


@router.get("/features.geojson")
async def features_geojson(rt: RuntimeDep) -> JSONResponse:
    feats = [
        {
            "type": "Feature",
            "id": r.id,
            "geometry": r.data["geometry"],
            "properties": {k: v for k, v in record_out(r).items() if k != "geometry"},
        }
        for r in await rt.records.query("feature")
    ]
    return JSONResponse({"type": "FeatureCollection", "features": feats}, media_type=GEOJSON)


@router.post("/features", status_code=201)
async def create_feature(rt: RuntimeDep, author: AuthorDep, body: Body) -> dict[str, Any]:
    rec = await rt.records.create("feature", parse(MapFeature, _data(body)), author)
    return record_out(rt.record_changed(rec))


@router.put("/features/{feature_id}")
async def update_feature(
    rt: RuntimeDep, author: AuthorDep, feature_id: str, body: Body
) -> dict[str, Any]:
    await get_record(rt, "feature", feature_id)
    rec = await rt.records.update(feature_id, author, parse(MapFeature, _data(body)))
    return record_out(rt.record_changed(rec))


@router.delete("/features/{feature_id}", status_code=204)
async def delete_feature(
    rt: RuntimeDep, author: AuthorDep, feature_id: str, reason: str = "deleted on the map"
) -> Response:
    await get_record(rt, "feature", feature_id)
    rt.record_changed(await rt.records.void(feature_id, author, reason[:1000]))
    return Response(status_code=204)


# --- saved tracks --------------------------------------------------------------------


def _track_out(rec: Record, points: bool = True) -> dict[str, Any]:
    out = record_out(rec)
    pts = rec.data.get("points") or []
    out["count"] = len(pts)
    out["length_m"] = round(track_length_m(pts))
    times = [p[0] for p in pts if p[0] is not None]
    out["start"] = isoformat(datetime.fromtimestamp(times[0], UTC)) if times else None
    out["end"] = isoformat(datetime.fromtimestamp(times[-1], UTC)) if times else None
    if not points:
        out.pop("points", None)
    return out


@router.get("/tracks")
async def list_tracks(rt: RuntimeDep, points: bool = True) -> list[dict[str, Any]]:
    return [_track_out(r, points) for r in await rt.records.query("track")]


@router.post("/tracks", status_code=201)
async def create_track(rt: RuntimeDep, author: AuthorDep, body: Body) -> dict[str, Any]:
    rec = await rt.records.create("track", parse(Track, _data(body)), author)
    return _track_out(rt.record_changed(rec))


class SaveLive(BaseModel):
    model_config = ConfigDict(extra="forbid")

    minutes: float = Field(default=60, gt=0, le=24 * 60 * 7)
    name: str = Field(default="", max_length=100)


@router.post("/tracks/from-live", status_code=201)
async def save_live_track(rt: RuntimeDep, author: AuthorDep, body: SaveLive) -> dict[str, Any]:
    """Keep the last ``minutes`` of the boat's track as a saved track."""
    end = utc_now()
    start = end - timedelta(minutes=body.minutes)
    pts = [
        [datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp(), lat, lon, sog]
        for t, lat, lon, sog in rt.nav.tracks(start)["boat"]
    ]
    if len(pts) < 2:
        raise HTTPException(422, "no track in that time: fewer than 2 positions")
    track = Track(
        name=body.name or f"Track {start:%Y-%m-%d %H:%M}-{end:%H:%M}",
        points=pts,
        edits=[f"saved from the live track {isoformat(end)}"],
    )
    rec = await rt.records.create("track", track.model_dump(), author)
    return _track_out(rt.record_changed(rec), points=False)


@router.put("/tracks/{track_id}")
async def update_track(
    rt: RuntimeDep, author: AuthorDep, track_id: str, body: Body
) -> dict[str, Any]:
    """Name, colour, visibility, or the points (edited by hand on the map)."""
    old = await get_record(rt, "track", track_id)
    data = _data(body)
    merged = {**old.data, **data}
    if "points" in data and data["points"] != old.data.get("points"):
        merged["edits"] = [*old.data.get("edits", []), f"edited by hand {isoformat(utc_now())}"]
    rec = await rt.records.update(track_id, author, parse(Track, merged))
    return _track_out(rt.record_changed(rec))


class Clean(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_speed: float | None = Field(default=None, gt=0, le=100)  # m/s: drop jumps faster than
    smooth: int | None = Field(default=None, ge=2, le=301)  # moving average over n points
    simplify_m: float | None = Field(default=None, gt=0, le=1000)  # drop points within


@router.post("/tracks/{track_id}/clean")
async def clean_track(
    rt: RuntimeDep, author: AuthorDep, track_id: str, body: Clean
) -> dict[str, Any]:
    """Outliers, smoothing, simplification — in this order — as a new revision."""
    rec = await get_record(rt, "track", track_id)
    pts = rec.data["points"]
    before = len(pts)
    done = []
    if body.max_speed:
        pts = despike(pts, body.max_speed)
        done.append(f"outliers > {body.max_speed:g} m/s removed")
    if body.smooth:
        pts = smooth(pts, body.smooth)
        done.append(f"smoothed over {body.smooth} points")
    if body.simplify_m:
        pts = simplify(pts, body.simplify_m)
        done.append(f"simplified to {body.simplify_m:g} m")
    if not done:
        raise HTTPException(422, "nothing to do")
    if len(pts) < 2:
        raise HTTPException(422, "that would leave fewer than 2 points")
    note = f"{'; '.join(done)}: {before} → {len(pts)} points ({isoformat(utc_now())})"
    data = {**rec.data, "points": pts, "edits": [*rec.data.get("edits", []), note]}
    return _track_out(rt.record_changed(await rt.records.update(track_id, author, data)))


@router.delete("/tracks/{track_id}", status_code=204)
async def delete_track(
    rt: RuntimeDep, author: AuthorDep, track_id: str, reason: str = "deleted"
) -> Response:
    await get_record(rt, "track", track_id)
    rt.record_changed(await rt.records.void(track_id, author, reason[:1000]))
    return Response(status_code=204)


# --- history of any record -------------------------------------------------------------


class Restore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)


@router.get("/records/{record_id}/revisions")
async def revisions(rt: RuntimeDep, record_id: str) -> list[dict[str, Any]]:
    """Edit history of any waypoint, route, drawing or track."""
    try:
        recs = await rt.records.revisions(record_id)
    except RecordNotFound:
        raise HTTPException(404, "not found") from None
    return [record_out(r) | {"points": None} if r.kind == "track" else record_out(r) for r in recs]


@router.get("/records/deleted")
async def deleted(
    rt: RuntimeDep, kind: Kind = "feature", limit: int = Query(default=50, ge=1, le=500)
) -> list[dict[str, Any]]:
    """Recently deleted records of a kind (to bring one back with ``restore``)."""
    recs = [r for r in await rt.records.query(kind, include_void=True) if r.void]
    recs.sort(key=lambda r: r.modified, reverse=True)
    return [
        record_out(r) | {"points": None} if kind == "track" else record_out(r) for r in recs[:limit]
    ]


@router.post("/records/{record_id}/restore")
async def restore(
    rt: RuntimeDep, author: AuthorDep, record_id: str, body: Restore
) -> dict[str, Any]:
    """Undo: a new revision equal to an older one (also brings back a deleted record)."""
    try:
        rec = await rt.records.restore(record_id, body.revision, author)
    except RecordNotFound:
        raise HTTPException(404, "no such revision") from None
    return record_out(rt.record_changed(rec))
