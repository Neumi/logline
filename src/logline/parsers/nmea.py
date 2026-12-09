"""NMEA 0183 parser: GGA, RMC, VTG (position, COG, SOG), HDT and HDG (heading), DPT and
DBT (depth), MWV and MWD (wind), VHW (speed through water), MTW (water temperature),
XTE and ZDA — what GPS, compass, depth sounder, wind instrument, log and multiplexers
on a boat send.

Talker IDs are ignored (GPGGA, GNGGA, INGGA … all parse as GGA). Unknown sentence
types are skipped silently. A message may hold several sentences (one per line).

``!AIVDM`` (AIS received from other vessels, multi-sentence messages reassembled) yields
samples of kind ``"ais"`` (core/ais.py); ``!AIVDO`` (the own transponder) is skipped.

ZDA additionally yields ``clock_offset_s`` = our receive time - sentence time, a
direct measure of how far the computer's clock is from GPS time.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from pydantic import Field

from logline.core import ais
from logline.core.model import FieldValue, Quality, RawMessage, Sample
from logline.parsers.base import ParseError, Parser, ParserOptions

DEG = "deg"


def checksum(body: str) -> str:
    x = 0
    for c in body:
        x ^= ord(c)
    return f"{x:02X}"


def build_sentence(body: str) -> str:
    """``GPHDT,123.4,T`` → ``$GPHDT,123.4,T*hh``."""
    return f"${body}*{checksum(body)}"


class NmeaOptions(ParserOptions):
    require_checksum: bool = True
    # Ignore sentence types not in this list (empty = all supported types).
    sentences: list[str] = Field(default_factory=list)


class NmeaParser(Parser):
    name = "nmea"
    Options = NmeaOptions
    options: NmeaOptions

    def __init__(self, source: str, options: ParserOptions) -> None:
        super().__init__(source, options)
        # AIS messages longer than one sentence: (sequence id, channel) → fragments
        self._fragments: dict[tuple[str, str], list[str]] = {}

    def parse(self, msg: RawMessage) -> list[Sample]:
        text = msg.data.decode("ascii", errors="replace")
        samples: list[Sample] = []
        errors: list[ParseError] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                sample = self._parse_sentence(line, msg)
            except ParseError as e:
                errors.append(e)
            else:
                if sample is not None:
                    samples.append(sample)
        if errors and not samples:
            raise errors[0]
        return samples

    def _parse_sentence(self, line: str, msg: RawMessage) -> Sample | None:
        if line[0] not in "$!":
            raise ParseError(f"not an NMEA sentence: {line[:40]!r}")
        body, star, cs = line[1:].partition("*")
        if star:
            if checksum(body) != cs.strip()[:2].upper():
                raise ParseError(f"checksum mismatch: {line[:80]!r}")
        elif self.options.require_checksum:
            raise ParseError(f"missing checksum: {line[:80]!r}")
        f = body.split(",")
        ident = f[0]
        formatter = ident if ident.startswith("P") else ident[2:]
        if self.options.sentences and formatter not in self.options.sentences:
            return None
        if formatter in ("VDM", "VDO"):
            try:
                return self._vdm(f, msg) if formatter == "VDM" else None
            except (ValueError, IndexError) as e:
                raise ParseError(f"bad AIS sentence ({e}): {line[:80]!r}") from None
        handler = _HANDLERS.get(formatter)
        if handler is None:
            return None
        try:
            return handler(self.source, f, msg.received)
        except (ValueError, IndexError) as e:
            raise ParseError(f"bad {formatter} sentence ({e}): {line[:80]!r}") from None

    def _vdm(self, f: list[str], msg: RawMessage) -> Sample | None:
        count, num, seq, channel, payload = int(f[1]), int(f[2]), f[3], f[4], f[5]
        fill = int(f[6] or 0)
        if count > 1:
            key = (seq, channel)
            if num == 1:
                self._fragments[key] = []
            parts = self._fragments.get(key)
            if parts is None or len(parts) != num - 1:
                self._fragments.pop(key, None)
                return None  # a fragment went missing
            parts.append(payload)
            if num < count:
                if len(self._fragments) > 50:  # never completed: forget the oldest
                    self._fragments.pop(next(iter(self._fragments)))
                return None
            payload = "".join(self._fragments.pop(key))
        fields = ais.decode(payload, fill)
        if fields is None:
            return None
        return Sample(self.source, "ais", msg.received, fields)


# --- field helpers -----------------------------------------------------------


def _float(s: str) -> float | None:
    return float(s) if s else None


def _int(s: str) -> int | None:
    return int(s) if s else None


def _coord(value: str, hemi: str) -> float | None:
    if not value:
        return None
    v = float(value)
    deg = int(v // 100)
    result = deg + (v - deg * 100) / 60
    return -result if hemi in ("S", "W") else result


def _time_of_day(hms: str) -> tuple[int, int, int, int]:
    sec = float(hms[4:])
    return int(hms[0:2]), int(hms[2:4]), int(sec), min(round((sec % 1) * 1e6), 999_999)


def _on_date(hms: str, ref: datetime) -> datetime:
    """Time-of-day only sentences: take the date from our clock, fixing midnight rollover."""
    h, m, s, us = _time_of_day(hms)
    t = ref.astimezone(UTC).replace(hour=h, minute=m, second=s, microsecond=us)
    if t - ref > timedelta(hours=12):
        t -= timedelta(days=1)
    elif ref - t > timedelta(hours=12):
        t += timedelta(days=1)
    return t


# --- sentence handlers -------------------------------------------------------

Handler = Callable[[str, list[str], datetime], Sample | None]


def _gga(source: str, f: list[str], received: datetime) -> Sample:
    lat, lon = _coord(f[2], f[3]), _coord(f[4], f[5])
    fix = _int(f[6]) or 0
    fields: dict[str, FieldValue] = {
        "lat": lat,
        "lon": lon,
        "fix_quality": fix,
        "satellites": _int(f[7]),
        "hdop": _float(f[8]),
        "altitude": _float(f[9]),
    }
    good = fix > 0 and lat is not None and lon is not None
    return Sample(
        source,
        "gga",
        received,
        fields,
        time=_on_date(f[1], received) if f[1] else None,
        units={"lat": DEG, "lon": DEG, "altitude": "m"},
        quality=Quality.GOOD if good else Quality.BAD,
    )


def _rmc(source: str, f: list[str], received: datetime) -> Sample:
    time = None
    if f[1] and f[9]:
        h, m, s, us = _time_of_day(f[1])
        d = f[9]
        time = datetime(2000 + int(d[4:6]), int(d[2:4]), int(d[0:2]), h, m, s, us, tzinfo=UTC)
    fields: dict[str, FieldValue] = {
        "lat": _coord(f[3], f[4]),
        "lon": _coord(f[5], f[6]),
        "sog": _float(f[7]),
        "cog": _float(f[8]),
    }
    return Sample(
        source,
        "rmc",
        received,
        fields,
        time=time,
        units={"lat": DEG, "lon": DEG, "sog": "kn", "cog": DEG},
        quality=Quality.GOOD if f[2] == "A" else Quality.BAD,
    )


def _hdt(source: str, f: list[str], received: datetime) -> Sample:
    return Sample(source, "hdt", received, {"heading": _float(f[1])}, units={"heading": DEG})


def _vtg(source: str, f: list[str], received: datetime) -> Sample:
    return Sample(
        source,
        "vtg",
        received,
        {"cog": _float(f[1]), "sog": _float(f[5])},
        units={"cog": DEG, "sog": "kn"},
    )


def _zda(source: str, f: list[str], received: datetime) -> Sample:
    h, m, s, us = _time_of_day(f[1])
    time = datetime(int(f[4]), int(f[3]), int(f[2]), h, m, s, us, tzinfo=UTC)
    offset = (received - time).total_seconds()
    return Sample(
        source,
        "zda",
        received,
        {"clock_offset_s": offset},
        time=time,
        units={"clock_offset_s": "s"},
    )


# Depth sounder. ``water_depth`` is depth below the surface where known:
#   DPT: depth below transducer + offset (offset > 0: transducer → waterline;
#        offset < 0: transducer → keel, so the transducer's own depth is unknown)
#   DBT: depth below transducer only (feet, metres, fathoms)
def _dpt(source: str, f: list[str], received: datetime) -> Sample:
    depth = _float(f[1])
    offset = _float(f[2]) if len(f) > 2 else None
    water = None if depth is None else depth + max(offset or 0.0, 0.0)
    fields: dict[str, FieldValue] = {
        "depth_below_transducer": depth,
        "transducer_offset": offset,
        "water_depth": water,
    }
    units = {k: "m" for k in fields}
    return Sample(source, "dpt", received, fields, units=units)


def _dbt(source: str, f: list[str], received: datetime) -> Sample:
    metres = _float(f[3])
    if metres is None and _float(f[1]) is not None:
        metres = round(float(f[1]) * 0.3048, 2)
    fields: dict[str, FieldValue] = {"depth_below_transducer": metres, "water_depth": metres}
    return Sample(source, "dbt", received, fields, units={k: "m" for k in fields})


# Wind: MWV angle 0-360 from the bow, R = relative (apparent), T = theoretical (true,
# relative to the bow); speed in K (km/h), M (m/s) or N (knots): always given in knots.
_TO_KN = {"N": 1.0, "K": 1 / 1.852, "M": 3600 / 1852}


def _mwv(source: str, f: list[str], received: datetime) -> Sample:
    angle, speed = _float(f[1]), _float(f[3])
    if speed is not None:
        speed *= _TO_KN.get(f[4].strip().upper() or "N", 1.0)
    suffix = "" if f[2] == "R" else "_true"
    fields: dict[str, FieldValue] = {f"wind_angle{suffix}": angle, f"wind_speed{suffix}": speed}
    valid = len(f) <= 5 or f[5].strip().upper() != "V"
    return Sample(
        source,
        "mwv",
        received,
        fields,
        units={f"wind_angle{suffix}": DEG, f"wind_speed{suffix}": "kn"},
        quality=Quality.GOOD if valid else Quality.BAD,
    )


def _mwd(source: str, f: list[str], received: datetime) -> Sample:
    """True wind direction (from, degrees true) and speed."""
    fields: dict[str, FieldValue] = {
        "wind_direction_true": _float(f[1]),
        "wind_speed_true": _float(f[5]),
    }
    return Sample(
        source, "mwd", received, fields, units={"wind_direction_true": DEG, "wind_speed_true": "kn"}
    )


def _vhw(source: str, f: list[str], received: datetime) -> Sample:
    """Speed through water (log) and heading."""
    fields: dict[str, FieldValue] = {"stw": _float(f[5])}
    units = {"stw": "kn"}
    if f[1]:
        fields["heading_vhw"] = _float(f[1])
        units["heading_vhw"] = DEG
    return Sample(source, "vhw", received, fields, units=units)


def _mtw(source: str, f: list[str], received: datetime) -> Sample:
    return Sample(source, "mtw", received, {"water_temp": _float(f[1])}, units={"water_temp": "°C"})


def _hdg(source: str, f: list[str], received: datetime) -> Sample:
    """Magnetic heading with deviation and variation (E +, W -); ``heading_mag_true``
    is the heading corrected to true when the variation is given."""
    mag = _float(f[1])
    dev = _float(f[2]) if len(f) > 2 else None
    var = _float(f[4]) if len(f) > 4 else None
    if dev is not None and len(f) > 3 and f[3] == "W":
        dev = -dev
    if var is not None and len(f) > 5 and f[5] == "W":
        var = -var
    fields: dict[str, FieldValue] = {"heading_mag": mag}
    units = {"heading_mag": DEG}
    if mag is not None and var is not None:
        fields["heading_mag_true"] = (mag + (dev or 0.0) + var) % 360
        units["heading_mag_true"] = DEG
    return Sample(source, "hdg", received, fields, units=units)


def _xte(source: str, f: list[str], received: datetime) -> Sample:
    """Cross-track error from an autopilot / other plotter (nm, + = steer right)."""
    xte = _float(f[3])
    if xte is not None and f[4] == "L":
        xte = -xte
    return Sample(source, "xte", received, {"xte": xte}, units={"xte": "nm"})


_HANDLERS: dict[str, Handler] = {
    "GGA": _gga,
    "RMC": _rmc,
    "HDT": _hdt,
    "VTG": _vtg,
    "ZDA": _zda,
    "DPT": _dpt,
    "DBT": _dbt,
    "MWV": _mwv,
    "MWD": _mwd,
    "VHW": _vhw,
    "MTW": _mtw,
    "HDG": _hdg,
    "XTE": _xte,
}
