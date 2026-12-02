"""Value checks (core/quality.py): a depth that must agree with a reference value,
rate limits and what happens to a rejected value."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from logline.config import AppConfig, SourceConfig, StorageConfig
from logline.core.model import Quality, RawMessage, Sample
from logline.core.quality import ValueCheck, ValueChecker
from logline.core.runtime import Runtime
from logline.plugins import Registry

T0 = datetime(2026, 11, 5, 18, 3, 28, tzinfo=UTC)
# the depth must agree with a second reading (times 0.99, within 10 m + 2 %)
DEPTH_CHECK = ValueCheck(
    field="ctd.depth", min=-20, max=7000, max_rate=5, ref_field="ctd.pressure", ref_factor=0.99
)


def ctd(t: datetime, pressure: float | str, depth: float | str) -> Sample:
    return Sample(
        "uhd", "ctd", t, {"ctd.pressure": pressure, "ctd.depth": depth}, units={"ctd.depth": "m"}
    )


def test_depth_must_match_pressure() -> None:
    c = ValueChecker([DEPTH_CHECK])
    assert c.apply(ctd(T0, 3155.6, 3115.79)) is not None
    # shifted sentence: the sound velocity read as depth
    assert c.apply(ctd(T0 + timedelta(seconds=1), 3116.4, 1508.3)) is None
    assert c.rejected == 1 and "does not match ctd.pressure" in (c.last_reason or "")
    assert c.apply(ctd(T0 + timedelta(seconds=2), 3157.89, 3117.08)) is not None
    # cut off ("…,4615.93,4"), header line, near the surface on deck
    assert c.apply(ctd(T0 + timedelta(seconds=3), 4615.93, 4.0)) is None
    assert c.apply(ctd(T0 + timedelta(seconds=4), "pr", "depS")) is None
    assert ValueChecker([DEPTH_CHECK]).apply(ctd(T0, -5.55, -5.52)) is not None


def test_rate_check_allows_bursts_gaps_and_real_jumps() -> None:
    check = ValueCheck(field="ctd.depth", max_rate=5)
    c = ValueChecker([check])
    t = T0
    assert c.apply(ctd(t, 0, 2249.71))
    # samples lost, the rest arrive in a burst 0.1 s later: 7 m is fine
    assert c.apply(ctd(t + timedelta(seconds=0.1), 0, 2256.76))
    # a lone spike is not
    assert c.apply(ctd(t + timedelta(seconds=1), 0, 1500.0)) is None
    assert c.apply(ctd(t + timedelta(seconds=2), 0, 2257.6))
    # after a gap anything goes
    assert c.apply(ctd(t + timedelta(minutes=5), 0, 2600.0))
    # a real jump repeats: accepted from the third agreeing value on
    t = t + timedelta(minutes=6)
    assert c.apply(ctd(t, 0, 2600.0))
    results = [c.apply(ctd(t + timedelta(seconds=i), 0, 100.0 + i)) for i in range(1, 5)]
    assert [r is not None for r in results] == [False, False, True, True]


def test_actions() -> None:
    s = ctd(T0, 100.0, 9999.0)
    drop_value = ValueChecker([ValueCheck(field="ctd.depth", max=7000, action="drop_value")])
    out = drop_value.apply(s)
    assert out is not None and "ctd.depth" not in out.fields and out.fields["ctd.pressure"] == 100
    flag = ValueChecker([ValueCheck(field="ctd.depth", max=7000, action="flag")]).apply(s)
    assert flag is not None and flag.flags == ("ctd.depth",) and flag.quality is Quality.SUSPECT
    off = ValueChecker([ValueCheck(field="ctd.depth", max=7000, enabled=False)])
    assert off.apply(s) is s


def test_runtime_drops_bad_depth_values(tmp_path: Path) -> None:
    from logline.parsers.nmea import build_sentence

    config = AppConfig(
        storage=StorageConfig(data_dir=tmp_path),
        sources=[
            SourceConfig(
                name="nmea",
                kind="udp",
                parser="nmea",
                options={"port": 17999},
                checks=[ValueCheck(field="depth_below_transducer", min=0.3, action="drop_value")],
            )
        ],
    )
    rt = Runtime(config, registry=Registry.default(load_entry_points=False))
    rt.build()
    for depth in ("7.5", "0.0"):  # a sounder that now and then sends 0.0
        line = build_sentence(f"SDDPT,{depth},0.5") + "\r\n"
        rt._handle_raw(RawMessage("nmea", T0, line.encode()))
    depth = rt.latest.get("nmea.depth_below_transducer")
    assert depth is not None and depth.value == 7.5
    assert rt.health["nmea"].rejected == 1
    assert rt.health["nmea"].to_dict()["last_rejected"].startswith("depth_below_transducer 0")
