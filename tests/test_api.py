from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from logline.api.app import create_app
from logline.config import AppConfig
from logline.core.runtime import Runtime
from logline.plugins import Registry


@pytest.fixture
def client(sim_config: AppConfig) -> Iterator[TestClient]:
    runtime = Runtime(sim_config, registry=Registry.default(load_entry_points=False))
    with TestClient(create_app(runtime)) as c:
        yield c


def test_index_and_info(client: TestClient) -> None:
    assert "Logline" in client.get("/").text
    assert client.get("/static/plotter.js").status_code == 200
    info = client.get("/api/info").json()
    assert info["mode"] == "live" and info["user"] == "skipper"
    assert info["boat"]["id"] == "sailboat"
    assert info["boat"]["channels"]["depth"] == "nmea.depth_below_transducer"


def test_health(client: TestClient) -> None:
    health = client.get("/api/health").json()
    assert {s["name"] for s in health["sources"]} == {"nmea"}


def test_drawings_are_versioned(client: TestClient) -> None:
    area = {
        "kind": "polygon",
        "name": "Anchorage",
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[10.2, 54.5], [10.3, 54.5], [10.3, 54.6], [10.2, 54.5]]],
        },
        "style": {"preset": "anchorage"},
    }
    r = client.post("/api/features", json=area)
    assert r.status_code == 201, r.text
    f = r.json()
    assert f["revision"] == 1 and f["created_by"] == "skipper"
    r = client.put(f"/api/features/{f['id']}", json={**area, "name": "Anchorage north"})
    assert r.json()["revision"] == 2
    assert client.delete(f"/api/features/{f['id']}").status_code == 204
    assert client.get("/api/features").json() == []
    assert [x["id"] for x in client.get("/api/records/deleted").json()] == [f["id"]]
    revs = client.get(f"/api/records/{f['id']}/revisions").json()
    assert [r["revision"] for r in revs] == [1, 2, 3]
    r = client.post(f"/api/records/{f['id']}/restore", json={"revision": 1})
    assert r.status_code == 200 and r.json()["name"] == "Anchorage"
    gj = client.get("/api/features.geojson").json()
    assert gj["features"][0]["properties"]["name"] == "Anchorage"


def test_lines_tied_to_the_boat(client: TestClient) -> None:
    line = {
        "kind": "bearing",
        "geometry": {"type": "LineString", "coordinates": [[10.2, 54.5], [10.3, 54.6]]},
        "anchors": ["boat", None],
    }
    f = client.post("/api/features", json=line)
    assert f.status_code == 201, f.text
    assert f.json()["anchors"] == ["boat", None]
    for bad in (["boat"], ["boat", "rov"]):  # one per point, the boat only
        assert client.post("/api/features", json={**line, "anchors": bad}).status_code == 422


def test_save_live_track(client: TestClient) -> None:
    import time

    for _ in range(100):
        if len(client.get("/api/nav/track?minutes=5").json()["boat"]) >= 2:
            break
        time.sleep(0.05)
    r = client.post("/api/tracks/from-live", json={"minutes": 5, "name": "Today"})
    assert r.status_code == 201, r.text
    t = r.json()
    assert (
        t["name"] == "Today" and t["origin"] == "recorded" and t["count"] >= 2 and t["length_m"] > 0
    )
    assert [x["id"] for x in client.get("/api/tracks").json()] == [t["id"]]


def test_websocket_live_feed(client: TestClient) -> None:
    with client.websocket_connect("/ws/live") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello"
        assert "server_time" in hello
        topics: set[str] = set()
        for _ in range(50):
            msg = ws.receive_json()
            assert msg["type"] == "batch"
            topics |= {item["topic"] for item in msg["items"]}
            if "sample" in topics:
                break
        assert "sample" in topics
