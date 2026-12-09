"""The boat: setups in the library and the navigation settings of this installation.

* **Boat setups** (``BoatSetup``): dimensions, hull shape, where the GPS antenna and the
  depth transducer sit, and which channels carry the boat's navigation data. One TOML
  file each in the library (``storage/library.py``), to share and keep in git.
* **Navigation settings** (``NavSettings``, ``<data_dir>/settings/nav.json``): the boat
  in use, the map background, track length, waypoint arrival and the shallow alarm.

The map and the instruments don't know about sources: they read the navigation state
(core/nav.py) built from the channels named here, e.g. position from ``*.lat`` / ``*.lon``
(from whichever source sends them: one multiplexer feeding everything, or separate devices)
or pinned to one source, e.g. depth from ``nmea.depth_below_transducer``. A leading ``-`` negates
a channel.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

BOAT_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"
WORLD_MAP = "/basemap/world.json"  # the built-in world map (Natural Earth), offline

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
    """Where the boat's navigation data comes from (``source.field``). ``*.field``: from
    whichever source sends it, the first in the list of data sources with a current value
    (separate devices: a GPS, a compass, an echo sounder; core/nav.py any_source). None:
    not available."""

    lat: str | None = "*.lat"
    lon: str | None = "*.lon"
    cog: str | None = "*.cog"  # course over ground, degrees true
    sog: str | None = "*.sog"  # speed over ground, knots
    heading: str | None = "*.heading"  # degrees true
    stw: str | None = "*.stw"  # speed through water (log), knots
    # depth below the transducer (DBT, DPT); the depth under the keel is worked out from
    # the transducer depth and the draft
    depth: str | None = "*.depth_below_transducer"
    wind_angle: str | None = "*.wind_angle"  # apparent, degrees from the bow, 0-360
    wind_speed: str | None = "*.wind_speed"  # apparent, knots
    water_temp: str | None = "*.water_temp"  # °C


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
        default=WORLD_MAP,
        description="the built-in world map (the default), a tile set in <data_dir>/tiles, "
        "or empty (none); no tiles from the internet",
    )

    @model_validator(mode="before")
    @classmethod
    def _no_online_tiles(cls, data: Any) -> Any:
        """Settings from before map tiles from the internet were dropped: the OpenSeaMap
        switch goes, an online background becomes the built-in world map."""
        if isinstance(data, dict):
            data = {k: v for k, v in data.items() if k != "seamarks"}
            if str(data.get("tile_url", "")).lower().startswith(("http:", "https:", "//")):
                data["tile_url"] = WORLD_MAP
        return data

    max_age_s: float = Field(default=10.0, gt=0, description="older values count as missing")
    track_minutes: int = Field(default=24 * 60, ge=1, le=7 * 24 * 60)
    arrival_radius_nm: float = Field(default=0.05, gt=0, le=5, description="waypoint reached")
    shallow_alarm_m: float = Field(default=1.0, ge=0, le=100, description="depth under keel")
    heading_line_minutes: float = Field(
        default=6.0, ge=0, le=120, description="length of the COG line: where the boat is then"
    )
    ais_cpa_nm: float = Field(
        default=0.5, ge=0, le=20, description="AIS alarm: a vessel comes closer than this"
    )
    ais_tcpa_min: float = Field(
        default=20.0, ge=0, le=240, description="AIS alarm: … within this many minutes"
    )
