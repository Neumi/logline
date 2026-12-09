from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

from logline import __version__
from logline.api import (
    bathy,
    boats,
    charts,
    gis,
    history,
    live,
    mapdata,
    nav,
    seamarks,
    sources,
    system,
    waypoints,
)
from logline.config import ConfigError
from logline.core.runtime import ReadOnlyError, Runtime, SetupNotFound, SourceNotFound

STATIC_DIR = Path(__file__).resolve().parent.parent / "web" / "static"
WORLD_BASEMAP = STATIC_DIR / "vendor" / "naturalearth" / "world-50m.json.gz"

# URL → HTML file. Each page is plain HTML + an ES module, sharing common.js.
PAGES = {
    "/": "index.html",  # the chart plotter
    "/instruments": "instruments.html",
    "/sonar": "sonar.html",
    "/routes": "routes.html",
    "/data": "data.html",
    "/settings/sources": "sources.html",
    "/settings/boat": "boats.html",
    "/settings/map": "mapsettings.html",
}
REDIRECTS = {"/settings": "/settings/sources", "/sources": "/settings/sources"}


class AppFiles(StaticFiles):
    """The app's JS/CSS: the browser revalidates on every load, so after an update it
    never runs old and new modules together."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers.setdefault("Cache-Control", "no-cache")
        return response


def create_app(runtime: Runtime) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await runtime.start()
        try:
            yield
        finally:
            await runtime.stop()

    app = FastAPI(title="Logline", version=__version__, lifespan=lifespan)
    app.state.runtime = runtime
    for module in (
        system,
        sources,
        nav,
        boats,
        waypoints,
        mapdata,
        history,
        gis,
        bathy,
        charts,
        seamarks,
    ):
        app.include_router(module.router)
    app.include_router(live.router)

    @app.get("/basemap/world.json", include_in_schema=False)
    async def world_basemap() -> FileResponse:
        """The built-in map background: land, lakes, borders and depth bands of the world
        (Natural Earth, public domain), stored gzipped. Works offline."""
        return FileResponse(
            WORLD_BASEMAP,
            media_type="application/json",
            headers={"Content-Encoding": "gzip", "Cache-Control": "no-cache"},
        )

    app.mount("/static", AppFiles(directory=STATIC_DIR), name="static")
    # Raster maps, e.g. from QGIS "Generate XYZ tiles (Directory)":
    # tile URL /tiles/<name>/{z}/{x}/{y}.png
    tiles = runtime.config.storage.data_dir / "tiles"
    tiles.mkdir(parents=True, exist_ok=True)
    app.mount("/tiles", StaticFiles(directory=tiles), name="tiles")

    @app.exception_handler(ConfigError)
    async def config_error(request: Request, exc: ConfigError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(SourceNotFound)
    async def not_found(request: Request, exc: SourceNotFound) -> JSONResponse:
        return JSONResponse({"detail": f"source {exc.args[0]!r} not found"}, status_code=404)

    @app.exception_handler(SetupNotFound)
    async def setup_not_found(request: Request, exc: SetupNotFound) -> JSONResponse:
        return JSONResponse({"detail": f"{exc.args[0]} not found"}, status_code=404)

    @app.exception_handler(ReadOnlyError)
    async def read_only(request: Request, exc: ReadOnlyError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    for url, filename in PAGES.items():
        app.add_api_route(url, _page(filename), include_in_schema=False)
    for url, target in REDIRECTS.items():
        app.add_api_route(url, _redirect(target), include_in_schema=False)

    return app


def _page(filename: str):  # type: ignore[no-untyped-def]
    async def page() -> FileResponse:
        return FileResponse(STATIC_DIR / filename, headers={"Cache-Control": "no-cache"})

    return page


def _redirect(target: str):  # type: ignore[no-untyped-def]
    async def redirect() -> RedirectResponse:
        return RedirectResponse(target)

    return redirect
