"""Route maths (core/route.py) and the navigation state (core/nav.py): distances,
bearings, cross-track error, leg switching, ETA and true wind."""

import math
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from logline.core.boats import DEFAULT_BOATS, BoatChannels, NavSettings
from logline.core.latest import LatestValues
from logline.core.model import Sample
from logline.core.nav import NavTracker, true_wind
from logline.core.route import (
    Route,
    RoutePoint,
    angle_diff,
    bearing_deg,
    cross_track_nm,
    distance_nm,
    navigate,
    route_summary,
)

T = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)


def test_distance_and_bearing() -> None:
    # one minute of latitude is one nautical mile
    assert distance_nm(54.0, 10.0, 54.0 + 1 / 60, 10.0) == pytest.approx(1.0, rel=1e-3)
    assert bearing_deg(54.0, 10.0, 55.0, 10.0) == pytest.approx(0.0, abs=1e-9)
    assert bearing_deg(54.0, 10.0, 54.0, 11.0) == pytest.approx(89.6, abs=0.1)  # great circle
    assert bearing_deg(54.0, 10.0, 53.0, 10.0) == pytest.approx(180.0)
    assert bearing_deg(0.0, 10.0, 0.0, 9.0) == pytest.approx(270.0)
    assert angle_diff(10, 350) == pytest.approx(20) and angle_diff(350, 10) == pytest.approx(-20)


def test_cross_track_sign_and_along_track() -> None:
    a, b = (54.0, 10.0), (55.0, 10.0)  # due north
    xte, along = cross_track_nm(54.5, 10.02, a, b)  # east of the track: to starboard
    assert xte > 0 and xte == pytest.approx(0.7, abs=0.02)
    assert along == pytest.approx(30.0, abs=0.1)
    xte, _ = cross_track_nm(54.5, 9.98, a, b)
    assert xte < 0
    _, along = cross_track_nm(53.9, 10.0, a, b)  # behind the start
    assert along < 0


def test_route_names_points_and_sums_legs() -> None:
    r = Route(
        name="R",
        points=[
            {"lat": 54.0, "lon": 10.0},
            {"lat": 54.1, "lon": 10.0, "name": "Buoy"},
            {"lat": 54.1, "lon": 10.2},
        ],
    )
    assert [p.name for p in r.points] == ["WP1", "Buoy", "WP3"]
    s = route_summary(r)
    assert len(s["legs"]) == 2 and s["legs"][0]["to"] == "Buoy"
    assert s["distance"] == pytest.approx(6.0 + 7.05, abs=0.05)
    with pytest.raises(ValidationError):
        Route(name="R", points=[{"lat": 54.0, "lon": 10.0}])  # one point is not a route
    with pytest.raises(ValidationError):
        RoutePoint(lat=91, lon=0)


POINTS = [
    RoutePoint(name=n, lat=lat, lon=lon)
    for n, lat, lon in (("A", 54.0, 10.0), ("B", 54.1, 10.0), ("C", 54.1, 10.2))
]


def test_navigate_towards_the_next_waypoint() -> None:
    # halfway up the first leg, 0.1 nm east of it, heading north at 6 kn
    nav, leg = navigate(POINTS, 1, 54.05, 10.00285, 0.0, 6.0, T, 0.05)
    assert leg == 1 and (nav["from"], nav["to"]) == ("A", "B")
    assert nav["dtw"] == pytest.approx(3.0, abs=0.01)
    assert nav["xte"] == pytest.approx(0.1, abs=0.005)
    assert nav["btw"] == pytest.approx(358.1, abs=0.2)
    assert nav["steer"] == pytest.approx(-1.9, abs=0.2)  # a little to port
    assert nav["vmg"] == pytest.approx(6.0, abs=0.01)
    assert nav["ttg_s"] == pytest.approx(1800, rel=0.01)
    assert nav["eta"].startswith("2026-07-01T12:30")
    assert nav["remaining"] == pytest.approx(3.0 + 7.05, abs=0.05)
    assert not nav["arrived"] and not nav["finished"]


def test_navigate_switches_legs_on_arrival_and_finishes() -> None:
    nav, leg = navigate(POINTS, 1, 54.0995, 10.0, 0.0, 6.0, T, 0.05)  # inside the radius
    assert leg == 2 and nav["to"] == "C" and nav["arrived"] is False
    nav, leg = navigate(POINTS, 1, 54.11, 10.01, 0.0, 6.0, T, 0.01)  # passed B, not close
    assert leg == 2
    nav, leg = navigate(POINTS, 2, 54.1, 10.2, 90.0, 6.0, T, 0.05)
    assert leg == 2 and nav["arrived"] and nav["finished"]


def test_navigate_without_position_or_speed() -> None:
    nav, leg = navigate(POINTS, 1, None, None, None, None, T, 0.05)
    assert leg == 1 and nav["dtw"] is None and nav["to"] == "B"
    assert nav["leg_distance"] == pytest.approx(6.0, abs=0.01)
    nav, _ = navigate(POINTS, 1, 54.05, 10.0, 0.0, 0.1, T, 0.05)  # drifting: no ETA
    assert nav["dtw"] is not None and nav["eta"] is None and nav["ttg_s"] is None
    nav, leg = navigate(POINTS, 9, 54.05, 10.0, None, None, T, 0.05)
    assert leg == 2  # clamped to the last leg


def test_true_wind_from_apparent_wind() -> None:
    # head to wind: apparent = true + boat speed
    w = true_wind(0.0, 16.0, 6.0, 90.0)
    assert w["speed"] == pytest.approx(10.0) and w["angle"] == pytest.approx(0.0, abs=1e-6)
    assert w["direction"] == pytest.approx(90.0)
    # wind on the starboard beam at 10 kn, boat 10 kn: apparent 45° at 14.1 kn
    w = true_wind(45.0, 10 * math.sqrt(2), 10.0, 0.0)
    assert w["speed"] == pytest.approx(10.0) and w["angle"] == pytest.approx(90.0)
    assert w["direction"] == pytest.approx(90.0)
    w = true_wind(315.0, 10 * math.sqrt(2), 10.0, 0.0)  # port side
    assert w["angle"] == pytest.approx(-90.0) and w["direction"] == pytest.approx(270.0)
    assert true_wind(None, 10.0, 5.0, 0.0)["speed"] is None
    assert true_wind(45.0, 10.0, 5.0, None)["direction"] is None


def test_nav_state_from_boat_channels() -> None:
    boat = DEFAULT_BOATS[0].model_copy(update={"channels": BoatChannels(heading="-gyro.yaw")})
    latest, s = LatestValues(), NavSettings(shallow_alarm_m=2.0)
    fields = {
        "lat": 54.5,
        "lon": 10.2,
        "cog": 10.0,
        "sog": 5.0,
        "stw": 4.8,
        "depth_below_transducer": 2.5,
        "wind_angle": 30.0,
        "wind_speed": 15.0,
    }
    latest.update(Sample("nmea", "x", T, fields))
    latest.update(Sample("gyro", "x", T, {"yaw": -12.0}))
    route = [
        RoutePoint(name="start", lat=54.5, lon=10.2),
        RoutePoint(name="mark", lat=54.6, lon=10.2),
    ]
    state = NavTracker().update(latest, s, boat, T + timedelta(seconds=1), route=route, leg=1)
    b = state["boat"]
    assert b["heading"] == 12.0  # negated channel
    assert b["water_depth"] == pytest.approx(2.5 + boat.transducer_offset.down)
    assert b["depth_under_keel"] == pytest.approx(2.5 + boat.transducer_offset.down - boat.draft)
    assert b["wind"]["apparent_angle"] == 30.0 and b["wind"]["true_speed"] is not None
    assert state["fix_state"] == "ok"
    assert state["navigation"]["to"] == "mark" and state["navigation"]["dtw"] == pytest.approx(
        6.0, abs=0.01
    )
    assert [a["id"] for a in state["alarms"]] == ["shallow"]
    # values older than max_age_s count as missing
    old = NavTracker().update(latest, s, boat, T + timedelta(seconds=60))
    assert old["boat"]["lat"] is None and old["navigation"] is None
    assert [a["id"] for a in old["alarms"]] == ["position"]
