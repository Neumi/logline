"""Source management and debugging API.

Config errors (unknown kind, bad options …) become 422 with a readable message,
unknown sources 404, changes in replay mode 409 — see the handlers in ``app.py``.
"""

import asyncio
import inspect
from typing import Annotated, Any

from fastapi import APIRouter, Query, Response

from logline.api.deps import AuthorDep, RuntimeDep
from logline.config import SourceConfig, dump_sources_toml
from logline.sources.serialports import list_serial_ports

router = APIRouter(prefix="/api")


def _describe(cls: type[Any]) -> dict[str, Any]:
    return {
        "doc": inspect.cleandoc(cls.__doc__) if cls.__doc__ else "",  # own docstring only
        "title": getattr(cls, "title", ""),
        "schema": cls.Options.model_json_schema(),
    }


def _source_order(sources: dict[str, type[Any]]) -> list[tuple[str, type[Any]]]:
    order = list(sources)
    return sorted(sources.items(), key=lambda kc: (
        kc[0].startswith("sim-"), order.index(kc[0]) if kc[0].startswith("sim-") else 0, kc[0]
    ))  # fmt: skip


@router.get("/plugins")
async def plugins(rt: RuntimeDep) -> dict[str, Any]:
    """Available source kinds and parsers with JSON schemas of their options (for forms)."""
    return {
        # real connections by name, then the simulated devices in the order they are
        # registered (as on board: GPS, compass, echo sounder, …)
        "sources": {k: _describe(c) for k, c in _source_order(rt.registry.sources)},
        "parsers": {k: _describe(c) for k, c in sorted(rt.registry.parsers.items())},
        "source_config_schema": SourceConfig.model_json_schema(),
    }


@router.get("/serial-ports")
async def serial_ports() -> list[dict[str, Any]]:
    """The serial ports of this computer, for the port pickers (empty without pyserial)."""
    return await asyncio.to_thread(list_serial_ports)


@router.get("/sources")
async def list_sources(rt: RuntimeDep) -> list[dict[str, Any]]:
    return [
        {
            "config": p.config.model_dump(mode="json"),
            "status": rt.source_summary(p),
        }
        for p in (rt.pipeline(c.name) for c in rt.source_configs())
    ]


@router.get("/sources/export.toml")
async def export_sources(rt: RuntimeDep) -> Response:
    text = "# Exported from Logline — paste into your config file.\n\n"
    text += dump_sources_toml(rt.source_configs())
    return Response(
        text,
        media_type="application/toml",
        headers={"Content-Disposition": 'attachment; filename="sources.toml"'},
    )


@router.post("/sources/validate")
async def validate_source(rt: RuntimeDep, body: SourceConfig) -> dict[str, bool]:
    rt.validate_source(body)
    return {"ok": True}


@router.post("/sources", status_code=201)
async def add_source(rt: RuntimeDep, author: AuthorDep, body: SourceConfig) -> dict[str, Any]:
    await rt.add_source(body, author)
    return body.model_dump(mode="json")


@router.get("/sources/{name}")
async def get_source(rt: RuntimeDep, name: str) -> dict[str, Any]:
    p = rt.pipeline(name)
    return {
        "config": p.config.model_dump(mode="json"),
        "status": rt.source_summary(p),
        "channels": rt.channels_of(name),
    }


@router.put("/sources/{name}")
async def update_source(
    rt: RuntimeDep, author: AuthorDep, name: str, body: SourceConfig
) -> dict[str, Any]:
    await rt.update_source(name, body, author)
    return body.model_dump(mode="json")


@router.delete("/sources/{name}", status_code=204)
async def delete_source(rt: RuntimeDep, author: AuthorDep, name: str) -> Response:
    await rt.remove_source(name, author)
    return Response(status_code=204)


@router.post("/sources/{name}/restart", status_code=204)
async def restart_source(rt: RuntimeDep, name: str) -> Response:
    await rt.restart_source(name)
    return Response(status_code=204)


@router.get("/sources/{name}/messages")
async def source_messages(
    rt: RuntimeDep, name: str, limit: Annotated[int, Query(ge=1, le=1000)] = 100
) -> list[dict[str, Any]]:
    """Most recent raw messages (newest first) with the parse outcome of each."""
    traces = list(rt.pipeline(name).traces)[-limit:]
    return [t.to_dict() for t in reversed(traces)]
