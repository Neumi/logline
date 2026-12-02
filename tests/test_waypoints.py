"""Waypoints, routes, navigating to them and GPX export (api/waypoints.py)."""

import time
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


def wait_nav(client: TestClient, predicate, tries: int = 100) -> dict:  # type: ignore[no-untyped-def]
    for _ in range(tries):
        state = client.get("/api/nav/state").json()
        if predicate(state):
            return state
        time.sleep(0.05)
    raise AssertionError(f"navigation state not reached: {state}")


ROUTE = {
    "name": "Kiel Bay",
    "points": [
        {"lat": 54.5, "lon": 10.2},
        {"lat": 54.55, "lon": 10.25, "name": "Mark"},
        {"lat": 54.5, "lon": 10.3},
    ],
}


def test_waypoint_crud_and_go_to(client: TestClient) -> None:
    r = client.post("/api/waypoints", json={"name": "Buoy", "lat": 54.52, "lon": 10.26})
    assert r.status_code == 201, r.text
    w = r.json()
    assert w["symbol"] == "mark" and w["revision"] == 1
    assert (
        client.post("/api/waypoints", json={"name": "Bad", "lat": 95, "lon": 0}).status_code == 422
    )
    r = client.put(f"/api/waypoints/{w['id']}", json={"name": "Buoy 1", "lat": 54.52, "lon": 10.27})
    assert r.json()["name"] == "Buoy 1" and r.json()["revision"] == 2

    wait_nav(client, lambda s: s.get("boat", {}).get("lat") is not None)  # a go-to starts there
    r = client.put("/api/navigate", json={"kind": "waypoint", "id": w["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["active"]["kind"] == "waypoint"
    state = wait_nav(client, lambda s: (s.get("navigation") or {}).get("dtw") is not None)
    assert state["navigation"]["to"] == "Buoy 1" and state["navigation"]["legs"] == 1
    assert client.get("/api/navigate").json()["id"] == w["id"]
    assert client.post("/api/navigate/next").status_code == 409  # not a route

    # deleting what the boat navigates to stops the navigation
    assert client.delete(f"/api/waypoints/{w['id']}").status_code == 204
    wait_nav(client, lambda s: s.get("navigation") is None)
    assert client.get("/api/navigate").json()["kind"] is None
    assert client.put("/api/navigate", json={"kind": "waypoint", "id": "nope"}).status_code == 404
    assert client.put("/api/navigate", json={"kind": "waypoint"}).status_code == 422


def test_route_follow_skip_reverse_and_stop(client: TestClient) -> None:
    r = client.post("/api/routes", json=ROUTE)
    assert r.status_code == 201, r.text
    route = r.json()
    assert [p["name"] for p in route["points"]] == ["WP1", "Mark", "WP3"]
    assert len(route["legs"]) == 2 and route["distance"] > 6
    assert (
        client.post("/api/routes", json={**ROUTE, "points": ROUTE["points"][:1]}).status_code == 422
    )

    client.put("/api/navigate", json={"kind": "route", "id": route["id"]})
    state = wait_nav(client, lambda s: (s.get("navigation") or {}).get("to") == "Mark")
    assert state["navigation"]["legs"] == 2
    r = client.post("/api/navigate/next")
    assert r.json()["active"]["leg"] == 2 and r.json()["navigation"]["to"] == "WP3"
    assert client.post("/api/navigate/next?step=-1").json()["active"]["leg"] == 1

    r = client.put("/api/navigate", json={"kind": "route", "id": route["id"], "reverse": True})
    assert r.json()["navigation"]["to"] == "Mark" and r.json()["navigation"]["from"] == "WP3"

    # editing the active route updates the navigation
    edited = {**ROUTE, "points": [*ROUTE["points"][:2], {"lat": 54.5, "lon": 10.35, "name": "Far"}]}
    assert client.put(f"/api/routes/{route['id']}", json=edited).status_code == 200
    wait_nav(client, lambda s: (s.get("navigation") or {}).get("from") == "Far")

    rev = client.post(f"/api/routes/{route['id']}/reverse").json()
    assert [p["name"] for p in rev["points"]] == ["Far", "Mark", "WP1"]

    assert client.put("/api/navigate", json={"kind": None}).json()["active"]["kind"] is None
    wait_nav(client, lambda s: s.get("navigation") is None)


def test_gpx_export(client: TestClient) -> None:
    client.post(
        "/api/waypoints",
        json={"name": "Harbour & Co", "lat": 54.32, "lon": 10.14, "symbol": "harbour"},
    )
    client.post("/api/routes", json=ROUTE)
    r = client.get("/api/export/gpx")
    assert r.status_code == 200
    gpx = r.text
    assert gpx.startswith("<?xml") and "<gpx" in gpx
    assert '<wpt lat="54.3200000" lon="10.1400000"><name>Harbour &amp; Co</name>' in gpx
    assert gpx.count("<rtept") == 3 and "<name>Kiel Bay</name>" in gpx
