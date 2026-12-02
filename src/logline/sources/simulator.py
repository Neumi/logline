"""Simulated boat (for development, demos and testing): NMEA 0183 as from a typical
multiplexer — RMC, GGA, VTG, HDT, HDG, DPT, MWV (apparent wind), VHW, MTW and ZDA.

The boat sails a rectangular loop around a base position at a steady speed, driven by
wall-clock time (deterministic apart from the noise), with a little leeway, a true wind
that veers and gusts, and a seabed that rises and falls along the way.
"""

import asyncio
import math
import random
from dataclasses import dataclass
from datetime import datetime

from pydantic import Field

from logline.core.clock import utc_now
from logline.core.geo import from_enu
from logline.parsers.nmea import build_sentence
from logline.sources.base import EmitFn, Source, SourceOptions

M_PER_NM = 1852.0
VARIATION = 2.5  # degrees east, for HDG


class BoatSimOptions(SourceOptions):
    rate_hz: float = Field(default=1.0, gt=0, le=20)
    lat: float = Field(default=54.5, ge=-80, le=80, description="centre of the loop")
    lon: float = Field(default=10.25, ge=-180, le=180, description="centre of the loop")
    speed_kn: float = Field(default=5.5, gt=0, le=40)
    loop_nm: float = Field(default=1.5, gt=0.05, le=50, description="side of the loop")
    wind_from: float = Field(default=240.0, ge=0, lt=360, description="true, degrees")
    wind_kn: float = Field(default=12.0, ge=0, le=80)
    seed: int | None = None


@dataclass(frozen=True, slots=True)
class BoatState:
    lat: float
    lon: float
    cog: float
    sog: float
    heading: float
    stw: float
    depth: float  # below the transducer
    awa: float  # apparent wind angle from the bow, 0-360
    aws: float
    water_temp: float


def boat_state(t: float, o: BoatSimOptions) -> BoatState:
    side = o.loop_nm * M_PER_NM
    # a rectangle, twice as long as wide, run clockwise from the south-west corner
    corners = [(-side, -side / 2), (-side, side / 2), (side, side / 2), (side, -side / 2)]
    legs = list(zip(corners, corners[1:] + corners[:1], strict=True))
    lengths = [math.dist(a, b) for a, b in legs]
    s = (t * o.speed_kn * M_PER_NM / 3600) % sum(lengths)
    for (a, b), length in zip(legs, lengths, strict=True):
        if s <= length:
            f = s / length
            e, n = a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f
            cog = (math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) + 360) % 360
            break
        s -= length
    lat, lon = from_enu(o.lat, o.lon, e, n)
    sog = o.speed_kn * (1 + 0.04 * math.sin(t / 37))
    wind_from = (o.wind_from + 10 * math.sin(t / 600)) % 360
    tws = o.wind_kn * (1 + 0.2 * math.sin(t / 90) + 0.1 * math.sin(t / 13))
    # leeway: the bow points a few degrees into the wind
    twa_cog = (wind_from - cog + 180) % 360 - 180
    heading = (cog + (3.0 if twa_cog > 0 else -3.0)) % 360
    stw = sog * 0.97
    # apparent = true wind seen from the moving boat (core/nav.py true_wind, backwards)
    twa = math.radians((wind_from - heading) % 360)
    x, y = tws * math.cos(twa) + stw, tws * math.sin(twa)
    aws = math.hypot(x, y)
    awa = (math.degrees(math.atan2(y, x)) + 360) % 360
    depth = 2.5 + 14 * (0.5 + 0.5 * math.sin(e / 420) * math.cos(n / 310))
    return BoatState(lat, lon, cog, sog, heading, stw, depth, awa, aws, 14.5 + math.sin(t / 3600))


def _lat(v: float) -> tuple[str, str]:
    a = abs(v)
    d = int(a)
    return f"{d:02d}{(a - d) * 60:07.4f}", "N" if v >= 0 else "S"


def _lon(v: float) -> tuple[str, str]:
    a = abs(v)
    d = int(a)
    return f"{d:03d}{(a - d) * 60:07.4f}", "E" if v >= 0 else "W"


def _hms(t: datetime) -> str:
    return f"{t:%H%M%S}.{t.microsecond // 10000:02d}"


def sentences(now: datetime, b: BoatState) -> list[str]:
    la, ns = _lat(b.lat)
    lo, ew = _lon(b.lon)
    hms = _hms(now)
    mag = (b.heading - VARIATION) % 360
    return [
        build_sentence(f"GPZDA,{hms},{now:%d},{now:%m},{now:%Y},00,00"),
        build_sentence(
            f"GPRMC,{hms},A,{la},{ns},{lo},{ew},{b.sog:.2f},{b.cog:.1f},{now:%d%m%y},"
            f"{VARIATION:.1f},E,A"
        ),
        build_sentence(f"GPGGA,{hms},{la},{ns},{lo},{ew},1,10,0.9,2.0,M,40.0,M,,"),
        build_sentence(
            f"GPVTG,{b.cog:.1f},T,{(b.cog - VARIATION) % 360:.1f},M,{b.sog:.2f},N,"
            f"{b.sog * 1.852:.2f},K,A"
        ),
        build_sentence(f"HCHDG,{mag:.1f},0.0,E,{VARIATION:.1f},E"),
        build_sentence(f"HEHDT,{b.heading:.1f},T"),
        build_sentence(f"SDDPT,{b.depth:.1f},0.5"),
        build_sentence(f"IIMWV,{b.awa:.1f},R,{b.aws:.1f},N,A"),
        build_sentence(f"VWVHW,{b.heading:.1f},T,{mag:.1f},M,{b.stw:.2f},N,{b.stw * 1.852:.2f},K"),
        build_sentence(f"YXMTW,{b.water_temp:.1f},C"),
    ]


class BoatSimSource(Source):
    """A simulated boat sailing a loop: NMEA 0183 like a multiplexer sends it. Use with
    the ``nmea`` parser."""

    kind = "sim-boat"
    Options = BoatSimOptions
    options: BoatSimOptions

    def __init__(self, name: str, options: SourceOptions, emit: EmitFn) -> None:
        super().__init__(name, options, emit)
        self.rng = random.Random(self.options.seed)

    def state(self, now: datetime) -> BoatState:
        b = boat_state(now.timestamp(), self.options)
        g = self.rng.gauss
        return BoatState(
            lat=b.lat,
            lon=b.lon,
            cog=(b.cog + g(0, 1.0)) % 360,
            sog=max(0.0, b.sog + g(0, 0.08)),
            heading=(b.heading + g(0, 0.7)) % 360,
            stw=max(0.0, b.stw + g(0, 0.08)),
            depth=max(0.3, b.depth + g(0, 0.1)),
            awa=(b.awa + g(0, 2.0)) % 360,
            aws=max(0.0, b.aws + g(0, 0.4)),
            water_temp=b.water_temp,
        )

    async def run(self) -> None:
        period = 1.0 / self.options.rate_hz
        while True:
            now = utc_now()
            self.emit("\r\n".join(sentences(now, self.state(now))).encode(), now)
            await asyncio.sleep(period)
