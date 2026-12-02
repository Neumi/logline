"""The boat: setups in the library and the navigation settings of this installation.

* **Boat setups** (``BoatSetup``): dimensions, hull shape, where the GPS antenna and the
  depth transducer sit, and which channels carry the boat's navigation data. One TOML
  file each in the library (``storage/library.py``), to share and keep in git.
* **Navigation settings** (``NavSettings``, ``<data_dir>/settings/nav.json``): the boat
  in use, the map background, track length, waypoint arrival and the shallow alarm.

The map and the instruments don't know about sources: they read the navigation state
(core/nav.py) built from the channels named here, e.g. position from ``nmea.lat`` /
``nmea.lon`` (one multiplexer feeding everything, the usual set-up) and depth from
``nmea.depth_below_transducer``. A leading ``-`` negates
a channel.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

BOAT_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"
OSM_TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
OPENSEAMAP_SEAMARKS = "https://tiles.openseamap.org/seamark/{z}/{x}/{y}.png"

HullShape = Literal["monohull", "catamaran", "trimaran", "motor", "dinghy"]
BoatKind = Literal["sail", "motor"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Offset(_Strict):
    """Position on the boat relative to the reference point (midships, on the centreline,
    at the waterline): metres forward, to starboard and down."""

    forward: float = 0.0
    starboard: float = 0.0
    down: float = 0.0


class BoatChannels(_Strict):
    """Where the boat's navigation data comes from (``source.field``). None: not
    available."""

    lat: str | None = "nmea.lat"
    lon: str | None = "nmea.lon"
    cog: str | None = "nmea.cog"  # course over ground, degrees true
    sog: str | None = "nmea.sog"  # speed over ground, knots
    heading: str | None = "nmea.heading"  # degrees true
    stw: str | None = "nmea.stw"  # speed through water (log), knots
    # depth below the transducer (DBT, DPT); the depth under the keel is worked out from
    # the transducer depth and the draft
    depth: str | None = "nmea.depth_below_transducer"
    wind_angle: str | None = "nmea.wind_angle"  # apparent, degrees from the bow, 0-360
    wind_speed: str | None = "nmea.wind_speed"  # apparent, knots
    water_temp: str | None = "nmea.water_temp"  # °C


class BoatSetup(_Strict):
    id: str = Field(pattern=BOAT_ID_PATTERN)
    name: str = Field(min_length=1, max_length=100)
    kind: BoatKind = "sail"
    hull: HullShape = "monohull"
    length: float = Field(default=10.0, gt=0, le=100, description="length over all, m")
    beam: float = Field(default=3.4, gt=0, le=40, description="m")
    draft: float = Field(default=1.8, ge=0, le=15, description="m")
    air_draft: float | None = Field(default=None, ge=0, le=100, description="m, masthead")
    color: str = Field(default="#f2f2f2", pattern=r"^#[0-9a-fA-F]{6}$")
    gnss_offset: Offset = Field(default_factory=Offset, description="GPS antenna")
    transducer_offset: Offset = Field(
        default_factory=lambda: Offset(down=0.5), description="depth transducer"
    )
    channels: BoatChannels = Field(default_factory=BoatChannels)
    mmsi: str = Field(default="", max_length=9, pattern=r"^[0-9]*$")
    call_sign: str = Field(default="", max_length=16)
    notes: str = ""


def _boat(
    id: str, name: str, kind: BoatKind, hull: HullShape, length: float, beam: float, draft: float
) -> BoatSetup:
    return BoatSetup(
        id=id,
        name=name,
        kind=kind,
        hull=hull,
        length=length,
        beam=beam,
        draft=draft,
        gnss_offset=Offset(forward=-length / 2 + 0.5, down=-1.5),
        transducer_offset=Offset(forward=length / 8, down=min(draft * 0.4, 0.6)),
        notes="Typical dimensions: set length, beam, draft and the offsets for your boat.",
    )


DEFAULT_BOATS: list[BoatSetup] = [
    _boat("sailboat", "Sailing yacht (10 m)", "sail", "monohull", 10.0, 3.4, 1.8),
    _boat("catamaran", "Sailing catamaran (12 m)", "sail", "catamaran", 12.0, 6.6, 1.2),
    _boat("motorboat", "Motor cruiser (9 m)", "motor", "motor", 9.0, 3.0, 0.9),
]


class NavSettings(_Strict):
    active_boat: str = Field(default="sailboat", pattern=BOAT_ID_PATTERN)
    tile_url: str = Field(
        default=OSM_TILES,
        description="XYZ tile URL; empty = the built-in world map. Point to a local tile "
        "server or a tile set in <data_dir>/tiles when offline.",
    )
    seamarks: bool = Field(default=True, description="OpenSeaMap seamarks over the background")
    max_age_s: float = Field(default=10.0, gt=0, description="older values count as missing")
    track_minutes: int = Field(default=24 * 60, ge=1, le=7 * 24 * 60)
    arrival_radius_nm: float = Field(default=0.05, gt=0, le=5, description="waypoint reached")
    shallow_alarm_m: float = Field(default=1.0, ge=0, le=100, description="depth under keel")
    heading_line_minutes: float = Field(
        default=6.0, ge=0, le=120, description="length of the COG line: where the boat is then"
    )
