"""Seamarks for offline use: the Overpass answer, the store, and the download API."""

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from logline.api import seamarks as api_seamarks
from logline.api.app import create_app
from logline.config import AppConfig
from logline.core.boats import WORLD_MAP, NavSettings
from logline.core.runtime import Runtime
from logline.core.seamarks import SeamarkArea, SeamarkStore, check_area, light_text, parse_overpass
from logline.plugins import Registry

ANSWER = {
    "version": 0.6,
    "elements": [
        {
            "type": "node",
            "id": 1,
            "lat": 54.40,
            "lon": 10.20,
            "tags": {
                "seamark:type": "buoy_lateral",
                "seamark:name": "Kiel 3",
                "seamark:buoy_lateral:category": "starboard",
                "seamark:buoy_lateral:colour": "green",
                "seamark:buoy_lateral:shape": "conical",
                "seamark:light:character": "Fl",
                "seamark:light:colour": "green",
                "seamark:light:period": "4",
            },
        },
        {
            "type": "node",
            "id": 2,
            "lat": 54.45,
            "lon": 10.25,
            "tags": {
                "seamark:type": "light_major",
                "seamark:name": "Friedrichsort",
                "seamark:light:1:colour": "white",
                "seamark:light:1:sector_start": "180",
                "seamark:light:1:sector_end": "200",
                "seamark:light:1:range": "15",
                "seamark:light:1:character": "Oc",
                "seamark:light:1:period": "6",
                "seamark:light:2:colour": "red",
                "seamark:light:2:sector_start": "200",
                "seamark:light:2:sector_end": "220",
                "seamark:light:2:range": "12",
            },
        },
        {
            "type": "way",
            "id": 3,
            "center": {"lat": 54.32, "lon": 10.15},
            "tags": {"seamark:type": "harbour", "name": "Kiel-Holtenau"},
        },
        {"type": "node", "id": 4, "lat": 54.5, "lon": 10.3, "tags": {"amenity": "bench"}},
    ],
}
DATA = json.dumps(ANSWER).encode()


def test_parse_overpass() -> None:
    marks = {m["id"]: m for m in parse_overpass(DATA)}
    assert set(marks) == {"n1", "n2", "w3"}  # the bench is no seamark
    buoy = marks["n1"]
    assert buoy["name"] == "Kiel 3" and buoy["category"] == "starboard"
    assert buoy["colours"] == ["green"] and buoy["shape"] == "conical"
    assert buoy["light"]["text"] == "Fl G 4s"
    light = marks["n2"]["light"]
    assert [s["colour"] for s in light["sectors"]] == ["white", "red"]
    assert light["sectors"][0]["text"] == "Oc W 6s" and light["range"] == 15
    assert light["colours"] == ["white", "red"]
    assert marks["w3"]["lat"] == 54.32 and marks["w3"]["area"]
    with pytest.raises(ValueError, match="Overpass"):
        parse_overpass(b'{"remark": "runtime error: timeout"}')


def test_light_text() -> None:
    assert light_text("Fl", "2", ["red"], 5, 12, 6) == "Fl(2) R 5s 12m 6M"
    assert light_text("Iso", None, ["white", "red", "green"], 4) == "Iso WRG 4s"
    assert light_text(None, None, [], None) == ""


def test_area_limits() -> None:
    check_area(54, 10, 55, 11)
    with pytest.raises(ValueError, match="too large"):
        check_area(50, 0, 60, 10)
    with pytest.raises(ValueError):
        check_area(55, 10, 54, 11)


def test_store_overlap_query_search(tmp_path: Path) -> None:
    store = SeamarkStore(tmp_path / "seamarks")
    marks = parse_overpass(DATA)
    store.save_area(SeamarkArea(id="kiel", name="Kiel", bounds=[[54, 10], [55, 11]]), marks)
    store.save_area(SeamarkArea(id="kiel-2", name="Kiel 2", bounds=[[54, 10], [55, 11]]), marks[:1])
    assert len(store.marks) == 3  # overlapping areas: once per mark
    found, more = store.query(54.38, 10.1, 54.46, 10.3)
    assert {m["id"] for m in found} == {"n1", "n2"} and not more
    found, more = store.query(54, 10, 55, 11, limit=1)
    assert len(found) == 1 and more
    major, _ = store.query(54, 10, 55, 11, major_only=True)
    assert {m["id"] for m in major} == {"n2", "w3"}
    assert [m["name"] for m in store.search("kiel", near=(54.4, 10.2))] == [
        "Kiel 3",
        "Kiel-Holtenau",
    ]
    # read back from disk
    again = SeamarkStore(tmp_path / "seamarks")
    again.load()
    assert len(again.marks) == 3 and {a.id for a in again.areas} == {"kiel", "kiel-2"}
    again.delete_area("kiel")
    assert set(again.marks) == {"n1"}
    assert store.new_id("Kiel") == "kiel-3"


def test_defaults_are_offline() -> None:
    assert NavSettings().tile_url == WORLD_MAP


def test_no_map_tiles_from_the_internet() -> None:
    """Old settings: the OpenSeaMap switch is dropped, an online background becomes the
    world map; a tile set on this computer stays."""
    old = NavSettings.model_validate({"tile_url": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                                      "seamarks": True})  # fmt: skip
    assert old.tile_url == WORLD_MAP and "seamarks" not in old.model_dump()
    local = NavSettings.model_validate({"tile_url": "/tiles/kiel/{z}/{x}/{y}.png"})
    assert local.tile_url == "/tiles/kiel/{z}/{x}/{y}.png"


@pytest.fixture
def client(sim_config: AppConfig, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    calls: list[str] = []

    async def fake_fetch(query: str, job: dict[str, Any]) -> bytes:
        calls.append(query)
        return DATA

    monkeypatch.setattr(api_seamarks, "fetch_overpass", fake_fetch)
    runtime = Runtime(sim_config, registry=Registry.default(load_entry_points=False))
    with TestClient(create_app(runtime)) as c:
        c.calls = calls  # type: ignore[attr-defined]
        yield c


def wait_job(client: TestClient, job_id: str) -> dict[str, Any]:
    for _ in range(100):
        job = next(j for j in client.get("/api/seamarks/downloads").json() if j["id"] == job_id)
        if job["state"] not in ("downloading", "importing"):
            return job
        time.sleep(0.05)
    raise AssertionError("download did not finish")


def test_download_query_refresh_delete(client: TestClient) -> None:
    assert client.get("/api/seamarks/areas").json() == []
    big = {"south": 50, "west": 0, "north": 60, "east": 10}
    assert client.post("/api/seamarks/downloads", json=big).status_code == 422
    r = client.post(
        "/api/seamarks/downloads",
        json={"south": 54, "west": 10, "north": 55, "east": 11, "name": "Kiel Bay"},
    )
    assert r.status_code == 202, r.text
    job = wait_job(client, r.json()["id"])
    assert job["state"] == "done" and job["count"] == 3, job
    assert "[bbox:54,10,55,11]" in client.calls[0].replace(".0", "")  # type: ignore[attr-defined]
    [area] = client.get("/api/seamarks/areas").json()
    assert area["name"] == "Kiel Bay" and area["count"] == 3

    view = client.get(
        "/api/seamarks", params={"south": 54.3, "west": 10, "north": 54.5, "east": 10.4}
    ).json()
    assert len(view["marks"]) == 3 and view["areas"] == 1
    assert client.get("/api/seamarks/search", params={"q": "friedrich"}).json()[0]["id"] == "n2"

    r = client.post("/api/seamarks/downloads", json={**big, "area_id": area["id"]})  # refresh
    assert wait_job(client, r.json()["id"])["state"] == "done"
    assert len(client.get("/api/seamarks/areas").json()) == 1

    assert client.delete(f"/api/seamarks/areas/{area['id']}").status_code == 204
    assert client.get("/api/seamarks/areas").json() == []
    assert client.delete("/api/seamarks/areas/nope").status_code == 404


# --- shoreline (core/shore.py) ------------------------------------------------------------


def _way(i: int, pts: list[tuple[float, float]], **tags: str) -> dict[str, Any]:
    return {
        "type": "way",
        "id": i,
        "tags": tags,
        "geometry": [{"lon": x, "lat": y} for x, y in pts],
    }


def _land_area(shore: dict[str, Any]) -> float:
    from logline.core.shore import signed_area

    return sum(signed_area([tuple(p) for p in poly[0]]) for poly in shore["land"]["coordinates"])


def test_shore_coast_split_in_two_ways_land_on_the_left() -> None:
    from logline.core.shore import parse_shore

    # west → east along lat 0.5 (land north of it), in two ways that meet outside the box
    els = [
        _way(1, [(-0.5, 0.5), (0.5, 0.5)], natural="coastline"),
        _way(2, [(0.5, 0.5), (1.5, 0.5)], natural="coastline"),
        # an island in the south (sea) half, counter-clockwise
        _way(3, [(0.2, 0.1), (0.3, 0.1), (0.3, 0.2), (0.2, 0.2), (0.2, 0.1)], natural="coastline"),
        # a lake on land, and a harbour basin at sea (not painted: it would hide the depths)
        _way(4, [(0.6, 0.7), (0.7, 0.7), (0.7, 0.8), (0.6, 0.8), (0.6, 0.7)], natural="water"),
        _way(5, [(0.6, 0.2), (0.7, 0.2), (0.7, 0.3), (0.6, 0.3), (0.6, 0.2)], natural="water"),
        _way(6, [(0.4, 0.5), (0.4, 0.4)], man_made="pier"),
        _way(7, [(-1, 0.3), (2, 0.3)], **{"seamark:type": "fairway"}),
    ]
    shore = parse_shore(json.dumps({"elements": els}).encode(), 0, 0, 1, 1)
    assert _land_area(shore) == pytest.approx(0.5 + 0.01)
    assert len(shore["water"]["coordinates"]) == 1
    assert shore["structures"]["coordinates"] == [[[0.4, 0.5], [0.4, 0.4]]]
    assert shore["fairways"]["coordinates"] == [[[0.0, 0.3], [1.0, 0.3]]]  # cut to the box
    # the other way round: the land in the south
    rev = [_way(1, [(1.5, 0.5), (-0.5, 0.5)], natural="coastline")]
    shore = parse_shore(json.dumps({"elements": rev}).encode(), 0, 0, 1, 1)
    assert _land_area(shore) == pytest.approx(0.5)


def test_shore_bay_and_headland() -> None:
    from logline.core.shore import parse_shore

    # a coast entering from the west, leaving through the north: the land is the
    # north-west corner (the triangle left of the line)
    els = [_way(1, [(-0.1, 0.4), (0.3, 0.4), (0.3, 1.2)], natural="coastline")]
    shore = parse_shore(json.dumps({"elements": els}).encode(), 0, 0, 1, 1)
    assert _land_area(shore) == pytest.approx(0.3 * 0.6)
    # two separate pieces (two headlands from the south edge)
    els = [
        _way(1, [(0.1, -0.1), (0.1, 0.3), (0.2, 0.3), (0.2, -0.1)], natural="coastline"),
        _way(2, [(0.6, -0.1), (0.6, 0.5), (0.8, 0.5), (0.8, -0.1)], natural="coastline"),
    ]
    shore = parse_shore(json.dumps({"elements": els}).encode(), 0, 0, 1, 1)
    # ways go up and come back down: land on the left = outside the headlands → the box minus them
    assert _land_area(shore) == pytest.approx(1 - 0.1 * 0.3 - 0.2 * 0.5)


def test_shore_no_coast_in_box_uses_the_world_map() -> None:
    from logline.core.shore import parse_shore

    empty = json.dumps({"elements": []}).encode()
    assert parse_shore(empty, 0, -30, 1, -29)["land"]["coordinates"] == []  # Atlantic
    assert _land_area(parse_shore(empty, 50, 10, 51, 11)) == pytest.approx(1)  # Germany


def test_shore_charted_depth_areas(tmp_path: Path) -> None:
    from logline.core.shore import DepthAreas, charted_depth, parse_shore

    sq = lambda x, y, d: [(x, y), (x + d, y), (x + d, y + d), (x, y + d), (x, y)]  # noqa: E731
    geom = lambda pts: [{"lon": x, "lat": y} for x, y in pts]  # noqa: E731
    sm, dredged = "seamark:type", "seamark:dredged_area:minimum_depth"
    basin = {sm: "lock_basin", "depth": "5", "type": "multipolygon"}
    els = [
        _way(1, [(-0.5, 0.5), (1.5, 0.5)], natural="coastline"),  # land north of lat 0.5
        # a harbour basin at sea, 7.5 m; a dredged channel through it, 9 m; a fairway, 12 m
        _way(2, sq(0.1, 0.1, 0.3), **{sm: "harbour_basin", "depth": "7,5 m", "name": "Hörn"}),
        _way(3, sq(0.2, 0.2, 0.05), **{sm: "dredged_area", dredged: "9"}),
        _way(4, sq(0.5, 0.0, 0.4), **{sm: "fairway", "seamark:fairway:minimum_depth": "12"}),
        # a lake's depth is its deepest point: not used; nor a nonsense value
        _way(5, sq(0.6, 0.6, 0.1), natural="water", depth="40"),
        _way(6, sq(0.7, 0.1, 0.1), **{sm: "dredged_area", "depth": "deep"}),
        # a multipolygon basin (relation) with a hole, 5 m
        {"type": "relation", "id": 7, "tags": basin, "members": [
            {"type": "way", "role": "outer", "geometry": geom(sq(0.0, 0.42, 0.06))},
            {"type": "way", "role": "inner", "geometry": geom(sq(0.02, 0.44, 0.02))}]},
    ]  # fmt: skip
    shore = parse_shore(json.dumps({"elements": els}).encode(), 0, 0, 1, 1)
    feats = shore["depth_areas"]["features"]
    assert [f["properties"]["depth"] for f in feats] == [12, 9, 7.5, 5]  # deepest first
    assert feats[2]["properties"]["name"] == "harbour basin Hörn"
    assert shore["water"]["coordinates"] == [[[list(p) for p in sq(0.6, 0.6, 0.1)]]]  # lake
    assert charted_depth({"natural": "water", "depth": "4"}) is None
    assert charted_depth({"waterway": "dock", "depth": "6.2m"}) == 6.2

    (tmp_path / "a.shore.json").write_text(json.dumps(shore))
    areas = DepthAreas(tmp_path)
    assert len(areas) == 4
    assert areas.at(0.15, 0.15) == (7.5, "harbour basin Hörn")
    assert areas.at(0.22, 0.22) == (7.5, "harbour basin Hörn")  # the least depth wins
    assert areas.at(0.2, 0.7) == (12, "fairway")
    assert areas.at(0.45, 0.01) == (5, "lock basin")
    assert areas.at(0.45, 0.03) is None  # in the hole
    assert areas.at(0.8, 0.8) is None


def test_shore_seamark_lines_and_area_outlines() -> None:
    from logline.core.shore import parse_shore

    geom = lambda pts: [{"lon": x, "lat": y} for x, y in pts]  # noqa: E731
    sq = [(0.1, 0.1), (0.3, 0.1), (0.3, 0.3), (0.1, 0.3), (0.1, 0.1)]
    sm = "seamark:type"
    els = [
        _way(1, [(-0.5, 0.5), (1.5, 0.5)], natural="coastline"),
        # a restricted area as a multipolygon: an outline, never inland water
        {"type": "relation", "id": 2, "members": [
            {"type": "way", "role": "outer", "geometry": geom(sq)}],
         "tags": {sm: "restricted_area", "type": "multipolygon", "name": "Sperrgebiet"}},
        _way(3, [(-1, 0.05), (2, 0.05)], **{sm: "cable_submarine"}),  # cut to the box
        _way(4, [(0.5, 0.2), (0.7, 0.2)], **{sm: "calling-in_point",
                                             "seamark:calling-in_point:channel": "12"}),
        _way(5, [(0.1, 0.4), (0.2, 0.4)], **{sm: "fairway"}),
    ]  # fmt: skip
    shore = parse_shore(json.dumps({"elements": els}).encode(), 0, 0, 1, 1)
    feats = {f["properties"]["type"]: f for f in shore["seamark_lines"]["features"]}
    assert set(feats) == {"restricted_area", "cable_submarine", "calling-in_point", "fairway"}
    assert feats["restricted_area"]["properties"]["name"] == "Sperrgebiet"
    assert feats["restricted_area"]["geometry"]["coordinates"] == [[list(p) for p in sq]]
    assert feats["cable_submarine"]["geometry"]["coordinates"] == [[[0.0, 0.05], [1.0, 0.05]]]
    assert feats["calling-in_point"]["properties"]["channel"] == "12"
    assert shore["water"]["coordinates"] == []  # the restricted area is no lake
    assert shore["fairways"]["coordinates"] == [[[0.1, 0.4], [0.2, 0.4]]]  # as before


def test_lane_arrows_clearances_and_seabed() -> None:
    from logline.core.seamarks import parse_overpass
    from logline.core.shore import parse_shore

    sm, clear = "seamark:type", "seamark:cable_overhead:vertical_clearance_safe"
    els = [
        _way(1, [(-0.5, 0.9), (1.5, 0.9)], natural="coastline"),
        # a lane as a line, eastwards, ~33 km: arrows every 2 km pointing east (90°)
        _way(2, [(0.1, 0.2), (0.4, 0.2)], **{sm: "separation_lane"}),
        # a lane as an area with an orientation: one arrow at its centre
        _way(3, [(0.5, 0.5), (0.7, 0.5), (0.7, 0.6), (0.5, 0.6), (0.5, 0.5)],
             **{sm: "separation_lane", "seamark:separation_lane:orientation": "225"}),
        _way(4, [(0.1, 0.7), (0.3, 0.7)], **{sm: "cable_overhead", clear: "32"}),
    ]  # fmt: skip
    shore = parse_shore(json.dumps({"elements": els}).encode(), 0, 0, 1, 1)
    f = {x["properties"]["id"]: x["properties"] for x in shore["seamark_lines"]["features"]}
    line_arrows = f["w2"]["arrows"]
    assert 14 <= len(line_arrows) <= 18
    assert all(a[2] == pytest.approx(90, abs=0.5) for a in line_arrows)
    assert all(0.1 < a[0] < 0.4 and a[1] == pytest.approx(0.2) for a in line_arrows)
    assert f["w3"]["arrows"] == [[0.6, 0.55, 225.0]]
    assert f["w4"]["clearance"] == 32 and "arrows" not in f["w4"]

    # seabed areas are kept now (their centre: the letters on the chart)
    seabed = {"type": "way", "id": 9, "center": {"lat": 54.5, "lon": 10.2},
              "tags": {sm: "seabed_area", "seamark:seabed_area:surface": "sand;mud"}}  # fmt: skip
    marks = parse_overpass(json.dumps({"elements": [seabed]}).encode())
    assert [m["type"] for m in marks] == ["seabed_area"]
    assert marks[0]["tags"]["seamark:seabed_area:surface"] == "sand;mud"


def test_overpass_error_pages_sent_with_200_are_not_data() -> None:
    from logline.api.seamarks import overpass_error

    page = (
        b'<?xml version="1.0"?><html><body><p>OSM3S Response</p>'
        b"<p><strong>Error</strong>: runtime error: open64: 2 No such file</p></body></html>"
    )
    assert "runtime error: open64" in (overpass_error(page) or "")
    assert overpass_error(b"") is not None
    timed_out = b'{"version":0.6,"elements":[],"remark":"runtime error: Query timed out"}'
    assert "timed out" in (overpass_error(timed_out) or "")
    assert overpass_error(b'{"version":0.6,"elements":[]}') is None
