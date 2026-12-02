import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import ClassVar

import pytest

from logline.config import AppConfig, ConfigError, SourceConfig, StorageConfig
from logline.core.bus import TOPIC_SAMPLE
from logline.core.health import SourceState
from logline.core.model import Sample
from logline.core.runtime import BACKOFF_MIN, ReplaySettings, Runtime
from logline.plugins import Registry
from logline.sources.base import Source
from logline.sources.replay import ReplayClock
from logline.storage.rawlog import iter_raw


async def wait_for(predicate, timeout: float = 5.0) -> None:  # type: ignore[no-untyped-def]
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


async def test_simulators_end_to_end(sim_config: AppConfig) -> None:
    rt = Runtime(sim_config, registry=Registry.default(load_entry_points=False))
    await rt.start()
    try:
        with rt.bus.subscribe(TOPIC_SAMPLE) as sub:
            await wait_for(
                lambda: rt.latest.get("nmea.depth_below_transducer") and rt.latest.get("nmea.lat")
            )
            _, sample = await sub.get()
            assert isinstance(sample, Sample)

        await wait_for(lambda: rt.health["nmea"].state is SourceState.OK)
        report = rt.health_report()
        assert {s["name"] for s in report["sources"]} == {"nmea"}
        await wait_for(lambda: rt.nav.state.get("boat", {}).get("lat") is not None)
        boat = rt.nav.state["boat"]
        assert boat["sog"] > 4 and boat["depth_under_keel"] is not None
        assert boat["wind"]["true_direction"] is not None
        assert rt.nav.tracks(datetime.now(UTC) - timedelta(minutes=5))["boat"]
    finally:
        await rt.stop()

    raw_root = sim_config.storage.data_dir / "raw"
    assert next(iter_raw(raw_root, "nmea")).data.startswith(b"$GPZDA")


class CrashingSource(Source):
    kind: ClassVar[str] = "crash"

    async def run(self) -> None:
        self.emit(b"not nmea")
        raise RuntimeError("device unplugged")


async def test_crashing_source_is_restarted_and_parse_errors_counted(tmp_path: Path) -> None:
    reg = Registry.default(load_entry_points=False)
    reg.sources["crash"] = CrashingSource
    config = AppConfig(
        storage=StorageConfig(data_dir=tmp_path),
        sources=[SourceConfig(name="bad", kind="crash", parser="nmea")],
    )
    rt = Runtime(config, registry=reg)
    await rt.start()
    try:
        await wait_for(lambda: rt.health["bad"].restarts >= 1, timeout=BACKOFF_MIN + 3)
        h = rt.health["bad"]
        assert h.parse_errors >= 1
        assert h.last_error and "device unplugged" in h.last_error
    finally:
        await rt.stop()


def test_build_rejects_bad_plugin_config(tmp_path: Path) -> None:
    def build(**kw: object) -> None:
        cfg = AppConfig(
            storage=StorageConfig(data_dir=tmp_path),
            sources=[SourceConfig(name="s", **kw)],  # type: ignore[arg-type]
        )
        Runtime(cfg, registry=Registry.default(load_entry_points=False)).build()

    with pytest.raises(ConfigError, match="unknown kind"):
        build(kind="nope")
    with pytest.raises(ConfigError, match="unknown parser"):
        build(kind="sim-boat", parser="nope")
    with pytest.raises(ConfigError, match="options"):
        build(kind="udp", options={"port": "not a port"})
    with pytest.raises(ConfigError, match="parser_options"):
        build(kind="udp", options={"port": 1234}, parser="nmea", parser_options={"x": 1})


async def test_replay_reproduces_recording(sim_config: AppConfig, tmp_path: Path) -> None:
    reg = Registry.default(load_entry_points=False)
    live = Runtime(sim_config, registry=reg)
    await live.start()
    await wait_for(lambda: live.health["nmea"].messages >= 10)
    await live.stop()
    recorded = live.health["nmea"].messages
    raw_root = sim_config.storage.data_dir / "raw"

    replay = Runtime(sim_config, registry=reg, replay=ReplaySettings(raw_root, speed=100))
    await replay.start()
    try:
        await wait_for(lambda: replay.health["nmea"].state is SourceState.STOPPED)
        assert replay.health["nmea"].messages == recorded
        assert replay.latest.get("nmea.sog") is not None
        assert replay.rawlog is None
        assert replay.records.path.name == "records-replay.sqlite"
    finally:
        await replay.stop()


async def test_udp_source_receives_datagrams(tmp_path: Path) -> None:
    import socket

    from logline.parsers.nmea import build_sentence

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = AppConfig(
        storage=StorageConfig(data_dir=tmp_path),
        sources=[
            SourceConfig(
                name="nav",
                kind="udp",
                parser="nmea",
                options={"host": "127.0.0.1", "port": port},
            )
        ],
    )
    rt = Runtime(config, registry=Registry.default(load_entry_points=False))
    await rt.start()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tx:

            def send() -> bool:
                tx.sendto(build_sentence("HEHDT,42.0,T").encode(), ("127.0.0.1", port))
                return rt.latest.get("nav.heading") is not None

            await wait_for(send)
        heading = rt.latest.get("nav.heading")
        assert heading is not None and heading.value == 42.0
    finally:
        await rt.stop()


def test_replay_clock_tells_the_replayed_time() -> None:
    # The navigation state judges value ages on this clock during a replay.
    start = datetime(2026, 11, 1, 18, 0, tzinfo=UTC)
    clock = ReplayClock(start, speed=100.0)

    async def run() -> datetime:
        assert clock.now() == start
        await clock.wait_until(start + timedelta(seconds=2))  # 0.02 s of wall time
        return clock.now()

    t = asyncio.run(run())
    assert start + timedelta(seconds=2) <= t < start + timedelta(seconds=30)
