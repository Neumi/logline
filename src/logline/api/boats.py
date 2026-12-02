"""Boat setups: files in the library (``storage/library.py``); each can be exported as
its TOML file and imported from one."""

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import ValidationError

from logline.api.deps import AuthorDep, RuntimeDep
from logline.core.boats import BoatSetup
from logline.storage.library import from_toml, to_toml

router = APIRouter(prefix="/api")


@router.get("/boats")
async def list_boats(rt: RuntimeDep) -> list[BoatSetup]:
    return rt.boats


@router.get("/boats/library")
async def library_info(rt: RuntimeDep) -> dict[str, Any]:
    """Where the library is, and files that could not be read."""
    return {
        "dir": str(rt.library.boats.dir.resolve()),
        "problems": rt.library.problems(),
        "active": rt.nav_settings.active_boat,
    }


@router.post("/boats/reload", status_code=204)
async def reload_boats(rt: RuntimeDep) -> Response:
    """Read the library folder again (after a git pull or files copied in)."""
    await rt.reload_library()
    return Response(status_code=204)


@router.get("/boats/{boat_id}")
async def get_boat(rt: RuntimeDep, boat_id: str) -> BoatSetup:
    return rt.boat(boat_id)


@router.post("/boats", status_code=201)
async def create_boat(rt: RuntimeDep, author: AuthorDep, body: BoatSetup) -> BoatSetup:
    await rt.save_boat(body, author, new=True)
    return body


@router.put("/boats/{boat_id}")
async def update_boat(
    rt: RuntimeDep, author: AuthorDep, boat_id: str, body: BoatSetup
) -> BoatSetup:
    if body.id != boat_id:
        raise HTTPException(422, "the id cannot be changed (it is the file name)")
    await rt.save_boat(body, author, new=False)
    return body


@router.delete("/boats/{boat_id}", status_code=204)
async def delete_boat(rt: RuntimeDep, author: AuthorDep, boat_id: str) -> Response:
    await rt.delete_boat(boat_id, author)
    return Response(status_code=204)


@router.get("/boats/{boat_id}/export.toml")
async def export_boat(rt: RuntimeDep, boat_id: str) -> Response:
    return Response(
        to_toml(rt.boat(boat_id), "boat setup", rt.author),
        media_type="application/toml",
        headers={"Content-Disposition": f'attachment; filename="{boat_id}.toml"'},
    )


@router.post("/boats/import", status_code=201)
async def import_boat(
    request: Request, rt: RuntimeDep, author: AuthorDep, id: str, replace: bool = False
) -> BoatSetup:
    """Body: the TOML file. ``id``: the new file name (usually the uploaded file's)."""
    text = (await request.body()).decode("utf-8", "replace")
    try:
        boat = from_toml(BoatSetup, text, id)
    except ValidationError as e:
        raise HTTPException(422, e.errors(include_url=False, include_context=False)) from None
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    boat = boat.model_copy(update={"id": id})
    exists = any(b.id == id for b in rt.boats)
    if exists and not replace:
        raise HTTPException(409, f"a boat with id {id!r} exists: import with replace")
    await rt.save_boat(boat, author, new=not exists)
    return boat
