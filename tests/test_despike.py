from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from logline.core.boats import DEFAULT_BOATS
from logline.core.despike import SpikeFilter
from logline.core.latest import LatestValues
from logline.core.model import Sample
from logline.core.nav import NavSettings, NavTracker
from logline.storage.timeseries import TimeSeriesStore

T = datetime(2026, 11, 14, 10, 0, 0, tzinfo=UTC)
DEPTH = "nmea.depth_below_transducer"


def test_single_spikes_are_dropped() -> None:
    f = SpikeFilter()
    depth = [10.0 + 0.05 * i for i in range(20)]
    depth[5] = 40.0  # aerated water under the transducer
    depth[12] = 0.5
    kept = [f.check(float(i), d) for i, d in enumerate(depth)]
    assert kept == [i not in (5, 12) for i in range(20)]
    assert f.check(19.0, 9999.0) is True  # the same reading again: the same answer


def test_normal_movement_and_gaps_are_not_outliers() -> None:
    f = SpikeFilter()
    assert f.check(0.0, 10.0)
    assert f.check(1.0, 17.0)  # 7 m: under the jump
    assert f.check(300.0, 600.0)  # 5 min without data: at most 2 m/s more is allowed
    assert not f.check(301.0, 620.0)


def test_a_new_level_is_taken_after_it_holds() -> None:
    f = SpikeFilter()
    f.check(0.0, 10.0)
    kept = [f.check(float(t), 80.0 + 0.01 * t) for t in range(1, 25)]
    assert not any(kept[:9]) and all(kept[10:])  # agreed for 10 s: the new level
    g = SpikeFilter()  # odd readings that do not agree with each other never become one
    g.check(0.0, 10.0)
    assert not any(g.check(float(t), 150.0 if t % 2 else 300.0) for t in range(1, 30))


def test_nav_state_uses_the_last_good_depth() -> None:
    s, tracker, latest = NavSettings(), NavTracker(), LatestValues()
    boat = DEFAULT_BOATS[0]
    state: dict = {}
    for i in range(12):  # shoaling 0.1 m/s, one reading 15 m off
        t = T + timedelta(seconds=i)
        latest.update(
            Sample("nmea", "x", t, {"depth_below_transducer": 20.0 if i == 8 else 5.0 + 0.1 * i})
        )
        state = tracker.update(latest, s, boat, t)
        if i == 8:
            assert state["boat"]["depth"] == pytest.approx(5.7)  # held
            assert state["boat"]["depth_outlier"] == 20.0
    b = state["boat"]
    assert b["depth"] == pytest.approx(6.1) and b["depth_outlier"] is None
    assert b["water_depth"] == pytest.approx(6.1 + boat.transducer_offset.down)
    assert b["depth_under_keel"] == pytest.approx(6.1 + boat.transducer_offset.down - boat.draft)


async def test_history_without_outliers(tmp_path: Path) -> None:
    store = TimeSeriesStore(tmp_path / "ts.sqlite")
    await store.open()
    for i in range(60):
        d = 10.0 + 0.02 * i
        if i == 20:
            d = 50.0
        store.record(
            Sample("nmea", "x", T + timedelta(seconds=i + 0.1), {"depth_below_transducer": d})
        )
    store.record(  # a second with a jump inside: its average is off, left out
        Sample("nmea", "x", T + timedelta(seconds=30.6), {"depth_below_transducer": 25.0})
    )
    store.record(Sample("nmea", "x", T + timedelta(seconds=61), {"depth_below_transducer": 11.22}))
    await store.flush()
    end = T + timedelta(seconds=120)
    raw = (await store.query([DEPTH], T, end, 1000))["series"][DEPTH]
    clean = await store.query([DEPTH], T, end, 1000, frozenset({DEPTH}))
    s = clean["series"][DEPTH]
    assert max(raw["v"]) == 50.0 and len(raw["t"]) == 61
    assert len(s["t"]) == 59 and min(s["v"]) > 9.9 and max(s["hi"]) < 12
    assert T.timestamp() + 20 not in s["t"] and T.timestamp() + 30 not in s["t"]
    coarse = await store.query([DEPTH], T, end, 12, frozenset({DEPTH}))
    assert all(10 <= v <= 11.3 for v in coarse["series"][DEPTH]["v"])  # 10 s buckets
    await store.close()
