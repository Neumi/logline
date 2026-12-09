"""Navigation state, the boat's live track and the navigation settings."""

from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Query

from logline.api.deps import AuthorDep, RuntimeDep
from logline.core.boats import NavSettings
from logline.core.clock import utc_now

router = APIRouter(prefix="/api")


@router.get("/nav/settings")
async def get_nav_settings(rt: RuntimeDep) -> NavSettings:
    return rt.nav_settings


@router.put("/nav/settings")
async def put_nav_settings(rt: RuntimeDep, author: AuthorDep, body: NavSettings) -> NavSettings:
    await rt.set_nav_settings(body, author)
    return rt.nav_settings


@router.get("/nav/state")
async def nav_state(rt: RuntimeDep) -> dict[str, Any]:
    return rt.nav.state


@router.get("/ais")
async def ais_targets(rt: RuntimeDep) -> list[dict[str, Any]]:
    """The AIS targets around, nearest first, with range, bearing, CPA and TCPA."""
    return rt.update_ais()


@router.get("/nav/track")
async def nav_track(
    rt: RuntimeDep, minutes: Annotated[int, Query(ge=1, le=7 * 24 * 60)] = 60
) -> dict[str, Any]:
    """Track points ``[time, lat, lon, sog]`` of the boat (``boat``)."""
    return rt.nav.tracks(utc_now() - timedelta(minutes=minutes))
