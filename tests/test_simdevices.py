"""One simulated source per device on board (sources/simulator.py) and ``*.field`` boat
channels that take a value from whichever source sends it (core/nav.py any_source)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from logline.api.app import create_app
from logline.config import AppConfig, SourceConfig, StorageConfig
from logline.core.latest import LatestValues
from logline.core.model import RawMessage, Sample
from logline.core.nav import any_source
from logline.core.runtime import Runtime
from logline.parsers.nmea import NmeaOptions, NmeaParser
from logline.plugins import Registry
from logline.sources.simulator import (
    SIM_DEVICES,
    BoatSimOptions,
    boat_state,
    compass_sentences,
    echosounder_sentences,
    gps_sentences,
    log_sentences,
    sentences,
    wind_sentences,
)
from test_runtime import wait_for

T0 = datetime(2026, 6, 1, 12, tzinfo=UTC)
DEVICES = ["gps", "compass", "echosounder", "log", "wind", "ais"]


def test_each_device_sends_only_its_own_sentences() -> None:
    b = boat_state(T0.timestamp(), BoatSimOptions())
    kinds = {
        "gps": gps_sentences(T0, b),
        "compass": compass_sentences(b),
        "echosounder": echosounder_sentences(b),
        "log": log_sentences(b),
        "wind": wind_sentences(b),
    }
    assert [s[3:6] for s in kinds["gps"]] == ["ZDA", "RMC", "GGA", "VTG"]
    assert [s[3:6] for s in kinds["compass"]] == ["HDG", "HDT"]
    assert [s[3:6] for s in kinds["echosounder"]] == ["DPT", "MTW"]
    assert [s[3:6] for s in kinds["log"]] == ["VHW"]
    assert [s[3:6] for s in kinds["wind"]] == ["MWV"]
    # the multiplexer (sim-boat) sends all of them
    assert sorted(sentences(T0, b)) == sorted(line for v in kinds.values() for line in v)
    p = NmeaParser("x", NmeaOptions())
    fields = {
        k: {f for s in p.parse(RawMessage("x", T0, "\r\n".join(v).encode())) for f in s.fields}
        for k, v in kinds.items()
    }
    assert {"lat", "lon", "sog", "cog"} <= fields["gps"]
    assert "heading" in fields["compass"]
    assert {"depth_below_transducer", "water_temp"} <= fields["echosounder"]
    assert "stw" in fields["log"]
    assert {"wind_angle", "wind_speed"} <= fields["wind"]


def test_simulated_devices_in_the_order_on_board(tmp_path: Path) -> None:
    kinds = [f"sim-{d}" for d in DEVICES] + ["sim-openecho", "sim-boat"]
    assert [c.kind for c in SIM_DEVICES] == kinds
    rt = Runtime(AppConfig(storage=StorageConfig(data_dir=tmp_path)),
                 registry=Registry.default(load_entry_points=False))  # fmt: skip
    with TestClient(create_app(rt)) as client:
        kinds = list(client.get("/api/plugins").json()["sources"])
    sims = [k for k in kinds if k.startswith("sim-")]
    assert sims == [c.kind for c in SIM_DEVICES]
    assert kinds[-len(sims) :] == sims  # after the real connections


def sample(source: str, received: datetime, **fields: float) -> Sample:
    return Sample(source, "nav", received, fields)


def test_any_source_takes_the_first_with_a_current_value() -> None:
    latest = LatestValues()
    now = T0
    latest.update(sample("gps2", now, lat=54.1, lon=10.1))
    latest.update(sample("gps1", now - timedelta(minutes=5), lat=54.2, lon=10.2))  # old
    assert any_source(latest, "*.lat", now, 10, ["gps1", "gps2"]) == "gps2.lat"
    latest.update(sample("gps1", now, lat=54.2, lon=10.2))
    assert any_source(latest, "*.lat", now, 10, ["gps1", "gps2"]) == "gps1.lat"
    assert any_source(latest, "-*.lat", now, 10, ["gps1", "gps2"]) == "-gps1.lat"
    assert any_source(latest, "*.lat", now, 10) == "gps2.lat"  # no order: as first seen
    assert any_source(latest, "*.depth", now, 10, ["gps1"]) is None
    assert any_source(latest, "gps2.lat", now, 10, ["gps1"]) == "gps2.lat"  # as it is


async def test_separate_devices_make_one_boat(tmp_path: Path) -> None:
    config = AppConfig(
        storage=StorageConfig(data_dir=tmp_path, raw_flush_interval=0.1),
        sources=[
            SourceConfig(
                name=f"{d}-sim",
                kind=f"sim-{d}",
                parser="nmea",
                options={} if d == "ais" else {"rate_hz": 20},
            )
            for d in DEVICES
        ],
    )
    rt = Runtime(config, registry=Registry.default(load_entry_points=False))
    await rt.start()
    try:
        await wait_for(lambda: rt.latest.get("echosounder-sim.depth_below_transducer"))
        await wait_for(lambda: all(
            rt.nav.state.get("boat", {}).get(k) is not None
            for k in ("lat", "heading", "stw", "depth", "water_temp")
        ))  # fmt: skip
        boat = rt.nav.state["boat"]
        assert boat["sog"] > 4 and boat["depth_under_keel"] is not None
        await wait_for(lambda: rt.nav.state["boat"]["wind"]["true_direction"] is not None)
        assert rt.latest.get("gps-sim.lat") and not rt.latest.get("compass-sim.lat")
        await wait_for(lambda: rt.ais_state)  # the AIS receiver's vessels, around the boat
    finally:
        await rt.stop()
