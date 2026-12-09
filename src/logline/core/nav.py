"""Navigation state: the boat's position, motion, depth and wind, its track, and the
navigation along the active route (core/route.py).

Resolved twice a second by the runtime from the latest values of the channels the boat
setup names (core/boats.py) and published to every browser. Values older than
``NavSettings.max_age_s`` count as missing.
"""

import math
from collections import deque
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any

from logline.core.boats import BoatSetup, NavSettings
from logline.core.clock import isoformat
from logline.core.despike import SpikeFilter
from logline.core.health import age_state
from logline.core.latest import LatestValues
from logline.core.model import Quality
from logline.core.route import RoutePoint, navigate

DEFAULT_STALE_AFTER = 5.0  # s, as a source's default (config.SourceConfig.stale_after)


def _resolve(latest: LatestValues, ref: str | None, now: datetime, max_age: float) -> float | None:
    if not ref:
        return None
    sign = -1.0 if ref.startswith("-") else 1.0
    ch = latest.get(ref.lstrip("-"))
    if ch is None or ch.quality is Quality.BAD:
        return None
    if isinstance(ch.value, bool) or not isinstance(ch.value, int | float):
        return None
    if not math.isfinite(ch.value) or (now - ch.received).total_seconds() > max_age:
        return None
    return sign * float(ch.value)


def any_source(
    latest: LatestValues,
    ref: str | None,
    now: datetime,
    max_age: float,
    sources: Sequence[str] | None = None,
) -> str | None:
    """``*.field`` → the channel of the first source (in ``sources``, else as first seen)
    with a current value of ``field``, so separate devices (a GPS, an echo sounder, …) and
    a multiplexer all work; one without a current value if none has one. Other references
    as they are (a leading ``-`` kept)."""
    if not ref or not ref.lstrip("-").startswith("*."):
        return ref
    sign, field = ("-" if ref.startswith("-") else ""), ref.lstrip("-")[2:]
    if sources is None:
        names = [k.rsplit(".", 1)[0] for k in latest.names() if k.endswith(f".{field}")]
    else:
        names = list(sources)
    found = [f"{sign}{n}.{field}" for n in names if latest.get(f"{n}.{field}") is not None]
    for channel in found:
        if _resolve(latest, channel, now, max_age) is not None:
            return channel
    return found[0] if found else None


def _fix_time(latest: LatestValues, ref: str | None) -> datetime | None:
    ch = latest.get(ref.lstrip("-")) if ref else None
    return ch.received if ch else None


def true_wind(
    awa: float | None, aws: float | None, speed: float | None, heading: float | None
) -> dict[str, float | None]:
    """True wind from the apparent wind (angle from the bow, speed) and the boat's speed
    (through the water if known, else over ground) and heading.

    ``angle``: true wind angle from the bow (-180…180, + = starboard), ``speed`` knots,
    ``direction``: where it blows from, degrees true (needs the heading)."""
    none: dict[str, float | None] = {"angle": None, "speed": None, "direction": None}
    if awa is None or aws is None:
        return none
    v = speed or 0.0
    a = math.radians(awa)
    # apparent wind as a vector in the boat's frame (x ahead, y to starboard), "from"
    x, y = aws * math.cos(a) - v, aws * math.sin(a)
    tws = math.hypot(x, y)
    twa = math.degrees(math.atan2(y, x)) if tws > 1e-9 else 0.0
    direction = (heading + twa) % 360 if heading is not None else None
    return {"angle": twa, "speed": tws, "direction": direction}


TrackPoint = tuple[datetime, float, float, float | None]


class Track:
    """Boat positions, one point per *new* fix (repeated values are not duplicated);
    value: speed over ground."""

    def __init__(self, max_points: int) -> None:
        self.points: deque[TrackPoint] = deque(maxlen=max_points)
        self._last_fix: datetime | None = None

    def add(
        self, fix: datetime | None, lat: float | None, lon: float | None, v: float | None
    ) -> None:
        if fix is None or fix == self._last_fix or lat is None or lon is None:
            return
        if not (math.isfinite(lat) and math.isfinite(lon)):
            return
        self._last_fix = fix
        self.points.append((fix, lat, lon, v))

    def since(self, t: datetime) -> list[list[Any]]:
        return [[isoformat(ts), lat, lon, v] for ts, lat, lon, v in self.points if ts >= t]

    def prune(self, cutoff: datetime) -> None:
        while self.points and self.points[0][0] < cutoff:
            self.points.popleft()

    def clear(self) -> None:
        self.points.clear()


class NavTracker:
    def __init__(self, max_points: int = 200_000) -> None:
        self.track = Track(max_points)
        self.state: dict[str, Any] = {}
        self._depth_filter = SpikeFilter()

    def update(
        self,
        latest: LatestValues,
        s: NavSettings,
        boat: BoatSetup | None,
        now: datetime,
        route: list[RoutePoint] | None = None,
        leg: int = 1,
        stale_after: Callable[[str], float] = lambda channel: DEFAULT_STALE_AFTER,
        sources: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """``route``: the points of the active route (a single waypoint: the start and
        the waypoint), ``leg`` the index of the point steered for. ``stale_after(channel)``:
        the stale time of the source sending ``channel``.

        ``sources``: the source names in order, for ``*.field`` channels (``any_source``).

        The leg to use next time is in ``state["navigation"]["leg"]``."""
        refs = boat.channels.model_dump() if boat else {}
        # lat and lon from the same source: the one that has the position
        refs["lat"] = any_source(latest, refs.get("lat"), now, s.max_age_s, sources)
        if (refs.get("lon") or "").lstrip("-").startswith("*.") and refs["lat"]:
            refs["lon"] = refs["lat"].rsplit(".", 1)[0].lstrip("-") + ".lon"
        refs = {k: any_source(latest, v, now, s.max_age_s, sources) for k, v in refs.items()}

        def get(name: str) -> float | None:
            return _resolve(latest, refs.get(name), now, s.max_age_s)

        lat, lon = get("lat"), get("lon")
        heading, cog, sog, stw = get("heading"), get("cog"), get("sog"), get("stw")
        fix = _fix_time(latest, refs.get("lat"))
        depth, depth_outlier = self._depth(get("depth"), _fix_time(latest, refs.get("depth")))
        transducer = boat.transducer_offset.down if boat else 0.0
        draft = boat.draft if boat else 0.0
        water_depth = None if depth is None else depth + transducer
        under_keel = None if water_depth is None else water_depth - draft
        awa, aws = get("wind_angle"), get("wind_speed")
        apparent = None if awa is None else (awa + 180) % 360 - 180
        wind = {
            "apparent_angle": apparent,
            "apparent_speed": aws,
            **{f"true_{k}": v for k, v in true_wind(awa, aws, stw or sog, heading or cog).items()},
        }
        self.track.add(fix, lat, lon, sog)
        age = (now - fix).total_seconds() if fix else None
        stale = stale_after(refs["lat"].lstrip("-")) if refs.get("lat") else DEFAULT_STALE_AFTER

        navigation = None
        if route and len(route) >= 2:
            navigation, _ = navigate(route, leg, lat, lon, cog, sog, now, s.arrival_radius_nm)

        alarms = []
        if under_keel is not None and under_keel < s.shallow_alarm_m:
            alarms.append({"id": "shallow", "text": f"Shallow: {under_keel:.1f} m under the keel"})
        if lat is None and fix is not None:
            alarms.append({"id": "position", "text": "No current position"})
        if navigation and navigation["finished"]:
            alarms.append({"id": "arrived", "text": f"Arrived at {navigation['to']}"})

        self.state = {
            "time": isoformat(now),
            "boat": {
                "id": boat.id if boat else None,
                "lat": lat,
                "lon": lon,
                "heading": heading,
                "cog": cog,
                "sog": sog,
                "stw": stw,
                "depth": depth,  # below the transducer
                "depth_outlier": depth_outlier,
                "water_depth": water_depth,  # below the waterline
                "depth_under_keel": under_keel,
                "wind": wind,
                "water_temp": get("water_temp"),
            },
            "fix": isoformat(fix) if fix else None,
            "fix_state": age_state(age, stale, s.max_age_s).value,
            "navigation": navigation,
            "alarms": alarms,
        }
        return self.state

    def _depth(
        self, depth: float | None, fix: datetime | None
    ) -> tuple[float | None, float | None]:
        """(depth, the outlier ignored or None): a single wild reading of the sounder is
        not shown; the last good one stands in."""
        if depth is None or fix is None or self._depth_filter.check(fix.timestamp(), depth):
            return depth, None
        good = self._depth_filter.good
        return (good[1] if good else None), depth

    def tracks(self, since: datetime) -> dict[str, Any]:
        """Track points ``[time, lat, lon, sog]``."""
        return {"boat": self.track.since(since)}

    def prune(self, keep_minutes: float, now: datetime) -> None:
        self.track.prune(now - timedelta(minutes=keep_minutes))
