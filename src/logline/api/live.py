"""Live WebSocket feed.

On connect the client gets a ``hello`` with server time, latest values, health and the
navigation state, then ``batch`` messages of ``{"topic", "data"}`` items. Items are
batched to keep per-message overhead low; a client that falls behind loses its oldest
items rather than slowing anything else down.
"""

import json
import logging
from typing import Any

from fastapi import APIRouter, WebSocket

from logline.core.bus import (
    TOPIC_AIS,
    TOPIC_HEALTH,
    TOPIC_NAV,
    TOPIC_RECORD,
    TOPIC_SAMPLE,
    TOPIC_SETTINGS,
    TOPIC_SONAR,
)
from logline.core.clock import isoformat, utc_now
from logline.core.model import Sample
from logline.core.runtime import Runtime

log = logging.getLogger(__name__)

router = APIRouter()

MAX_BATCH = 500
QUEUE_SIZE = 5000


def _encode(item: object) -> Any:
    if isinstance(item, Sample):
        return item.to_dict()
    return item


@router.websocket("/ws/live")
async def live(ws: WebSocket) -> None:
    runtime: Runtime = ws.app.state.runtime
    await ws.accept()
    # The health topic publishes every second, so a dead client is noticed quickly
    # by the failing send below even if no data is flowing.
    with runtime.bus.subscribe(
        TOPIC_SAMPLE,
        TOPIC_HEALTH,
        TOPIC_NAV,
        TOPIC_SETTINGS,
        TOPIC_RECORD,
        TOPIC_AIS,
        maxsize=QUEUE_SIZE,
    ) as sub:
        try:
            await ws.send_text(
                json.dumps(
                    {
                        "type": "hello",
                        "server_time": isoformat(utc_now()),
                        "latest": runtime.latest.to_dict(),
                        "health": runtime.health_report(),
                        "nav": runtime.nav.state,
                        "ais": runtime.ais_state,
                    }
                )
            )
            while True:
                first = await sub.get()
                items = [first, *sub.get_nowait_many(MAX_BATCH - 1)]
                payload = {
                    "type": "batch",
                    "server_time": isoformat(utc_now()),
                    "items": [{"topic": t, "data": _encode(d)} for t, d in items],
                }
                await ws.send_text(json.dumps(payload))
        except Exception as e:  # disconnects surface as various exception types
            log.debug("websocket client gone: %s", e)


SONAR_HISTORY = 900  # lines per sonar sent on connect


@router.websocket("/ws/sonar")
async def sonar(ws: WebSocket) -> None:
    """The sonars' echo lines (core/sonar.py): first ``{"type": "hello", "lines": […]}``
    with the recent ones, then ``{"type": "lines", "lines": […]}`` as they come."""
    runtime: Runtime = ws.app.state.runtime
    await ws.accept()
    with runtime.bus.subscribe(TOPIC_SONAR, maxsize=QUEUE_SIZE) as sub:
        try:
            hello = {"type": "hello", "server_time": isoformat(utc_now()),
                     "lines": runtime.sonar.recent(SONAR_HISTORY)}  # fmt: skip
            await ws.send_text(json.dumps(hello))
            while True:
                first = await sub.get()
                items = [first, *sub.get_nowait_many(MAX_BATCH - 1)]
                await ws.send_text(json.dumps({"type": "lines", "lines": [d for _, d in items]}))
        except Exception as e:  # disconnects surface as various exception types
            log.debug("sonar websocket client gone: %s", e)
