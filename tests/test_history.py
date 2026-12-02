from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from logline.api.app import create_app
from logline.config import AppConfig, SourceConfig, StorageConfig
from logline.core.model import Quality, Sample
from logline.core.runtime import Runtime
from logline.plugins import Registry
from logline.storage.timeseries import TimeSeriesStore

T0 = datetime(2026, 10, 30, 12, 0, 0, tzinfo=UTC)


def sample(seconds: float, quality: Quality = Quality.GOOD, **fields: object) -> Sample:
    return Sample(
        "rov",
        "json",
        T0 + timedelta(seconds=seconds),
        fields,
        units={"depth": "m"},
        quality=quality,
    )


async def test_buckets_average_min_max(tmp_path: Path) -> None:
    store = TimeSeriesStore(tmp_path / "ts.sqlite")
    await store.open()
    for s, d in [(0.1, 10.0), (0.5, 12.0), (0.9, 11.0), (1.2, 20.0)]:
        store.record(sample(s, depth=d, mode="auto", ok=True))  # text/bool fields are skipped
    store.record(sample(1.5, Quality.BAD, depth=9999.0))  # bad samples are not recorded
    await store.flush()  # only the finished first bucket

    r = await store.query(["rov.depth", "rov.mode"], T0, T0 + timedelta(seconds=10))
    s = r["series"]["rov.depth"]
    assert s["unit"] == "m"
    assert s["t"] == [T0.timestamp(), T0.timestamp() + 1]  # second one still pending
    assert s["v"][0] == pytest.approx(11.0)
    assert (s["lo"][0], s["hi"][0]) == (10.0, 12.0)
    assert s["v"][1] == 20.0
    assert r["series"]["rov.mode"]["t"] == []
    assert [c["channel"] for c in await store.channels()] == ["rov.depth"]
    await store.close()


async def test_query_downsamples_and_prunes(tmp_path: Path) -> None:
    store = TimeSeriesStore(tmp_path / "ts.sqlite")
    await store.open()
    for i in range(600):
        store.record(sample(i + 0.5, depth=float(i)))
    store.close_stale_buckets(T0 + timedelta(seconds=700))
    assert await store.flush() == 600

    r = await store.query(["rov.depth"], T0, T0 + timedelta(seconds=600), max_points=60)
    s = r["series"]["rov.depth"]
    assert r["step"] == 10
    assert len(s["t"]) == 60
    assert s["v"][0] == pytest.approx(4.5)
    assert (s["lo"][0], s["hi"][0]) == (0.0, 9.0)

    assert await store.prune(T0 + timedelta(seconds=300)) == 300
    r = await store.query(["rov.depth"], T0, T0 + timedelta(seconds=600), max_points=600)
    assert r["series"]["rov.depth"]["t"][0] == T0.timestamp() + 300
    await store.close()

    # survives a restart
    store = TimeSeriesStore(tmp_path / "ts.sqlite")
    await store.open()
    r = await store.query(["rov.depth"], T0, T0 + timedelta(seconds=600))
    assert len(r["series"]["rov.depth"]["t"]) == 300
    await store.close()


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = AppConfig(
        storage=StorageConfig(data_dir=tmp_path / "data"),
        sources=[
            SourceConfig(
                name="nmea",
                kind="sim-boat",
                parser="nmea",
                options={"rate_hz": 20},
                color="#ff8800",
            ),
        ],
    )
    runtime = Runtime(config, registry=Registry.default(load_entry_points=False))
    with TestClient(create_app(runtime)) as c:
        yield c


def test_history_and_channels_api(client: TestClient) -> None:
    import time

    for _ in range(100):
        chans = {c["channel"]: c for c in client.get("/api/channels").json()}
        if "nmea.sog" in chans and "nmea.depth_below_transducer" in chans:
            break
        time.sleep(0.05)
    t = chans["nmea.sog"]
    assert (t["source"], t["field"], t["color"]) == ("nmea", "sog", "#ff8800")
    assert isinstance(t["value"], float)
    assert chans["nmea.depth_below_transducer"]["color"].startswith("#")

    r = client.get(
        "/api/history",
        params={"channel": ["nmea.sog", "nmea.depth_below_transducer"], "minutes": 5},
    )
    assert r.status_code == 200
    body = r.json()
    assert set(body["series"]) == {"nmea.sog", "nmea.depth_below_transducer"}
    assert body["series"]["nmea.sog"]["t"]  # at least the pending bucket

    end = datetime.now(UTC)
    bad = {
        "channel": "nmea.sog",
        "start": end.isoformat(),
        "end": (end - timedelta(1)).isoformat(),
    }
    assert client.get("/api/history", params=bad).status_code == 422
    assert client.get("/api/history").status_code == 422  # channel required


def test_pages_and_redirects(client: TestClient) -> None:
    for page in (
        "/",
        "/instruments",
        "/routes",
        "/data",
        "/settings/sources",
        "/settings/boat",
        "/settings/map",
    ):
        r = client.get(page)
        assert r.status_code == 200, page
        assert "<script" in r.text and "Logline" in r.text
    for old, new in (("/settings", "/settings/sources"), ("/sources", "/settings/sources")):
        r = client.get(old, follow_redirects=False)
        assert r.status_code in (301, 302, 307, 308), old
        assert r.headers["location"] == new
    for asset in ("plotter.js", "basemap.js", "data.js", "charts.js", "vendor/uplot/uPlot.esm.js"):
        assert client.get(f"/static/{asset}").status_code == 200, asset
