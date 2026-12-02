"""Nautical charts as map layers: the interface every chart format implements.

Chart files go into ``<data_dir>/charts/`` (sub-folders are fine). On start and on
"Rescan" (Settings → Map & charts) every file is offered to the chart providers; the
first that claims it describes it (``ChartInfo``) and serves it as XYZ tiles
(``/api/charts/<id>/tiles/{z}/{x}/{y}``, Web Mercator, 256 px). The plotter adds every
chart that is ``ready`` as a layer.

Built in:

* ``mbtiles``: raster MBTiles (PNG/JPEG/WebP), e.g. converted from KAP or ENC with
  OpenCPN, GDAL or a chart shop's export. Served as they are.
* ``s57``, ``s63``, ``kap``: recognised and listed, not rendered yet
  (``status = "unsupported"``). They are the place to plug a renderer in: an S-57 cell
  reader + S-52 portrayal, an S-63 decrypter (needs the user permit), a BSB/KAP raster
  reader with its georeference.

A third-party package adds a format through the ``logline.charts`` entry point group
with a ``ChartProvider`` subclass (see plugins.py).
"""

import logging
import re
import sqlite3
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterable
from pathlib import Path
from typing import ClassVar, Literal

from pydantic import BaseModel

log = logging.getLogger(__name__)

ChartStatus = Literal["ready", "unsupported", "error"]


class ChartInfo(BaseModel):
    id: str
    name: str
    format: str  # the provider's ``format``
    path: str  # relative to the charts folder
    status: ChartStatus
    message: str = ""
    kind: Literal["raster", "vector"] = "raster"
    bounds: tuple[float, float, float, float] | None = None  # west, south, east, north
    minzoom: int = 0
    maxzoom: int = 18
    tile_format: str = "png"


class ChartProvider(ABC):
    """One chart file (or cell) of one format."""

    format: ClassVar[str]
    label: ClassVar[str]
    extensions: ClassVar[tuple[str, ...]] = ()

    def __init__(self, path: Path, chart_id: str, rel: str) -> None:
        self.path = path
        self.id = chart_id
        self.rel = rel

    @classmethod
    def claims(cls, path: Path) -> bool:
        """Whether this provider reads the file (by default: by its extension)."""
        return path.suffix.lower() in cls.extensions

    @abstractmethod
    def info(self) -> ChartInfo: ...

    def tile(self, z: int, x: int, y: int) -> tuple[bytes, str] | None:
        """(image bytes, media type) of an XYZ tile, None where the chart has none."""
        return None

    def close(self) -> None:  # noqa: B027 (optional hook)
        """Release open files."""


# --- MBTiles (raster) ---------------------------------------------------------------

_MEDIA = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp"}


class MBTilesChart(ChartProvider):
    """Raster MBTiles (SQLite: ``metadata`` + ``tiles`` in TMS rows)."""

    format = "mbtiles"
    label = "MBTiles (raster)"
    extensions = (".mbtiles",)

    def __init__(self, path: Path, chart_id: str, rel: str) -> None:
        super().__init__(path, chart_id, rel)
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.Lock()
        self._info: ChartInfo | None = None

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            uri = f"file:{self.path}?mode=ro"
            self._conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        return self._conn

    def info(self) -> ChartInfo:
        if self._info is not None:
            return self._info
        try:
            with self._lock:
                meta = dict(self._db().execute("SELECT name, value FROM metadata").fetchall())
                zooms = self._db().execute("SELECT MIN(zoom_level), MAX(zoom_level) FROM tiles")
                zmin, zmax = zooms.fetchone()
        except sqlite3.Error as e:
            return ChartInfo(
                id=self.id,
                name=self.path.stem,
                format=self.format,
                path=self.rel,
                status="error",
                message=f"not a readable MBTiles file: {e}",
            )
        fmt = str(meta.get("format", "png")).lower()
        status: ChartStatus = "ready"
        message = ""
        if fmt == "pbf":
            status, message = "unsupported", "vector MBTiles (pbf) are not rendered yet"
        bounds = None
        try:
            west, south, east, north = (float(v) for v in str(meta["bounds"]).split(","))
            bounds = (west, south, east, north)
        except (KeyError, ValueError):
            pass
        self._info = ChartInfo(
            id=self.id,
            name=str(meta.get("name") or self.path.stem),
            format=self.format,
            path=self.rel,
            status=status,
            message=message,
            kind="vector" if fmt == "pbf" else "raster",
            bounds=bounds,
            minzoom=int(meta.get("minzoom", zmin if zmin is not None else 0)),
            maxzoom=int(meta.get("maxzoom", zmax if zmax is not None else 18)),
            tile_format=fmt,
        )
        return self._info

    def tile(self, z: int, x: int, y: int) -> tuple[bytes, str] | None:
        info = self.info()
        if info.status != "ready":
            return None
        tms_y = (1 << z) - 1 - y
        with self._lock:
            row = (
                self._db()
                .execute(
                    "SELECT tile_data FROM tiles"
                    " WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                    (z, x, tms_y),
                )
                .fetchone()
            )
        if row is None:
            return None
        return bytes(row[0]), _MEDIA.get(info.tile_format, "application/octet-stream")

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


# --- recognised, not rendered yet -----------------------------------------------------


class _Placeholder(ChartProvider):
    message: ClassVar[str]
    kind: ClassVar[Literal["raster", "vector"]] = "vector"

    def info(self) -> ChartInfo:
        return ChartInfo(
            id=self.id,
            name=self.path.stem,
            format=self.format,
            path=self.rel,
            status="unsupported",
            message=self.message,
            kind=self.kind,
        )


def _s63_folder(path: Path) -> bool:
    """An S-63 exchange set: encrypted cells next to a PERMIT.TXT / SERIAL.ENC."""
    return any((p / name).exists() for p in path.parents for name in ("PERMIT.TXT", "SERIAL.ENC"))


class S63Chart(_Placeholder):
    format = "s63"
    label = "S-63 (encrypted ENC)"
    extensions = (".000",)
    message = "S-63 cells need decryption with a user permit: not supported yet"

    @classmethod
    def claims(cls, path: Path) -> bool:
        return super().claims(path) and _s63_folder(path)


class S57Chart(_Placeholder):
    format = "s57"
    label = "S-57 (ENC cell)"
    extensions = (".000",)
    message = "S-57 vector charts (with S-52 symbols) are not rendered yet"


class KapChart(_Placeholder):
    format = "kap"
    label = "BSB/KAP (raster)"
    extensions = (".kap",)
    kind = "raster"
    message = "BSB/KAP raster charts are not read yet: convert to MBTiles (e.g. with GDAL)"


BUILTIN_PROVIDERS: list[type[ChartProvider]] = [MBTilesChart, S63Chart, S57Chart, KapChart]


# --- the charts folder -----------------------------------------------------------------


def _chart_id(rel: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", rel.lower()).strip("-")[:120] or "chart"


class ChartLibrary:
    def __init__(self, root: Path, providers: Iterable[type[ChartProvider]]) -> None:
        self.root = root
        self.providers = list(providers)
        self._charts: dict[str, ChartProvider] = {}

    def scan(self) -> list[ChartInfo]:
        """Read the folder again; returns what was found."""
        self.close()
        found: dict[str, ChartProvider] = {}
        if self.root.is_dir():
            for path in sorted(p for p in self.root.rglob("*") if p.is_file()):
                cls = next((c for c in self.providers if c.claims(path)), None)
                if cls is None:
                    continue
                rel = path.relative_to(self.root).as_posix()
                cid = _chart_id(rel)
                while cid in found:
                    cid += "-x"
                try:
                    found[cid] = cls(path, cid, rel)
                except Exception:
                    log.exception("chart %s: provider %s failed", rel, cls.format)
        self._charts = found
        return self.list()

    def list(self) -> list[ChartInfo]:
        return [c.info() for c in self._charts.values()]

    def get(self, chart_id: str) -> ChartProvider | None:
        return self._charts.get(chart_id)

    def close(self) -> None:
        for c in self._charts.values():
            c.close()
        self._charts = {}
