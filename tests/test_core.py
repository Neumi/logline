import json
from datetime import UTC, datetime

import pytest

from logline.core.bus import Bus
from logline.core.model import Quality, RawMessage, Sample
from logline.core.quality import apply_limits
from logline.parsers.base import ParseError
from logline.parsers.jsonlines import JsonLinesOptions, JsonLinesParser

T = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)


async def test_bus_topics_and_drop_oldest() -> None:
    bus = Bus()
    with bus.subscribe("a", maxsize=2) as sub_a, bus.subscribe() as sub_all:
        for i in range(3):
            bus.publish("a", i)
        bus.publish("b", "x")
        assert sub_a.dropped == 1
        assert [await sub_a.get(), await sub_a.get()] == [("a", 1), ("a", 2)]
        assert len(sub_all.get_nowait_many(10)) == 4
    assert bus.subscriber_count == 0


def test_limits_flag_but_keep_values() -> None:
    s = Sample("rov", "t", T, {"depth": -5.0, "heading": 10.0, "x": float("nan")})
    checked = apply_limits(s, {"depth": (0, 6500), "heading": (0, 360)})
    assert checked.quality is Quality.SUSPECT
    assert set(checked.flags) == {"depth", "x"}
    assert checked.fields["depth"] == -5.0
    assert checked.fields["x"] is None
    json.dumps(checked.to_dict(), allow_nan=False)


def test_limits_noop_returns_same_object() -> None:
    s = Sample("rov", "t", T, {"depth": 5.0})
    assert apply_limits(s, {"depth": (0, 10)}) is s


def test_json_parser_flattens_and_extracts_time() -> None:
    parser = JsonLinesParser("rov", JsonLinesOptions(time_field="time", units={"depth": "m"}))
    data = b'{"time": "2026-10-30T11:59:59Z", "depth": 12.5, "power": {"voltage": 3000}}'
    [s] = parser.parse(RawMessage("rov", T, data))
    assert s.fields == {"depth": 12.5, "power.voltage": 3000}
    assert s.time == datetime(2026, 10, 30, 11, 59, 59, tzinfo=UTC)
    assert s.units == {"depth": "m"}


@pytest.mark.parametrize("data", [b"{not json", b"[1, 2]", b'{"a": [1, 2]}'])
def test_json_parser_rejects(data: bytes) -> None:
    with pytest.raises(ParseError):
        JsonLinesParser("rov", JsonLinesOptions()).parse(RawMessage("rov", T, data))
