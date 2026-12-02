"""Small-area geodesy (local tangent plane), mirrors web/static/geo.js.

Accurate to well under a metre within a few km — enough for boat geometry and the ruler.
Route legs use great circles (core/route.py).
"""

import math

M_PER_DEG = 111_320.0


def to_enu(lat0: float, lon0: float, lat: float, lon: float) -> tuple[float, float]:
    """lat/lon → metres (east, north) of an origin."""
    return (lon - lon0) * M_PER_DEG * math.cos(math.radians(lat0)), (lat - lat0) * M_PER_DEG


def from_enu(lat0: float, lon0: float, e: float, n: float) -> tuple[float, float]:
    return lat0 + n / M_PER_DEG, lon0 + e / (M_PER_DEG * math.cos(math.radians(lat0)))


def body_to_enu(forward: float, starboard: float, heading: float) -> tuple[float, float]:
    h = math.radians(heading)
    return (
        forward * math.sin(h) + starboard * math.cos(h),
        forward * math.cos(h) - starboard * math.sin(h),
    )


def boat_point(
    ant_lat: float,
    ant_lon: float,
    heading: float,
    gnss: tuple[float, float],
    point: tuple[float, float],
) -> tuple[float, float]:
    """lat/lon of a point on the boat (forward, starboard) given the GNSS antenna position
    and its offset (forward, starboard), both relative to the boat reference point."""
    e, n = body_to_enu(point[0] - gnss[0], point[1] - gnss[1], heading)
    return from_enu(ant_lat, ant_lon, e, n)


def range_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[float, float]:
    e, n = to_enu(lat1, lon1, lat2, lon2)
    return math.hypot(e, n), (math.degrees(math.atan2(e, n)) + 360) % 360
