"""Channel catalogue and history queries for plots."""

from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query

from logline.api.deps import RuntimeDep
from logline.core.clock import ensure_utc, utc_now

router = APIRouter(prefix="/api")


@router.get("/channels")
async def channels(rt: RuntimeDep) -> list[dict[str, Any]]:
    """All known channels (live or recorded) with their source, colour and latest value."""
    out: dict[str, dict[str, Any]] = {}
    for rec in await rt.history.channels():
        out[rec["channel"]] = {"unit": rec["unit"], "first": rec["first"], "last": rec["last"]}
    for ch, v in rt.latest.to_dict().items():
        out.setdefault(ch, {}).update(
            {
                "unit": v["unit"] or out.get(ch, {}).get("unit"),
                "value": v["value"],
                "received": v["received"],
                "quality": v["quality"],
            }
        )
    result = []
    for ch in sorted(out):
        source, _, field = ch.partition(".")
        result.append(
            {
                "channel": ch,
                "source": source,
                "field": field,
                "color": rt.source_color(source),
                **out[ch],
            }
        )
    return result


@router.get("/history")
async def history(
    rt: RuntimeDep,
    channel: Annotated[list[str], Query(min_length=1, max_length=50)],
    start: datetime | None = None,
    end: datetime | None = None,
    minutes: Annotated[float | None, Query(gt=0, le=60 * 24 * 90)] = None,
    max_points: Annotated[int, Query(ge=10, le=10_000)] = 1000,
    despike: Annotated[list[str], Query(max_length=50)] = [],  # noqa: B006 (FastAPI copies it)
) -> dict[str, Any]:
    """Bucketed history: per channel ``t`` (unix s), ``v`` (avg), ``lo``/``hi`` (min/max).

    Range: ``start``/``end``, or the last ``minutes`` (default 60) up to now.
    ``despike``: channels (of those asked for) without their outliers, as the depth
    in the navigation state (core/despike.py).
    """
    end_t = ensure_utc(end) if end else utc_now()
    start_t = ensure_utc(start) if start else end_t - timedelta(minutes=minutes or 60)
    if start_t >= end_t:
        raise HTTPException(422, "start must be before end")
    return await rt.history.query(channel, start_t, end_t, max_points, frozenset(despike))
