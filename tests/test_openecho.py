"""Open Echo sonar: protocol (core/openecho.py), parser, source framing, the simulated
shield, echo lines for the sonar window (core/sonar.py, /ws/sonar) and the raw log switch."""

import base64
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from logline.api.app import create_app
from logline.config import AppConfig, SourceConfig, StorageConfig
from logline.core import openecho as oe
from logline.core.model import RawMessage
from logline.core.runtime import Runtime
from logline.parsers.base import ParseError
from logline.parsers.openecho import OpenEchoOptions, OpenEchoParser, thin
from logline.plugins import Registry
from logline.sources.openecho import OpenEchoSource
from logline.sources.simulator import ECHO_BLINDZONE, echo_samples
from test_runtime import wait_for

T0 = datetime(2026, 6, 1, 12, tzinfo=UTC)
MPS = oe.sample_period(16) * 1500 / 2  # metres per sample at 1500 m/s


def ping(depth_index: int | None, seq: int, n: int = 1800) -> bytes:
    samples = bytearray([20] * n)
    if depth_index is not None:
        samples[depth_index] = 230
    return oe.encode_echo(bytes(samples), depth_index, seq)


def test_packets_found_in_a_noisy_split_stream() -> None:
    settings = oe.encode_settings(1800, 450, 200_000, 10)
    bad = bytearray(ping(500, 1))
    bad[-1] ^= 0xFF  # checksum broken
    stream = b"\x00\xaa\x55\x07noise" + settings + bytes(bad) + ping(600, 2) + b"\xaa"
    r = oe.PacketReader()
    got = []
    for i in range(0, len(stream), 7):  # in small pieces, as from a serial port
        got += r.feed(stream[i : i + 7])
    assert [oe.unpack(p)[0] for p in got] == [oe.PKT_SETTINGS, oe.PKT_ECHO]
    assert r.bad > 0 and r.buf == b"\xaa"  # the trailing half sync is kept
    _, payload = oe.unpack(got[1])
    e = oe.decode_echo(payload)
    assert e and e.depth_index == 600 and e.seq == 2 and len(e.samples) == 1800
    assert e.temperature is None and e.status == 0x60
    assert e.sample_time == pytest.approx(13e-6)
    s = oe.decode_settings(oe.unpack(got[0])[1])
    assert s and s["drive_freq"] == 200_000 and s["num_samples"] == 1800 and s["proto"] == 3


def test_commands() -> None:
    assert oe.build_packet(oe.CMD_GET_SETTINGS) == bytes([0xAA, 0x55, 0x10, 0, 0, 0x10])
    p = oe.set_param(oe.P_STREAMING, 1)
    assert p[:5] == bytes([0xAA, 0x55, 0x11, 5, 0]) and p[5:10] == bytes([11, 1, 0, 0, 0])
    assert oe.xor8(p[2:-1]) == p[-1]


def test_v2_echo_without_status_byte() -> None:
    samples = bytes([10] * 100)
    payload = samples + bytes([50, 0, 0x00, 0x80, 0xFF, 0xFF, 7, 0, 32])  # prescaler 32
    e = oe.decode_echo(payload)
    assert e and len(e.samples) == 100 and e.depth_index == 50 and e.status is None
    assert e.sample_time == pytest.approx(26e-6)


def msg(data: bytes, s: float = 0) -> RawMessage:
    return RawMessage("sonar", T0 + timedelta(seconds=s), data)


def test_parser_depth_is_the_median_a_few_times_a_second() -> None:
    p = OpenEchoParser("sonar", OpenEchoOptions(smoothing=5, depth_rate_hz=2, sonar_rate_hz=5))
    out = p.parse(msg(oe.encode_settings(1800, 450, 200_000, 10)))
    assert out[0].fields["sonar_frequency"] == 200.0
    assert out[0].fields["sonar_range"] == pytest.approx(1800 * MPS, abs=0.01)
    depths, lines = [], []
    for i, idx in enumerate([800, 800, 2000 - 1, 810, 805, 800, None]):  # one outlier
        for s in p.parse(msg(ping(idx if idx != 1999 else 100, i), 0.1 * i)):
            (depths if s.kind == "depth" else lines).append(s)
    assert depths[0].fields["depth_below_transducer"] == pytest.approx(800 * MPS, abs=0.01)
    assert [d.received for d in depths] == [T0, T0 + timedelta(seconds=0.5)]
    assert depths[1].fields["depth_below_transducer"] == pytest.approx(
        800 * MPS, abs=0.01
    )  # 100: out
    assert len(lines) == 4  # 5 lines a second: at 0, 0.2, 0.4 and 0.6 s
    line = lines[0].fields
    values = base64.b64decode(str(line["data"]))
    assert len(values) == 900 and line["bin_m"] == pytest.approx(2 * MPS)
    assert line["frequency"] == 200_000 and line["depth"] == pytest.approx(800 * MPS, abs=0.01)
    # a line holds the strongest of the pings since the one before
    second = base64.b64decode(str(lines[1].fields["data"]))  # the pings at 0.1 and 0.2 s
    assert second[800 // 2] == 230 and second[100 // 2] == 230 and values[100 // 2] == 20
    with pytest.raises(ParseError):
        p.parse(msg(b"$SDDPT,4.2,0.5*7F"))


def test_lost_pings_are_counted() -> None:
    p = OpenEchoParser("sonar", OpenEchoOptions(sonar_rate_hz=50))
    p.parse(msg(ping(500, 10)))
    out = p.parse(msg(ping(500, 14), 1))
    assert [s.fields["lost"] for s in out if s.kind == "sonar"] == [3]


def test_thin_keeps_the_strongest() -> None:
    assert thin(bytes([1, 9, 2, 3, 4, 8, 5]), 3) == (bytes([9, 8, 5]), 3)
    assert thin(bytes(10), 100) == (bytes(10), 1)


def test_source_hands_on_whole_packets() -> None:
    got: list[RawMessage] = []
    src = OpenEchoSource("sonar", OpenEchoSource.Options(port="/dev/null"), got.append)
    data = oe.encode_settings(1800, 450, 40_000, 10) + ping(700, 1)
    src.feed(data[:20])
    src.feed(data[20:])
    assert [m.data for m in got] == [data[: len(data) - len(ping(700, 1))], ping(700, 1)]
    assert src.settings_seen and src.status()["packets"] == 2


def test_simulated_shield_finds_the_bottom() -> None:
    _, found = echo_samples(8.0, 1.0, random.Random(1))
    assert found is not None and found > ECHO_BLINDZONE
    assert found * MPS == pytest.approx(8.0, abs=0.05)


async def test_sonar_lines_and_depth_end_to_end(tmp_path: Path) -> None:
    config = AppConfig(
        storage=StorageConfig(data_dir=tmp_path, raw_flush_interval=0.1),
        sources=[
            SourceConfig(
                name="sonar",
                kind="sim-openecho",
                parser="openecho",
                raw_log=False,
                options={"rate_hz": 20},
            )
        ],
    )
    rt = Runtime(config, registry=Registry.default(load_entry_points=False))
    await rt.start()
    try:
        await wait_for(lambda: len(rt.sonar.recent()) >= 3)
        await wait_for(lambda: rt.latest.get("sonar.depth_below_transducer"))
        await wait_for(lambda: rt.nav.state.get("boat", {}).get("depth") is not None)
        line = rt.sonar.recent()[-1]
        assert line["source"] == "sonar" and line["bin_m"] > 0 and line["data"]
        assert not rt.latest.get("sonar.data")  # echo lines are not channels
    finally:
        await rt.stop()
    assert not (tmp_path / "raw" / "sonar").exists()  # raw log off


def test_sonar_websocket(tmp_path: Path) -> None:
    config = AppConfig(
        storage=StorageConfig(data_dir=tmp_path),
        sources=[
            SourceConfig(
                name="sonar", kind="sim-openecho", parser="openecho", options={"rate_hz": 20}
            )
        ],
    )
    rt = Runtime(config, registry=Registry.default(load_entry_points=False))
    with TestClient(create_app(rt)) as client:
        assert client.get("/sonar").status_code == 200
        with client.websocket_connect("/ws/sonar") as ws:
            hello = ws.receive_json()
            assert hello["type"] == "hello"
            more = ws.receive_json()
            assert more["type"] == "lines" and more["lines"][0]["source"] == "sonar"
