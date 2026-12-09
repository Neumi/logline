"""AIS from the internet (aisstream.io's protocol, Open Waters by default): the parser,
the box around the boat, and the source against a local stand-in for the server."""

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from logline.core.model import RawMessage
from logline.parsers.aisstream import AisStreamParser
from logline.parsers.base import ParserOptions
from logline.sources.aisstream import AisStreamOptions, AisStreamSource, box, distance_nm

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def parse(doc: dict[str, Any]) -> dict[str, Any] | None:
    p = AisStreamParser("ais-internet", ParserOptions())
    out = p.parse(RawMessage("ais-internet", T0, json.dumps(doc).encode()))
    assert len(out) <= 1
    return dict(out[0].fields) if out else None


def msg(kind: str, body: dict[str, Any], **meta: Any) -> dict[str, Any]:
    return {
        "MessageType": kind,
        "MetaData": {"MMSI": body.get("UserID"), **meta},
        "Message": {kind: body},
    }


def test_position_reports() -> None:
    f = parse(
        msg(
            "PositionReport",
            {
                "UserID": 211234560,
                "Latitude": 54.41,
                "Longitude": 10.19,
                "Sog": 12.3,
                "Cog": 45.6,
                "TrueHeading": 47,
                "NavigationalStatus": 0,
            },
            ShipName="KIELER FOERDE@@@@ ",
        )
    )
    assert f == {
        "mmsi": 211234560,
        "class": "A",
        "lat": 54.41,
        "lon": 10.19,
        "sog": 12.3,
        "cog": 45.6,
        "heading": 47.0,
        "nav_status": "under way using engine",
        "name": "KIELER FOERDE",
    }
    # "not available" values are left out
    f = parse(
        msg(
            "StandardClassBPositionReport",
            {
                "UserID": 244000001,
                "Latitude": 91,
                "Longitude": 181,
                "Sog": 102.3,
                "Cog": 360,
                "TrueHeading": 511,
            },
        )
    )
    assert f == {"mmsi": 244000001, "class": "B"}


def test_static_data() -> None:
    f = parse(
        msg(
            "ShipStaticData",
            {
                "UserID": 211234560,
                "Name": "STENA GERMANICA",
                "CallSign": "SFAX",
                "Type": 69,
                "Dimension": {"A": 150, "B": 90, "C": 15, "D": 15},
                "Destination": "GOTHENBURG",
                "MaximumStaticDraught": 6.3,
            },
        )
    )
    assert f is not None
    assert (f["name"], f["call_sign"], f["ship_type"], f["length"], f["beam"]) == (
        "STENA GERMANICA",
        "SFAX",
        69,
        240.0,
        30.0,
    )
    assert (f["to_bow"], f["to_stern"], f["to_port"], f["to_starboard"]) == (150, 90, 15, 15)
    assert f["destination"] == "GOTHENBURG" and f["draught"] == 6.3
    f = parse(
        msg(
            "StaticDataReport",
            {
                "UserID": 244000001,
                "ReportA": {"Valid": True, "Name": "SEA BREEZE"},
                "ReportB": {
                    "Valid": True,
                    "ShipType": 36,
                    "CallSign": "PB1234",
                    "Dimension": {"A": 8, "B": 4, "C": 2, "D": 2},
                },
            },
        )
    )
    assert f is not None and (f["name"], f["ship_type"], f["length"]) == ("SEA BREEZE", 36, 12.0)
    f = parse(
        msg(
            "AidsToNavigationReport",
            {"UserID": 992111111, "Name": "KIEL LT", "Latitude": 54.5, "Longitude": 10.27},
        )
    )
    assert f is not None and f["class"] == "AtoN" and f["lat"] == 54.5
    assert parse(msg("UnknownMessage", {"UserID": 1})) is None


def test_box_and_distance() -> None:
    (s, w), (n, e) = box(54.4, 10.2, 30)
    assert n - s == pytest.approx(1.0)
    assert distance_nm((54.4, w), (54.4, e)) == pytest.approx(60, rel=0.01)  # 30 nm each way


def test_source_subscribes_around_the_boat_and_follows_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from websockets.asyncio.server import serve

    import logline.sources.aisstream as mod

    monkeypatch.setattr(mod, "CHECK_EVERY_S", 0.05)
    subscriptions: list[dict[str, Any]] = []

    async def handler(ws: Any) -> None:
        subscriptions.append(json.loads(await ws.recv()))
        await ws.send(
            json.dumps(
                msg("PositionReport", {"UserID": 211234560, "Latitude": 54.4, "Longitude": 10.2})
            )
        )
        await ws.wait_closed()

    async def main() -> list[RawMessage]:
        got: list[RawMessage] = []
        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            src = AisStreamSource(
                "ais-internet",
                AisStreamOptions(api_key="k", radius_nm=20, url=f"ws://127.0.0.1:{port}"),
                got.append,
            )
            where = [(54.4, 10.2)]
            src.boat_position = lambda: where[0]
            task = asyncio.create_task(src.run())
            while not got:
                await asyncio.sleep(0.01)
            assert src.status()["state"] == "connected"
            where[0] = (54.6, 10.2)  # 12 nm north: more than a quarter of the radius
            while len(subscriptions) < 2:
                await asyncio.sleep(0.01)
            task.cancel()
        return got

    got = asyncio.run(main())
    assert json.loads(got[0].data)["MessageType"] == "PositionReport"
    first, second = subscriptions[0], subscriptions[1]
    assert first["APIKey"] == "k" and "PositionReport" in first["FilterMessageTypes"]
    assert first["BoundingBoxes"][0][0][0] == pytest.approx(54.4 - 20 / 60)
    assert second["BoundingBoxes"][0][0][0] == pytest.approx(54.6 - 20 / 60)


def test_source_errors() -> None:
    from websockets.asyncio.server import serve

    async def refuse(ws: Any) -> None:
        await ws.recv()
        await ws.send('{"error": "Api Key Is Not Valid"}')

    async def main() -> None:
        with pytest.raises(ValueError, match="no token"):
            await AisStreamSource("a", AisStreamOptions(), lambda m: None).run()
        async with serve(refuse, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            src = AisStreamSource(
                "a",
                AisStreamOptions(api_key="bad", lat=54, lon=10, url=f"ws://127.0.0.1:{port}"),
                lambda m: None,
            )
            with pytest.raises(ConnectionError, match="Api Key Is Not Valid"):
                await src.run()

    asyncio.run(main())


def test_own_boat_is_not_a_target(sim_config: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from logline.core.runtime import Runtime
    from logline.plugins import Registry

    rt = Runtime(sim_config, registry=Registry.default(load_entry_points=False))
    monkeypatch.setattr(
        Runtime, "active_boat", property(lambda self: SimpleNamespace(mmsi="211999999"))
    )
    assert rt._own_mmsi(211999999) and not rt._own_mmsi(211999998)
    monkeypatch.setattr(Runtime, "active_boat", property(lambda self: SimpleNamespace(mmsi="")))
    assert not rt._own_mmsi(211999999)


def test_the_shut_down_aisstream_address_moves_to_open_waters() -> None:
    from logline.sources.aisstream import OLD_URL, URL

    def url_of(url: str) -> str:
        src = AisStreamSource.__new__(AisStreamSource)
        src.options = AisStreamOptions(api_key="k", url=url)
        return src._url()

    assert URL.startswith("wss://ais.openwaters.io/")
    assert url_of(OLD_URL) == URL and url_of(OLD_URL + "/") == URL
    assert url_of("ws://127.0.0.1:9999") == "ws://127.0.0.1:9999"


def test_long_open_waters_tokens_fit() -> None:
    token = "ak1." + "x" * 320 + "." + "y" * 86  # as long as a personal Open Waters token
    assert AisStreamOptions(api_key=token).api_key == token


def test_pasted_tokens_lose_spaces_line_breaks_and_quotes() -> None:
    assert AisStreamOptions(api_key=' "ak1.abc de\nf.gh" ').api_key == "ak1.abcdef.gh"
