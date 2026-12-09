"""AIS (decoding, targets, CPA), Signal K, gpsd, GPX import and go-to a position."""

import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from logline.api.app import create_app
from logline.config import AppConfig
from logline.core import ais
from logline.core.model import RawMessage
from logline.core.runtime import Runtime
from logline.parsers.gpsd import GpsdParser
from logline.parsers.nmea import NmeaOptions, NmeaParser, checksum
from logline.parsers.signalk import SignalKOptions, SignalKParser
from logline.plugins import Registry
from logline.sources.simulator import BoatSimOptions, ais_sentences

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def raw(text: str | bytes, source: str = "src") -> RawMessage:
    return RawMessage(source, T0, text.encode() if isinstance(text, str) else text)


def vdm(payload: str, fill: int, seq: int = 1) -> str:
    return "\r\n".join(f"!{b}*{checksum(b)}" for b in ais.vdm_sentences(payload, fill, seq))


# --- AIS -----------------------------------------------------------------------------------


def test_decode_known_class_a_position() -> None:
    # a widely used example sentence (gpsd test data)
    f = ais.decode("15RTgt0PAso;90TKcjM8h6g208CQ", 0)
    assert f is not None
    assert f["mmsi"] == 371798000 and f["class"] == "A"
    assert f["lat"] == pytest.approx(48.38163, abs=1e-4)
    assert f["lon"] == pytest.approx(-123.39538, abs=1e-4)
    assert f["sog"] == pytest.approx(12.3) and f["cog"] == pytest.approx(224.0)
    assert f["heading"] == 215.0


def test_encode_decode_round_trip() -> None:
    f = ais.decode(*ais.encode_position(244123456, 54.51, 10.27, 6.4, 123.4, 120, class_b=True))
    assert f is not None and f["class"] == "B" and f["mmsi"] == 244123456
    assert f["lat"] == pytest.approx(54.51, abs=1e-5) and f["sog"] == pytest.approx(6.4)
    f = ais.decode(*ais.encode_static_b(244123456, "Sea Breeze"))
    assert f is not None and f["name"] == "SEA BREEZE"


def test_nmea_parser_reassembles_multi_sentence_type_5() -> None:
    payload, fill = ais.encode_static_a(211000001, "FERRY", "DABC", 60, 70, 12, "KIEL")
    text = vdm(payload, fill)
    assert text.count("!AIVDM,2,") == 2
    p = NmeaParser("nmea", NmeaOptions())
    samples = p.parse(raw(text))
    assert len(samples) == 1 and samples[0].kind == "ais"
    f = samples[0].fields
    assert f["name"] == "FERRY" and f["call_sign"] == "DABC" and f["length"] == 70.0
    assert f["destination"] == "KIEL" and f["ship_type"] == 60
    # where the antenna sits, for the hull on the chart
    assert (f["to_bow"], f["to_stern"], f["to_port"], f["to_starboard"]) == (35, 35, 6, 6)
    # the second fragment alone is dropped, not an error
    assert p.parse(raw(text.splitlines()[1])) == []


def test_cpa_tcpa() -> None:
    # head-on: 2 nm apart, closing at 10 kn → CPA 0 in 12 min
    cpa, tcpa = ais.cpa_tcpa((54.0, 10.0, 0.0, 5.0), (54.0 + 2 / 60, 10.0, 180.0, 5.0))
    assert cpa == pytest.approx(0.0, abs=1e-6) and tcpa == pytest.approx(12.0, rel=1e-3)
    # diverging: already passed
    _, tcpa = ais.cpa_tcpa((54.0, 10.0, 180.0, 5.0), (54.0 + 2 / 60, 10.0, 0.0, 5.0))
    assert tcpa is not None and tcpa < 0


def test_targets_merge_alarm_and_forget() -> None:
    t = ais.AisTargets()
    t.update({"mmsi": 1, "name": "X"}, T0, "s")
    t.update({"mmsi": 1, "lat": 54.0 + 1 / 60, "lon": 10.0, "cog": 180.0, "sog": 6.0}, T0, "s")
    own = {"lat": 54.0, "lon": 10.0, "cog": 0.0, "sog": 4.0}
    snap = t.snapshot(T0, own, cpa_limit_nm=0.5, tcpa_limit_min=20)
    assert snap[0]["name"] == "X" and snap[0]["range"] == pytest.approx(1.0, rel=1e-3)
    assert snap[0]["danger"] and snap[0]["tcpa"] == pytest.approx(6.0, rel=1e-2)
    assert ais.AisTargets.alarms(snap)[0]["id"] == "ais-1"
    later = T0 + timedelta(seconds=ais.FORGET_AFTER_S + 1)
    assert t.snapshot(later, own, 0.5, 20) == []


def test_simulator_ais_parses() -> None:
    p = NmeaParser("nmea", NmeaOptions())
    found = {}
    for s in range(40):
        text = "\r\n".join(ais_sentences(T0.timestamp() + s, BoatSimOptions()))
        if text:
            for sample in p.parse(raw(text)):
                found.setdefault(sample.fields["mmsi"], {}).update(sample.fields)
    assert len(found) == 4
    assert {f.get("name") for f in found.values()} >= {"SEA BREEZE", "NORDIC TRADER"}


# --- Signal K ------------------------------------------------------------------------------


def test_signalk_own_vessel_and_others() -> None:
    p = SignalKParser("signalk", SignalKOptions())
    hello = {
        "name": "signalk-server",
        "version": "2.8.0",
        "self": "vessels.urn:mrn:imo:mmsi:211999999",
    }
    assert p.parse(raw(json.dumps(hello))) == []
    delta = {
        "context": "vessels.urn:mrn:imo:mmsi:211999999",
        "updates": [
            {
                "timestamp": "2026-06-01T12:00:00.000Z",
                "values": [
                    {"path": "navigation.position", "value": {"latitude": 54.5, "longitude": 10.2}},
                    {"path": "navigation.speedOverGround", "value": 2.572},
                    {"path": "navigation.courseOverGroundTrue", "value": 1.5708},
                    {"path": "environment.wind.angleApparent", "value": -0.5236},
                    {"path": "environment.water.temperature", "value": 288.15},
                    {"path": "electrical.batteries.house.voltage", "value": 12.8},
                    {"path": "electrical.batteries.house.capacity.stateOfCharge", "value": 0.85},
                ],
            }
        ],
    }
    [s] = p.parse(raw(json.dumps(delta)))
    f = s.fields
    assert f["lat"] == 54.5 and f["lon"] == 10.2
    assert f["sog"] == pytest.approx(5.0, abs=0.01) and f["cog"] == pytest.approx(90.0, abs=0.01)
    assert f["wind_angle"] == pytest.approx(330.0, abs=0.01)  # 0-360 from the bow, as NMEA
    assert f["water_temp"] == pytest.approx(15.0)
    assert f["electrical.batteries.house.voltage"] == 12.8
    assert f["electrical.batteries.house.capacity.stateOfCharge"] == pytest.approx(85.0)
    assert s.units["sog"] == "kn" and s.time is not None

    other = {
        "context": "vessels.urn:mrn:imo:mmsi:244123456",
        "updates": [
            {
                "values": [
                    {"path": "", "value": {"name": "Sea Breeze"}},
                    {"path": "navigation.position", "value": {"latitude": 54.6, "longitude": 10.3}},
                    {"path": "navigation.speedOverGround", "value": 3.0},
                ]
            }
        ],
    }
    [s] = p.parse(raw(json.dumps(other)))
    assert s.kind == "ais" and s.fields["mmsi"] == 244123456 and s.fields["name"] == "Sea Breeze"
    assert s.fields["sog"] == pytest.approx(5.83, abs=0.01)


# --- gpsd ----------------------------------------------------------------------------------


def test_gpsd_reports() -> None:
    p = GpsdParser("gpsd", GpsdParser.Options())
    [s] = p.parse(
        raw(
            '{"class":"TPV","mode":3,"lat":54.5,"lon":10.2,"speed":2.572,"track":45.0,'
            '"time":"2026-06-01T12:00:00.000Z"}'
        )
    )
    assert s.fields["lat"] == 54.5 and s.fields["fix_mode"] == "3D"
    assert s.fields["sog"] == pytest.approx(5.0, abs=0.01) and s.fields["cog"] == 45.0
    [s] = p.parse(raw('{"class":"TPV","mode":1}'))
    assert "lat" not in s.fields
    [s] = p.parse(raw('{"class":"SKY","hdop":0.9,"satellites":[{"used":true},{"used":false}]}'))
    assert s.fields == {"satellites": 1, "hdop": 0.9}
    [s] = p.parse(
        raw(
            '{"class":"AIS","type":1,"mmsi":211000001,"lat":54.4,"lon":10.1,'
            '"speed":12.3,"course":224.0,"heading":215}'
        )
    )
    assert s.kind == "ais" and s.fields["class"] == "A" and s.fields["sog"] == 12.3
    assert p.parse(raw('{"class":"VERSION","release":"3.25"}')) == []


# --- API: AIS from the simulator, go to a position, GPX import ---------------------------


@pytest.fixture
def client(sim_config: AppConfig) -> Iterator[TestClient]:
    runtime = Runtime(sim_config, registry=Registry.default(load_entry_points=False))
    with TestClient(create_app(runtime)) as c:
        yield c


def wait(fn, tries: int = 100):  # type: ignore[no-untyped-def]
    for _ in range(tries):
        if v := fn():
            return v
        time.sleep(0.05)
    raise AssertionError("condition not reached")


def test_ais_targets_from_the_simulator(client: TestClient) -> None:
    targets = wait(lambda: client.get("/api/ais").json())
    assert all("mmsi" in t and "lat" in t for t in targets)
    # AIS fields never become channels of the boat
    assert not any(c["channel"].endswith(".mmsi") for c in client.get("/api/channels").json())


def test_go_to_position(client: TestClient) -> None:
    wait(lambda: client.get("/api/nav/state").json().get("boat", {}).get("lat") is not None)
    r = client.put(
        "/api/navigate", json={"kind": "position", "lat": 54.52, "lon": 10.3, "name": "Here"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["active"]["kind"] == "position"
    state = wait(lambda: (s := client.get("/api/nav/state").json()).get("navigation") and s)
    assert state["navigation"]["to"] == "Here" and state["active"]["name"] == "Here"
    assert client.put("/api/navigate", json={"kind": "position"}).status_code == 422
    client.put("/api/navigate", json={"kind": None})
    assert client.get("/api/navigate").json()["kind"] is None


GPX = b"""<?xml version="1.0"?>
<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">
  <wpt lat="54.5" lon="10.2"><name>Anchorage</name><sym>Anchor</sym></wpt>
  <rte><name>Out and back</name>
    <rtept lat="54.5" lon="10.2"><name>A</name></rtept>
    <rtept lat="54.6" lon="10.3"><name>B</name></rtept>
  </rte>
  <rte><name>Too short</name><rtept lat="54.5" lon="10.2"/></rte>
  <trk><name>Sunday</name><trkseg>
    <trkpt lat="54.5" lon="10.2"><time>2026-06-01T12:00:00Z</time></trkpt>
    <trkpt lat="54.51" lon="10.21"><time>2026-06-01T12:01:00Z</time></trkpt>
  </trkseg></trk>
</gpx>"""


def test_gpx_import(client: TestClient) -> None:
    r = client.post("/api/import/gpx", content=GPX, headers={"Content-Type": "application/gpx+xml"})
    assert r.status_code == 201, r.text
    out = r.json()
    assert (out["waypoints"], out["routes"], out["tracks"]) == (1, 1, 1)
    assert len(out["skipped"]) == 1
    [w] = client.get("/api/waypoints").json()
    assert w["name"] == "Anchorage" and w["symbol"] == "anchor"
    [route] = client.get("/api/routes").json()
    assert [p["name"] for p in route["points"]] == ["A", "B"]
    bad = client.post("/api/import/gpx", content=b"<html/>")
    assert bad.status_code == 422
