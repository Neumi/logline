"""AIS: decoding AIVDM payloads and keeping track of the vessels around.

AIS targets are not channels: there are many of them and they come and go. Parsers
(NMEA ``!AIVDM``, Signal K ``vessels.*``, gpsd ``AIS``) hand them over as samples of kind
``"ais"`` with an ``mmsi`` field; the runtime feeds those to :class:`AisTargets` instead
of the latest values and the history. The tracker merges position and static reports per
MMSI and works out range, bearing, CPA and TCPA from the own boat.

Decoded message types: 1, 2, 3 (class A position), 5 (class A static and voyage),
18, 19 (class B position), 21 (aids to navigation) and 24 (class B static).
"""

import math
from datetime import datetime
from typing import Any

from logline.core.model import FieldValue
from logline.core.route import bearing_deg, distance_nm

SIXBIT_TEXT = "@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_ !\"#$%&'()*+,-./0123456789:;<=>?"

NAV_STATUS = [
    "under way using engine",
    "at anchor",
    "not under command",
    "restricted manoeuvrability",
    "constrained by draught",
    "moored",
    "aground",
    "engaged in fishing",
    "under way sailing",
]


class _Bits:
    def __init__(self, payload: str, fill: int) -> None:
        v = 0
        for ch in payload:
            c = ord(ch) - 48
            if c > 40:
                c -= 8
            if not 0 <= c < 64:
                raise ValueError(f"bad AIS payload character {ch!r}")
            v = (v << 6) | c
        self.n = len(payload) * 6 - fill
        self.v = v >> fill

    def u(self, start: int, length: int) -> int | None:
        if start + length > self.n:
            return None
        return (self.v >> (self.n - start - length)) & ((1 << length) - 1)

    def s(self, start: int, length: int) -> int | None:
        x = self.u(start, length)
        if x is None:
            return None
        return x - (1 << length) if x & (1 << (length - 1)) else x

    def text(self, start: int, chars: int) -> str | None:
        out = []
        for i in range(chars):
            c = self.u(start + 6 * i, 6)
            if c is None:
                break
            out.append(SIXBIT_TEXT[c])
        s = "".join(out).split("@", 1)[0].strip()
        return s or None


def _pos(b: _Bits, lon_at: int, lat_at: int) -> dict[str, FieldValue]:
    lon, lat = b.s(lon_at, 28), b.s(lat_at, 27)
    out: dict[str, FieldValue] = {}
    if lon is not None and lat is not None and lon != 181 * 600000 and lat != 91 * 600000:
        out["lon"], out["lat"] = lon / 600000, lat / 600000
    return out


def _motion(b: _Bits, sog_at: int, cog_at: int, hdg_at: int) -> dict[str, FieldValue]:
    out: dict[str, FieldValue] = {}
    sog, cog, hdg = b.u(sog_at, 10), b.u(cog_at, 12), b.u(hdg_at, 9)
    if sog is not None and sog != 1023:
        out["sog"] = sog / 10
    if cog is not None and cog < 3600:
        out["cog"] = cog / 10
    if hdg is not None and hdg < 360:
        out["heading"] = float(hdg)
    return out


def _dims(b: _Bits, at: int) -> dict[str, FieldValue]:
    bow, stern, port, stbd = b.u(at, 9), b.u(at + 9, 9), b.u(at + 18, 6), b.u(at + 24, 6)
    out: dict[str, FieldValue] = {}
    if bow is not None and stern is not None and bow + stern:
        out["length"] = float(bow + stern)
        # where the GPS antenna sits (the reported position): for the hull on the chart
        out["to_bow"], out["to_stern"] = float(bow), float(stern)
    if port is not None and stbd is not None and port + stbd:
        out["beam"] = float(port + stbd)
        out["to_port"], out["to_starboard"] = float(port), float(stbd)
    return out


def decode(payload: str, fill: int = 0) -> dict[str, FieldValue] | None:
    """The fields of one (reassembled) AIVDM payload, None for message types not
    decoded. Missing values ("not available") are left out."""
    b = _Bits(payload, fill)
    msg = b.u(0, 6)
    mmsi = b.u(8, 30)
    if msg is None or mmsi is None:
        raise ValueError("AIS payload too short")
    f: dict[str, FieldValue] = {"mmsi": mmsi, "msg_type": msg}
    if msg in (1, 2, 3):
        f["class"] = "A"
        status = b.u(38, 4)
        if status is not None and status < len(NAV_STATUS):
            f["nav_status"] = NAV_STATUS[status]
        f |= _pos(b, 61, 89) | _motion(b, 50, 116, 128)
    elif msg in (18, 19):
        f["class"] = "B"
        f |= _pos(b, 57, 85) | _motion(b, 46, 112, 124)
        if msg == 19:
            if name := b.text(143, 20):
                f["name"] = name
            if (t := b.u(263, 8)) is not None and t:
                f["ship_type"] = t
            f |= _dims(b, 271)
    elif msg == 5:
        f["class"] = "A"
        if call := b.text(70, 7):
            f["call_sign"] = call
        if name := b.text(112, 20):
            f["name"] = name
        if (t := b.u(232, 8)) is not None and t:
            f["ship_type"] = t
        f |= _dims(b, 240)
        if (d := b.u(294, 8)) is not None and d:
            f["draught"] = d / 10
        if dest := b.text(302, 20):
            f["destination"] = dest
    elif msg == 24:
        f["class"] = "B"
        part = b.u(38, 2)
        if part == 0:
            if name := b.text(40, 20):
                f["name"] = name
        elif part == 1:
            if (t := b.u(40, 8)) is not None and t:
                f["ship_type"] = t
            if call := b.text(90, 7):
                f["call_sign"] = call
            f |= _dims(b, 132)
    elif msg == 21:
        f["class"] = "AtoN"
        if name := b.text(43, 20):
            f["name"] = name
        f |= _pos(b, 164, 192)
    else:
        return None
    return f


def ship_type_text(t: int | None) -> str | None:
    if not t:
        return None
    first = t // 10
    named = {
        30: "fishing",
        31: "towing",
        32: "towing",
        33: "dredging",
        34: "diving",
        35: "military",
        36: "sailing",
        37: "pleasure craft",
        50: "pilot",
        51: "search and rescue",
        52: "tug",
        53: "port tender",
        55: "law enforcement",
        58: "medical",
    }
    if t in named:
        return named[t]
    return {
        2: "wing in ground",
        4: "high speed craft",
        6: "passenger",
        7: "cargo",
        8: "tanker",
        9: "other",
    }.get(first)


# --- the vessels around ------------------------------------------------------------------

LOST_AFTER_S = 180.0  # no report for this long: shown as lost
FORGET_AFTER_S = 600.0  # and dropped after this


def cpa_tcpa(
    own: tuple[float, float, float | None, float | None],
    other: tuple[float, float, float | None, float | None],
) -> tuple[float | None, float | None]:
    """Closest point of approach (nm) and the time to it (minutes; negative: already
    passed) of two vessels (lat, lon, cog, sog), straight courses, flat earth around
    the own boat. None without the motion of both."""
    lat0, lon0, cog0, sog0 = own
    lat1, lon1, cog1, sog1 = other
    if cog0 is None or sog0 is None or cog1 is None or sog1 is None:
        return None, None
    k = math.cos(math.radians(lat0))
    px, py = (lon1 - lon0) * 60 * k, (lat1 - lat0) * 60  # nm east, north

    def vel(cog: float, sog: float) -> tuple[float, float]:
        r = math.radians(cog)
        return sog * math.sin(r), sog * math.cos(r)

    (ox, oy), (tx, ty) = vel(cog0, sog0), vel(cog1, sog1)
    vx, vy = tx - ox, ty - oy
    v2 = vx * vx + vy * vy
    if v2 < 1e-9:  # same course and speed: the distance stays
        return math.hypot(px, py), None
    t = -(px * vx + py * vy) / v2  # hours
    if t < 0:
        return math.hypot(px, py), t * 60
    return math.hypot(px + vx * t, py + vy * t), t * 60


class AisTargets:
    def __init__(self) -> None:
        self.targets: dict[int, dict[str, Any]] = {}

    def update(self, fields: dict[str, FieldValue], received: datetime, source: str) -> None:
        mmsi = fields.get("mmsi")
        if not isinstance(mmsi, int) or mmsi <= 0:
            return
        t = self.targets.setdefault(mmsi, {"mmsi": mmsi})
        for k, v in fields.items():
            if v is not None and k != "msg_type":
                t[k] = v
        t["source"] = source
        t["received"] = received
        if "lat" in fields:
            t["pos_received"] = received

    def prune(self, now: datetime) -> None:
        for mmsi in [
            m
            for m, t in self.targets.items()
            if (now - t["received"]).total_seconds() > FORGET_AFTER_S
        ]:
            del self.targets[mmsi]

    def snapshot(
        self,
        now: datetime,
        own: dict[str, Any] | None,
        cpa_limit_nm: float,
        tcpa_limit_min: float,
    ) -> list[dict[str, Any]]:
        """Every target with a position, nearest first: range and bearing from the own
        boat, CPA/TCPA, ``danger`` when it comes closer than the limits soon."""
        self.prune(now)
        lat0 = own.get("lat") if own else None
        lon0 = own.get("lon") if own else None
        out = []
        for t in self.targets.values():
            if "lat" not in t or "lon" not in t:
                continue
            age = (now - t["pos_received"]).total_seconds()
            item = {k: v for k, v in t.items() if k not in ("received", "pos_received")}
            item.update(
                age_s=round(age, 1),
                lost=age > LOST_AFTER_S,
                ship_type_text=ship_type_text(t.get("ship_type")),
                range=None,
                bearing=None,
                cpa=None,
                tcpa=None,
                danger=False,
            )
            if lat0 is not None and lon0 is not None:
                item["range"] = distance_nm(lat0, lon0, t["lat"], t["lon"])
                item["bearing"] = bearing_deg(lat0, lon0, t["lat"], t["lon"])
                if t.get("class") != "AtoN" and not item["lost"]:
                    cpa, tcpa = cpa_tcpa(
                        (lat0, lon0, own.get("cog"), own.get("sog")),  # type: ignore[union-attr]
                        (t["lat"], t["lon"], t.get("cog"), t.get("sog")),
                    )
                    item["cpa"], item["tcpa"] = cpa, tcpa
                    item["danger"] = (
                        cpa is not None
                        and tcpa is not None
                        and cpa < cpa_limit_nm
                        and 0 <= tcpa < tcpa_limit_min
                    )
            out.append(item)
        out.sort(key=lambda x: (x["range"] is None, x["range"] or 0))
        return out

    @staticmethod
    def alarms(targets: list[dict[str, Any]]) -> list[dict[str, str]]:
        out = []
        for t in targets:
            if t["danger"]:
                name = t.get("name") or f"MMSI {t['mmsi']}"
                out.append(
                    {
                        "id": f"ais-{t['mmsi']}",
                        "text": f"AIS {name}: CPA {t['cpa']:.2f} nm in {t['tcpa']:.0f} min",
                    }
                )
        return out


# --- encoding (the simulator, tests) -------------------------------------------------------


class _Writer:
    def __init__(self) -> None:
        self.bits: list[str] = []

    def u(self, v: int, length: int) -> "_Writer":
        self.bits.append(format(v & ((1 << length) - 1), f"0{length}b"))
        return self

    def text(self, s: str, chars: int) -> "_Writer":
        s = s.upper()[:chars].ljust(chars, "@")
        for c in s:
            self.u(SIXBIT_TEXT.index(c) if c in SIXBIT_TEXT else 0, 6)
        return self

    def payload(self) -> tuple[str, int]:
        bits = "".join(self.bits)
        fill = (6 - len(bits) % 6) % 6
        bits += "0" * fill
        out = []
        for i in range(0, len(bits), 6):
            v = int(bits[i : i + 6], 2)
            out.append(chr(v + 48 if v < 40 else v + 56))
        return "".join(out), fill


def encode_position(
    mmsi: int,
    lat: float,
    lon: float,
    sog: float,
    cog: float,
    heading: float | None,
    *,
    class_b: bool = False,
    status: int = 0,
) -> tuple[str, int]:
    """An AIVDM payload: position report class A (type 1) or B (type 18)."""
    w = _Writer()
    hdg = 511 if heading is None else round(heading) % 360
    lon_i, lat_i = round(lon * 600000), round(lat * 600000)
    sog_i, cog_i = min(round(sog * 10), 1022), round(cog * 10) % 3600
    if class_b:
        w.u(18, 6).u(0, 2).u(mmsi, 30).u(0, 8).u(sog_i, 10).u(1, 1).u(lon_i, 28).u(lat_i, 27)
        w.u(cog_i, 12).u(hdg, 9).u(60, 6).u(0, 2).u(1, 1).u(0, 1).u(0, 1).u(0, 1).u(0, 1)
        w.u(0, 1).u(0, 20)
    else:
        w.u(1, 6).u(0, 2).u(mmsi, 30).u(status, 4).u(-128, 8).u(sog_i, 10).u(1, 1)
        w.u(lon_i, 28).u(lat_i, 27).u(cog_i, 12).u(hdg, 9).u(60, 6).u(0, 2).u(0, 3).u(0, 1)
        w.u(0, 19)
    return w.payload()


def encode_static_b(mmsi: int, name: str) -> tuple[str, int]:
    """An AIVDM payload: class B static data part A (type 24, the name)."""
    return _Writer().u(24, 6).u(0, 2).u(mmsi, 30).u(0, 2).text(name, 20).payload()


def encode_static_a(
    mmsi: int,
    name: str,
    call_sign: str,
    ship_type: int,
    length: int,
    beam: int,
    destination: str,
) -> tuple[str, int]:
    """An AIVDM payload: class A static and voyage data (type 5, two sentences long)."""
    w = _Writer().u(5, 6).u(0, 2).u(mmsi, 30).u(0, 2).u(0, 30).text(call_sign, 7)
    w.text(name, 20).u(ship_type, 8).u(length // 2, 9).u(length - length // 2, 9)
    w.u(beam // 2, 6).u(beam - beam // 2, 6).u(1, 4).u(0, 20).u(50, 8).text(destination, 20)
    w.u(0, 1).u(0, 1)
    return w.payload()


def vdm_sentences(payload: str, fill: int, seq: int = 0) -> list[str]:
    """``!AIVDM`` sentence bodies (without ``!`` and checksum) for a payload, split into
    fragments of at most 60 characters."""
    parts = [payload[i : i + 60] for i in range(0, len(payload), 60)] or [""]
    n = len(parts)
    return [
        f"AIVDM,{n},{i},{seq if n > 1 else ''},A,{p},{fill if i == n else 0}"
        for i, p in enumerate(parts, 1)
    ]
