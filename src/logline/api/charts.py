"""Nautical charts from ``<data_dir>/charts`` as map layers (core/chartlayers.py)."""

import asyncio
import base64
from typing import Any

from fastapi import APIRouter, HTTPException, Response

from logline.api.deps import RuntimeDep
from logline.core.bus import TOPIC_SETTINGS
from logline.core.chartlayers import ChartInfo

router = APIRouter(prefix="/api")

# where a chart has no tile: a transparent 1x1 PNG (no broken-image noise in the browser)
EMPTY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


@router.get("/charts")
async def list_charts(rt: RuntimeDep) -> dict[str, Any]:
    return {
        "dir": str(rt.charts.root.resolve()),
        "formats": [{"format": c.format, "label": c.label} for c in rt.registry.charts.values()],
        "charts": [c.model_dump() for c in rt.charts.list()],
    }


@router.post("/charts/rescan")
async def rescan_charts(rt: RuntimeDep) -> list[ChartInfo]:
    """Read the charts folder again (after copying charts in)."""
    found = await asyncio.to_thread(rt.charts.scan)
    rt.bus.publish(TOPIC_SETTINGS, {"doc": "charts"})
    return found


@router.get("/charts/{chart_id}/tiles/{z}/{x}/{y}")
async def chart_tile(rt: RuntimeDep, chart_id: str, z: int, x: int, y: str) -> Response:
    chart = rt.charts.get(chart_id)
    if chart is None:
        raise HTTPException(404, "chart not found")
    try:
        yi = int(y.split(".", 1)[0])  # Leaflet may ask for "12.png"
    except ValueError:
        raise HTTPException(404, "no such tile") from None
    if not (0 <= z <= 24 and 0 <= x < (1 << z) and 0 <= yi < (1 << z)):
        raise HTTPException(404, "no such tile")
    tile = await asyncio.to_thread(chart.tile, z, x, yi)
    if tile is None:
        return Response(EMPTY_PNG, media_type="image/png")
    data, media = tile
    return Response(data, media_type=media, headers={"Cache-Control": "max-age=3600"})
