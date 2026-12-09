"""Simulated boat (for development, demos and testing), as the devices on board send it.

One source per device, each with its own NMEA 0183 sentences, as they would come from
separate instruments:

==================  ================================================================
``sim-gps``         GPS receiver: ZDA, RMC, GGA, VTG
``sim-compass``     heading sensor: HDG (magnetic), HDT (true)
``sim-echosounder`` echo sounder: DPT, and MTW (water temperature from its transducer)
``sim-log``         speed log: VHW (speed through the water)
``sim-wind``        wind instrument: MWV (apparent wind)
``sim-ais``         AIS receiver: ``!AIVDM`` from a few vessels around: a ferry
                    crossing, a yacht, a freighter and one at anchor
``sim-openecho``    Open Echo sonar: binary echo packets (core/openecho.py), for the
                    sonar window; use with the ``openecho`` parser
==================  ================================================================

All devices measure the same simulated boat: its loop (position, speed) comes from the
GPS simulator's options, the wind from the wind simulator's, so they agree with each other.
``sim-boat`` is all of them in one, as from a multiplexer (older setups).

The boat sails a rectangular loop around a base position at a steady speed, driven by
wall-clock time (deterministic apart from the noise), with a little leeway, a true wind
that veers and gusts, and a seabed that rises and falls along the way.
"""

import asyncio
import math
import random
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, ClassVar

from pydantic import Field

from logline.core import ais
from logline.core import openecho as oe
from logline.core.clock import utc_now
from logline.core.geo import from_enu
from logline.parsers.nmea import build_sentence, checksum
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
    ais_targets: bool = Field(default=True, description="simulate AIS vessels around")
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


def gps_sentences(now: datetime, b: BoatState) -> list[str]:
    la, ns = _lat(b.lat)
    lo, ew = _lon(b.lon)
    hms = _hms(now)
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
    ]


def compass_sentences(b: BoatState) -> list[str]:
    mag = (b.heading - VARIATION) % 360
    return [
        build_sentence(f"HCHDG,{mag:.1f},0.0,E,{VARIATION:.1f},E"),
        build_sentence(f"HEHDT,{b.heading:.1f},T"),
    ]


def echosounder_sentences(b: BoatState) -> list[str]:
    return [
        build_sentence(f"SDDPT,{b.depth:.1f},0.5"),
        build_sentence(f"YXMTW,{b.water_temp:.1f},C"),
    ]


def log_sentences(b: BoatState) -> list[str]:
    mag = (b.heading - VARIATION) % 360
    return [
        build_sentence(f"VWVHW,{b.heading:.1f},T,{mag:.1f},M,{b.stw:.2f},N,{b.stw * 1.852:.2f},K")
    ]


def wind_sentences(b: BoatState) -> list[str]:
    return [build_sentence(f"IIMWV,{b.awa:.1f},R,{b.aws:.1f},N,A")]


def sentences(now: datetime, b: BoatState) -> list[str]:
    """All devices at once, as from a multiplexer."""
    return (
        gps_sentences(now, b)
        + compass_sentences(b)
        + echosounder_sentences(b)
        + wind_sentences(b)
        + log_sentences(b)
    )


@dataclass(frozen=True, slots=True)
class AisVessel:
    mmsi: int
    name: str
    class_b: bool
    ship_type: int
    length: int
    status: int = 0  # 1: at anchor


SIM_VESSELS = [
    AisVessel(211000001, "FERRY KIELER FOERDE", False, 60, 70),
    AisVessel(211000002, "SEA BREEZE", True, 36, 11),
    AisVessel(211000003, "NORDIC TRADER", False, 70, 140),
    AisVessel(211000004, "ANKERLIEGER", True, 37, 9, status=1),
]


def ais_state(t: float, o: BoatSimOptions, i: int) -> tuple[float, float, float, float]:
    """(lat, lon, cog, sog) of simulated AIS vessel ``i``."""
    side = o.loop_nm * M_PER_NM
    if i == 0:  # a ferry crossing the loop north-south and back, 12 kn
        span = 4 * side
        s = (t * 12 * M_PER_NM / 3600) % (2 * span)
        n = -span / 2 + (s if s < span else 2 * span - s)
        cog, e = (0.0 if s < span else 180.0), side * 0.3
        sog = 12.0
    elif i == 1:  # a yacht sailing a circle, 5 kn
        r = side * 0.8
        a = (t * 5 * M_PER_NM / 3600) / r
        e, n = side * 1.6 + r * math.cos(a), r * math.sin(a)
        cog, sog = (math.degrees(-a) + 360) % 360, 5.0
    elif i == 2:  # a freighter passing east-west, 14 kn
        span = 12 * side
        s = (t * 14 * M_PER_NM / 3600) % span
        e, n, cog, sog = span / 2 - s, side * 1.4, 270.0, 14.0
    else:  # at anchor
        e, n, cog, sog = -side * 1.4, side * 0.9, (t / 30) % 360, 0.0
    lat, lon = from_enu(o.lat, o.lon, e, n)
    return lat, lon, cog, sog


def ais_sentences(t: float, o: BoatSimOptions) -> list[str]:
    """Position reports every few seconds per vessel, static data every half minute."""
    out = []
    tick = int(t)
    for i, v in enumerate(SIM_VESSELS):
        if (tick + i) % 3:
            continue
        lat, lon, cog, sog = ais_state(t, o, i)
        heading = None if v.class_b and sog == 0 else cog
        payloads = [
            ais.encode_position(
                v.mmsi, lat, lon, sog, cog, heading, class_b=v.class_b, status=v.status
            )
        ]
        if (tick + 3 * i) % 30 < 3:
            payloads.append(
                ais.encode_static_b(v.mmsi, v.name)
                if v.class_b
                else ais.encode_static_a(
                    v.mmsi, v.name, f"DSIM{i}", v.ship_type, v.length, max(v.length // 6, 4), "KIEL"
                )
            )
        for payload, fill in payloads:
            out += [f"!{b}*{checksum(b)}" for b in ais.vdm_sentences(payload, fill, seq=i % 10)]
    return out


def with_noise(b: BoatState, rng: random.Random) -> BoatState:
    """What the instruments measure: the true state plus a little noise each."""
    g = rng.gauss
    return replace(
        b,
        cog=(b.cog + g(0, 1.0)) % 360,
        sog=max(0.0, b.sog + g(0, 0.08)),
        heading=(b.heading + g(0, 0.7)) % 360,
        stw=max(0.0, b.stw + g(0, 0.08)),
        depth=max(0.3, b.depth + g(0, 0.1)),
        awa=(b.awa + g(0, 2.0)) % 360,
        aws=max(0.0, b.aws + g(0, 0.4)),
    )


class BoatSimSource(Source):
    """A simulated boat sailing a loop: all instruments in one, as a multiplexer sends
    them (NMEA 0183, with AIS). For separate devices use the sim-gps, sim-compass, … kinds.
    Use with the ``nmea`` parser."""

    kind = "sim-boat"
    title = "simulated boat, all devices in one"
    Options = BoatSimOptions
    options: BoatSimOptions

    def __init__(self, name: str, options: SourceOptions, emit: EmitFn) -> None:
        super().__init__(name, options, emit)
        self.rng = random.Random(self.options.seed)

    def state(self, now: datetime) -> BoatState:
        return with_noise(boat_state(now.timestamp(), self.options), self.rng)

    async def run(self) -> None:
        period = 1.0 / self.options.rate_hz
        while True:
            now = utc_now()
            lines = sentences(now, self.state(now))
            if self.options.ais_targets:
                lines += ais_sentences(now.timestamp(), self.options)
            self.emit("\r\n".join(lines).encode(), now)
            await asyncio.sleep(period)


# --- one source per device -------------------------------------------------------------

# the simulated boat all devices measure: set by the GPS (loop) and wind simulators
_shared_boat: dict[str, Any] = {}


def shared_boat() -> BoatSimOptions:
    return BoatSimOptions(**_shared_boat)


class SimDeviceOptions(SourceOptions):
    rate_hz: float = Field(default=1.0, gt=0, le=20, description="sentences per second")
    seed: int | None = Field(default=None, description="for the same noise every time")


class GpsSimOptions(SimDeviceOptions):
    lat: float = Field(default=54.5, ge=-80, le=80, description="centre of the loop")
    lon: float = Field(default=10.25, ge=-180, le=180, description="centre of the loop")
    speed_kn: float = Field(default=5.5, gt=0, le=40)
    loop_nm: float = Field(default=1.5, gt=0.05, le=50, description="side of the loop")


class WindSimOptions(SimDeviceOptions):
    wind_from: float = Field(default=240.0, ge=0, lt=360, description="true, degrees")
    wind_kn: float = Field(default=12.0, ge=0, le=80)


class AisSimOptions(SourceOptions):
    pass


class _SimDevice(Source):
    """One simulated instrument: its sentences at ``rate_hz``."""

    Options: ClassVar[type[SourceOptions]] = SimDeviceOptions
    options: SimDeviceOptions
    SHARES: ClassVar[tuple[str, ...]] = ()  # options that set the shared boat

    def __init__(self, name: str, options: SourceOptions, emit: EmitFn) -> None:
        super().__init__(name, options, emit)
        self.rng = random.Random(self.options.seed)
        _shared_boat.update({k: getattr(self.options, k) for k in self.SHARES})

    def lines(self, now: datetime, b: BoatState) -> list[str]:
        raise NotImplementedError

    async def run(self) -> None:
        period = 1.0 / self.options.rate_hz
        while True:
            now = utc_now()
            b = with_noise(boat_state(now.timestamp(), shared_boat()), self.rng)
            self.emit("\r\n".join(self.lines(now, b)).encode(), now)
            await asyncio.sleep(period)


class GpsSimSource(_SimDevice):
    """Simulated GPS receiver: position, course and speed over ground, time (RMC, GGA,
    VTG, ZDA). Its loop (centre, side, speed) is the boat all simulated devices measure.
    Use with the ``nmea`` parser."""

    kind = "sim-gps"
    title = "simulated GPS receiver"
    Options = GpsSimOptions
    SHARES = ("lat", "lon", "speed_kn", "loop_nm")

    def lines(self, now: datetime, b: BoatState) -> list[str]:
        return gps_sentences(now, b)


class CompassSimSource(_SimDevice):
    """Simulated heading sensor (fluxgate compass): magnetic and true heading (HDG, HDT).
    Use with the ``nmea`` parser."""

    kind = "sim-compass"
    title = "simulated compass"

    def lines(self, now: datetime, b: BoatState) -> list[str]:
        return compass_sentences(b)


class EchoSounderSimSource(_SimDevice):
    """Simulated echo sounder: depth below the transducer (DPT) and the water temperature
    from its transducer (MTW). Use with the ``nmea`` parser."""

    kind = "sim-echosounder"
    title = "simulated echo sounder"

    def lines(self, now: datetime, b: BoatState) -> list[str]:
        return echosounder_sentences(b)


class LogSimSource(_SimDevice):
    """Simulated speed log (paddle wheel): speed through the water (VHW). Use with the
    ``nmea`` parser."""

    kind = "sim-log"
    title = "simulated speed log"

    def lines(self, now: datetime, b: BoatState) -> list[str]:
        return log_sentences(b)


class WindSimSource(_SimDevice):
    """Simulated wind instrument (masthead unit): apparent wind angle and speed (MWV).
    Its true wind is the wind all simulated devices sail in. Use with the ``nmea`` parser."""

    kind = "sim-wind"
    title = "simulated wind instrument"
    Options = WindSimOptions
    SHARES = ("wind_from", "wind_kn")

    def lines(self, now: datetime, b: BoatState) -> list[str]:
        return wind_sentences(b)


class AisSimSource(Source):
    """Simulated AIS receiver: four vessels around the simulated boat (!AIVDM), a ferry
    crossing, a yacht, a freighter and one at anchor. Use with the ``nmea`` parser."""

    kind = "sim-ais"
    title = "simulated AIS receiver"
    Options = AisSimOptions

    async def run(self) -> None:
        while True:
            now = utc_now()
            if lines := ais_sentences(now.timestamp(), shared_boat()):
                self.emit("\r\n".join(lines).encode(), now)
            await asyncio.sleep(1.0)  # one tick per second: see ais_sentences


class OpenEchoSimOptions(SourceOptions):
    rate_hz: float = Field(default=10.0, gt=0, le=30, description="pings per second")
    frequency_khz: float = Field(default=200.0, ge=20, le=1000, description="drive frequency")
    seed: int | None = Field(default=None, description="for the same noise every time")


ECHO_SAMPLES = 2400  # 13 us each: 23 m at 1500 m/s
ECHO_BLINDZONE = 120  # the transducer rings for about this many samples
SOUND_SPEED = 1500.0  # m/s, as the openecho parser assumes by default


def sim_fish(t: float, depth: float) -> float | None:
    """Depth of a fish under the boat, if one: every few seconds one may pass, seen for 2 s
    as an arc (nearest when right below, so shallowest in the middle)."""
    slot, tau = divmod(t, 5.0)
    h = (int(slot) * 2654435761) & 0xFFFF  # the same fish for the whole slot
    if h % 3 or tau > 2.0:
        return None
    level = depth * (0.25 + 0.5 * ((h >> 4) % 100) / 100)
    return min(depth - 0.3, level + 0.5 * (tau - 1.0) ** 2)


def echo_samples(depth: float, t: float, rng: random.Random) -> tuple[bytes, int | None]:
    """One ping of a log-amp sonar over ``depth`` m: ring-down, bottom echo with a tail,
    its double echo, now and then a fish; and the bottom the shield finds (strongest echo
    after the blind zone, as its depth mode 1)."""
    mps = oe.sample_period(16) * SOUND_SPEED / 2
    bottom = depth / mps
    fish = sim_fish(t, depth)
    fish = None if fish is None else fish / mps
    out = bytearray(ECHO_SAMPLES)
    for i in range(ECHO_SAMPLES):
        v = 18 + rng.gauss(0, 5) + 235 * math.exp(-i / 35)
        d = i - bottom
        if d >= 0:
            v += 200 * math.exp(-d / 25) + 45 * math.exp(-d / 400)
        elif d > -4:
            v += 200 * (1 + d / 4)
        d2 = i - 2 * bottom
        if d2 >= 0:
            v += 70 * math.exp(-d2 / 30)
        if fish is not None and abs(i - fish) < 6:
            v += 110 * (1 - abs(i - fish) / 6)
        out[i] = max(0, min(255, int(v)))
    found = max(range(ECHO_BLINDZONE, ECHO_SAMPLES), key=out.__getitem__)
    return bytes(out), found if out[found] > 120 else None


class OpenEchoSimSource(Source):
    """Simulated Open Echo sonar (TUSS4470 shield): echo packets as from the USB port, over
    the simulated boat's seabed. Use with the ``openecho`` parser."""

    kind = "sim-openecho"
    title = "simulated Open Echo sonar"
    Options = OpenEchoSimOptions
    options: OpenEchoSimOptions

    def __init__(self, name: str, options: SourceOptions, emit: EmitFn) -> None:
        super().__init__(name, options, emit)
        self.rng = random.Random(self.options.seed)

    def settings_packet(self) -> bytes:
        interval = max(0, int(1000 / self.options.rate_hz - ECHO_SAMPLES * 0.013))
        freq = int(self.options.frequency_khz * 1000)
        return oe.encode_settings(ECHO_SAMPLES, ECHO_BLINDZONE, freq, interval)

    async def run(self) -> None:
        seq = 0
        while True:
            now = utc_now()
            if seq % int(10 * self.options.rate_hz) == 0:  # every 10 s, as after a change
                self.emit(self.settings_packet(), now)
            depth = boat_state(now.timestamp(), shared_boat()).depth
            samples, found = echo_samples(depth, now.timestamp(), self.rng)
            self.emit(oe.encode_echo(samples, found, seq), now)
            seq += 1
            await asyncio.sleep(1.0 / self.options.rate_hz)


SIM_DEVICES: list[type[Source]] = [
    GpsSimSource,
    CompassSimSource,
    EchoSounderSimSource,
    LogSimSource,
    WindSimSource,
    AisSimSource,
    OpenEchoSimSource,
    BoatSimSource,
]
