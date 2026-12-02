"""Info, health and latest values."""

from typing import Any

from fastapi import APIRouter

from logline import __version__
from logline.api.deps import RuntimeDep
from logline.core.clock import isoformat, utc_now

router = APIRouter(prefix="/api")


@router.get("/info")
async def info(rt: RuntimeDep) -> dict[str, Any]:
    boat = rt.active_boat
    return {
        "version": __version__,
        "server_time": isoformat(utc_now()),
        "mode": "replay" if rt.replay else "live",
        "user": rt.author,
        "boat": boat.model_dump() if boat else None,
    }


@router.get("/health")
async def health(rt: RuntimeDep) -> dict[str, Any]:
    return rt.health_report()


@router.get("/latest")
async def latest(rt: RuntimeDep) -> dict[str, Any]:
    return rt.latest.to_dict()
