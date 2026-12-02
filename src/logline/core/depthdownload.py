"""Depth grids for a chosen area from open online services (Settings → Map & GIS).

Each source turns an area (south, west, north, east in degrees, WGS 84) and a cell size
into one GeoTIFF request; the file is then imported like an uploaded depth grid
(api/bathy.py). All return elevation (seafloor negative), float32, EPSG:4326.

    emodnet  EMODnet Bathymetry DTM, Europe, 1/16 arc-minute (~115 m), CC BY 4.0.
             WCS 2.0 GetCoverage; coarser via ``scalefactor``.
    gmrt     GMRT (Lamont-Doherty), world: ship multibeam where mapped (down to ~50 m),
             elsewhere GEBCO. GridServer; ``resolution`` = cells across, a power of 2.
    etopo    NOAA NCEI global DEM mosaic (ETOPO 2022, 15 arc-seconds, ~450 m; finer along
             some coasts), public domain. ArcGIS ImageServer exportImage at an exact size.
"""

import math
from dataclasses import dataclass
from urllib.parse import urlencode

from pydantic import BaseModel, Field, model_validator

M_PER_DEG_LAT = 110_574.0
M_PER_DEG_LON = 111_320.0  # at the equator; times cos(latitude)
MAX_CELLS = 16_000_000  # per download: ~64 MB as float32 (imports take up to 200 MB)


@dataclass(frozen=True)
class DepthSource:
    id: str
    name: str
    region: str
    native_m: float  # finest cell size offered, metres
    credit: str
    license: str
    info_url: str
    # where it has data, [[south, west], [north, east]]; None = the whole world
    coverage: tuple[tuple[float, float], tuple[float, float]] | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "region": self.region,
            "native_m": self.native_m,
            "credit": self.credit,
            "license": self.license,
            "info_url": self.info_url,
            "coverage": self.coverage,
        }


EMODNET_STEP = 1 / 960  # degrees: 1/16 arc-minute
GMRT_STEP_X_RES = 0.5666  # degrees: GMRT's longitude step times its "resolution"
SOURCES: dict[str, DepthSource] = {
    s.id: s
    for s in (
        DepthSource(
            "emodnet",
            "EMODnet Bathymetry DTM",
            "Europe",
            115.0,
            "EMODnet Bathymetry Consortium",
            "CC BY 4.0",
            "https://emodnet.ec.europa.eu/en/bathymetry",
            ((15.0, -36.0), (90.0, 43.0)),
        ),
        DepthSource(
            "gmrt",
            "GMRT (Global Multi-Resolution Topography)",
            "World",
            50.0,
            "GMRT, Lamont-Doherty Earth Observatory",
            "CC BY 4.0",
            "https://www.gmrt.org",
        ),
        DepthSource(
            "etopo",
            "NOAA ETOPO 2022 (global DEM mosaic)",
            "World",
            450.0,
            "NOAA National Centers for Environmental Information",
            "public domain",
            "https://www.ncei.noaa.gov/products/etopo-global-relief-model",
        ),
    )
}


class DownloadRequest(BaseModel):
    source: str
    south: float = Field(ge=-90, le=90)
    north: float = Field(ge=-90, le=90)
    west: float = Field(ge=-180, le=180)
    east: float = Field(ge=-180, le=180)
    cell_m: float = Field(gt=0, le=100_000)
    name: str = Field(default="", max_length=100)

    @model_validator(mode="after")
    def _check(self) -> "DownloadRequest":
        if self.source not in SOURCES:
            raise ValueError(f"unknown source {self.source!r}")
        if self.north <= self.south:
            raise ValueError("north must be north of south")
        if self.east <= self.west:
            raise ValueError("east must be east of west (an area across 180° needs two downloads)")
        return self


def grid_size(r: DownloadRequest) -> tuple[int, int]:
    """Columns and rows at the requested cell size (not finer than the source)."""
    cell = max(r.cell_m, SOURCES[r.source].native_m)
    if r.source == "emodnet":  # cells square in degrees: narrower than tall away from the equator
        step = EMODNET_STEP * cell / SOURCES["emodnet"].native_m
        return max(1, round((r.east - r.west) / step)), max(1, round((r.north - r.south) / step))
    mid = math.radians((r.south + r.north) / 2)
    width_m = (r.east - r.west) * M_PER_DEG_LON * max(math.cos(mid), 0.01)
    height_m = (r.north - r.south) * M_PER_DEG_LAT
    return max(1, math.ceil(width_m / cell)), max(1, math.ceil(height_m / cell))


def check(r: DownloadRequest) -> None:
    """ValueError when the area is too large or outside the source's coverage."""
    cols, rows = grid_size(r)
    if cols * rows > MAX_CELLS:
        raise ValueError(
            f"{cols:,} x {rows:,} cells is too large (max {MAX_CELLS:,}): "
            "choose a larger cell size or a smaller area"
        )
    src = SOURCES[r.source]
    if (cov := src.coverage) and (
        r.north <= cov[0][0] or r.south >= cov[1][0] or r.east <= cov[0][1] or r.west >= cov[1][1]
    ):
        raise ValueError(f"{src.name} has no data there ({src.region} only)")


def url(r: DownloadRequest) -> str:
    cols, rows = grid_size(r)
    if r.source == "emodnet":
        scale = min(1.0, rows / ((r.north - r.south) / EMODNET_STEP))  # both axes alike
        q = [
            ("service", "WCS"),
            ("version", "2.0.1"),
            ("request", "GetCoverage"),
            ("coverageId", "emodnet__mean"),
            ("format", "image/tiff"),
            ("subset", f"Lat({r.south},{r.north})"),
            ("subset", f"Long({r.west},{r.east})"),
        ]
        if scale < 0.999:
            q.append(("scalefactor", f"{scale:.6f}"))
        return "https://ows.emodnet-bathymetry.eu/wcs?" + urlencode(q)
    if r.source == "gmrt":
        # GMRT's resolution r: longitude step GMRT_STEP_X_RES / r degrees, cells square in
        # metres (measured: r = 256 → 0.002213°, 239 m at 14° N, 144 m at 54° N)
        cell = max(r.cell_m, SOURCES["gmrt"].native_m)
        mid = math.radians((r.south + r.north) / 2)
        res_m = GMRT_STEP_X_RES * M_PER_DEG_LON * max(math.cos(mid), 0.01)  # at r = 1
        across = 2 ** min(13, max(1, round(math.log2(res_m / cell))))
        q = [
            ("north", str(r.north)),
            ("west", str(r.west)),
            ("east", str(r.east)),
            ("south", str(r.south)),
            ("layer", "topo"),
            ("format", "geotiff"),
            ("resolution", str(across)),
        ]
        return "https://www.gmrt.org/services/GridServer?" + urlencode(q)
    q = [
        ("bbox", f"{r.west},{r.south},{r.east},{r.north}"),
        ("bboxSR", "4326"),
        ("imageSR", "4326"),
        ("size", f"{cols},{rows}"),
        ("format", "tiff"),
        ("pixelType", "F32"),
        ("interpolation", "RSP_BilinearInterpolation"),
        ("f", "image"),
    ]
    base = (
        "https://gis.ngdc.noaa.gov/arcgis/rest/services/DEM_mosaics/DEM_global_mosaic/ImageServer"
    )
    return f"{base}/exportImage?" + urlencode(q)


def default_name(r: DownloadRequest) -> str:
    def lat(v: float) -> str:
        return f"{abs(v):.2f}°{'N' if v >= 0 else 'S'}"

    def lon(v: float) -> str:
        return f"{abs(v):.2f}°{'E' if v >= 0 else 'W'}"

    short = {"emodnet": "EMODnet", "gmrt": "GMRT", "etopo": "ETOPO"}[r.source]
    return f"{short} {lat(r.south)} to {lat(r.north)}, {lon(r.west)} to {lon(r.east)}"
