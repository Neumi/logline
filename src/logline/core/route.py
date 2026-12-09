"""Waypoints, routes and the navigation along them.

Waypoints are single marks; a route is an ordered list of points (each a copy, so a
route stays as planned when a waypoint is moved). Both are versioned records
(storage/records.py). One route or waypoint can be *active* (``ActiveNav``,
``<data_dir>/settings/active.json``): the navigation state then carries distance and
bearing to the next point (DTW, BTW), cross-track error (XTE), velocity made good
towards it (VMG) and the ETA, and moves on to the next leg on arrival.

Distances are nautical miles on a sphere (great circles), bearings degrees true.
"""

import itertools
import math
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from logline.core.clock import isoformat

EARTH_RADIUS_NM = 3440.065
MIN_SPEED_KN = 0.2  # slower: no ETA
MAX_ROUTE_POINTS = 500


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _check_position(lat: float, lon: float) -> None:
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError(f"position {lat}, {lon} is outside -90…90 / -180…180")


class Waypoint(_Strict):
    name: str = Field(min_length=1, max_length=100)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    symbol: Literal["mark", "anchor", "harbour", "danger", "fuel", "diamond"] = "mark"
    notes: str = Field(default="", max_length=2000)


class RoutePoint(_Strict):
    name: str = Field(default="", max_length=100)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class Route(_Strict):
    name: str = Field(min_length=1, max_length=100)
    points: list[RoutePoint] = Field(min_length=2, max_length=MAX_ROUTE_POINTS)
    color: str = Field(default="#ff4fd8", pattern=r"^#[0-9a-fA-F]{6}$")
    notes: str = Field(default="", max_length=2000)

    @field_validator("points")
    @classmethod
    def _named(cls, pts: list[RoutePoint]) -> list[RoutePoint]:
        """Unnamed points are numbered: WP1, WP2, …"""
        return [
            p if p.name else p.model_copy(update={"name": f"WP{i}"}) for i, p in enumerate(pts, 1)
        ]


class ActiveNav(_Strict):
    """What the boat is navigating to: a route (``leg`` = index of the point it is
    heading for, from 1) or a single waypoint, by record id, or a position on the chart
    (``kind`` "position": ``lat``, ``lon``, ``name``; no record). ``kind`` None: nothing."""

    kind: Literal["route", "waypoint", "position"] | None = None
    id: str | None = None
    leg: int = Field(default=1, ge=1)
    reverse: bool = False
    started: str | None = None  # when it was activated (ISO)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    name: str | None = Field(default=None, max_length=100)


# --- spherical geometry --------------------------------------------------------------


def distance_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_NM * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial great-circle bearing from point 1 to point 2, degrees true 0-360."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def cross_track_nm(
    lat: float, lon: float, a: tuple[float, float], b: tuple[float, float]
) -> tuple[float, float]:
    """(cross-track error, along-track distance) of a position against the great circle
    a → b. XTE > 0: the boat is to starboard of the track (steer to port)."""
    d13 = distance_nm(a[0], a[1], lat, lon) / EARTH_RADIUS_NM
    t13 = math.radians(bearing_deg(a[0], a[1], lat, lon))
    t12 = math.radians(bearing_deg(a[0], a[1], b[0], b[1]))
    xt = math.asin(max(-1.0, min(1.0, math.sin(d13) * math.sin(t13 - t12))))
    cos_xt = math.cos(xt)
    at = math.acos(max(-1.0, min(1.0, math.cos(d13) / cos_xt))) if cos_xt else 0.0
    if math.cos(t13 - t12) < 0:
        at = -at
    return xt * EARTH_RADIUS_NM, at * EARTH_RADIUS_NM


def angle_diff(a: float, b: float) -> float:
    """a - b folded into -180…180."""
    return (a - b + 180) % 360 - 180


def route_legs(points: list[RoutePoint]) -> list[dict[str, Any]]:
    """Per leg: from, to, distance (nm), bearing (degrees true)."""
    return [
        {
            "from": a.name,
            "to": b.name,
            "distance": distance_nm(a.lat, a.lon, b.lat, b.lon),
            "bearing": bearing_deg(a.lat, a.lon, b.lat, b.lon),
        }
        for a, b in itertools.pairwise(points)
    ]


def route_summary(route: Route) -> dict[str, Any]:
    legs = route_legs(route.points)
    return {"legs": legs, "distance": sum(leg["distance"] for leg in legs)}


# --- navigation along a route ---------------------------------------------------------


def _eta(now: datetime, distance: float, speed: float | None) -> str | None:
    if speed is None or speed < MIN_SPEED_KN:
        return None
    return isoformat(now + timedelta(hours=distance / speed))


def navigate(
    points: list[RoutePoint],
    leg: int,
    lat: float | None,
    lon: float | None,
    cog: float | None,
    sog: float | None,
    now: datetime,
    arrival_radius_nm: float,
) -> tuple[dict[str, Any], int]:
    """Navigation values towards ``points[leg]`` (leg ≥ 1 on a route; a single waypoint:
    ``points`` = [the boat's start, the waypoint], leg 1), and the leg to use next time:
    on arrival (inside the arrival radius, or past the waypoint along the leg) the next.

    Returns ``(values, leg)``; values hold None where the position or speed is missing.
    """
    leg = max(1, min(leg, len(points) - 1))
    target, start = points[leg], points[leg - 1]
    out: dict[str, Any] = {
        "leg": leg,
        "legs": len(points) - 1,
        "from": start.name,
        "to": target.name,
        "to_lat": target.lat,
        "to_lon": target.lon,
        "leg_bearing": bearing_deg(start.lat, start.lon, target.lat, target.lon),
        "leg_distance": distance_nm(start.lat, start.lon, target.lat, target.lon),
        "dtw": None,
        "btw": None,
        "xte": None,
        "vmg": None,
        "steer": None,  # degrees to turn towards the waypoint, + = to starboard
        "ttg_s": None,
        "eta": None,
        "remaining": None,
        "eta_final": None,
        "arrived": False,
        "finished": False,
    }
    if lat is None or lon is None:
        return out, leg
    dtw = distance_nm(lat, lon, target.lat, target.lon)
    btw = bearing_deg(lat, lon, target.lat, target.lon)
    xte, along = cross_track_nm(lat, lon, (start.lat, start.lon), (target.lat, target.lon))
    passed = along >= out["leg_distance"]
    if dtw <= arrival_radius_nm or passed:
        out["arrived"] = True
        if leg + 1 < len(points):
            return navigate(points, leg + 1, lat, lon, cog, sog, now, arrival_radius_nm)
        out["finished"] = True
    later = sum(
        distance_nm(a.lat, a.lon, b.lat, b.lon)
        for a, b in zip(points[leg:], points[leg + 1 :], strict=False)
    )
    vmg = (
        sog * math.cos(math.radians(angle_diff(cog, btw)))
        if sog is not None and cog is not None
        else None
    )
    out.update(
        dtw=dtw,
        btw=btw,
        xte=xte,
        vmg=vmg,
        steer=angle_diff(btw, cog) if cog is not None else None,
        ttg_s=dtw / vmg * 3600 if vmg is not None and vmg >= MIN_SPEED_KN else None,
        eta=_eta(now, dtw, vmg),
        remaining=dtw + later,
        eta_final=_eta(now, dtw + later, sog),
    )
    return out, leg
