import socket
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from logline.api.app import create_app
from logline.config import AppConfig, SourceConfig, StorageConfig
from logline.core.runtime import Runtime
from logline.parsers.nmea import build_sentence
from logline.plugins import Registry


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        storage=StorageConfig(data_dir=tmp_path / "data"),
        sources=[SourceConfig(name="sim", kind="sim-boat", parser="nmea", options={"rate_hz": 20})],
    )


@pytest.fixture
def client(config: AppConfig) -> Iterator[TestClient]:
    runtime = Runtime(config, registry=Registry.default(load_entry_points=False))
    with TestClient(create_app(runtime)) as c:
        yield c


def wait(client: TestClient, path: str, predicate, tries: int = 100):  # type: ignore[no-untyped-def]
    import time

    for _ in range(tries):
        data = client.get(path).json()
        if predicate(data):
            return data
        time.sleep(0.05)
    raise AssertionError(f"condition not met for {path}: {data}")


def test_pages_served(client: TestClient) -> None:
    for page in ("/", "/instruments", "/routes", "/data", "/settings/sources", "/settings/boat"):
        r = client.get(page)
        assert r.status_code == 200, page
        assert "<script" in r.text
    for asset in ("common.js", "plotter.js", "routes.js", "boats.js", "vendor/leaflet/leaflet.js"):
        assert client.get(f"/static/{asset}").status_code == 200, asset


def test_plugins_describe_options(client: TestClient) -> None:
    p = client.get("/api/plugins").json()
    udp = p["sources"]["udp"]
    assert "port" in udp["schema"]["properties"]
    assert "port" in udp["schema"]["required"]
    assert "UDP" in udp["doc"]
    assert "nmea" in p["parsers"]


def test_settings_seeded_from_config(client: TestClient, config: AppConfig) -> None:
    settings = config.storage.data_dir / "settings"
    assert (settings / "sources.json").exists()
    assert (settings / "nav.json").exists()
    library = config.storage.data_dir / "library"
    assert (library / "boats" / "sailboat.toml").exists()
    assert (library / "boats" / "motorboat.toml").exists()


def test_add_udp_source_receive_debug_update_delete(client: TestClient, config: AppConfig) -> None:
    port = free_udp_port()
    body = {
        "name": "gps",
        "kind": "udp",
        "parser": "nmea",
        "options": {"host": "127.0.0.1", "port": port},
    }
    assert client.post("/api/sources", json=body).status_code == 201
    assert client.post("/api/sources", json=body).status_code == 422  # duplicate

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tx:
        good = build_sentence("HEHDT,42.0,T").encode()
        for _ in range(3):
            tx.sendto(good, ("127.0.0.1", port))
            tx.sendto(b"$GARBAGE*00", ("127.0.0.1", port))
        detail = wait(client, "/api/sources/gps", lambda d: d["status"]["messages"] >= 6)

    assert detail["status"]["transport"]["listening"] == f"127.0.0.1:{port}"
    assert detail["status"]["transport"]["last_sender"].startswith("127.0.0.1:")
    assert detail["status"]["parse_errors"] >= 3
    assert detail["channels"]["gps.heading"]["value"] == 42.0

    msgs = client.get("/api/sources/gps/messages?limit=10").json()
    assert any(m["error"] for m in msgs)
    assert any(m["samples"] == 1 and "HEHDT" in m["text"] for m in msgs)

    # Update: change parser options; messages survive, source restarts on same port.
    body["parser_options"] = {"sentences": ["GGA"]}
    assert client.put("/api/sources/gps", json=body).status_code == 200
    saved = (config.storage.data_dir / "settings" / "sources.json").read_text()
    assert '"GGA"' in saved and '"skipper"' in saved
    assert client.get("/api/sources/gps/messages").json()  # history kept
    assert list((config.storage.data_dir / "settings" / "history").glob("sources.*.json"))

    # Rename is refused; bad options are a readable 422; unknown source 404.
    assert client.put("/api/sources/gps", json={**body, "name": "x"}).status_code == 422
    r = client.post("/api/sources/validate", json={**body, "options": {"port": "nope"}})
    assert r.status_code == 422
    assert "port" in r.json()["detail"]
    assert client.get("/api/sources/nope").status_code == 404

    assert client.post("/api/sources/gps/restart").status_code == 204
    assert client.delete("/api/sources/gps").status_code == 204
    assert [s["config"]["name"] for s in client.get("/api/sources").json()] == ["sim"]


def test_disable_source_and_export_toml(client: TestClient) -> None:
    src = client.get("/api/sources/sim").json()["config"]
    r = client.put("/api/sources/sim", json={**src, "enabled": False})
    assert r.status_code == 200
    status = client.get("/api/sources/sim").json()["status"]
    assert status["state"] == "disabled"
    toml = client.get("/api/sources/export.toml").text
    assert 'name = "sim"' in toml and "enabled = false" in toml


def test_boats_and_nav_settings(client: TestClient) -> None:
    boats = client.get("/api/boats").json()
    assert {b["id"] for b in boats} == {"sailboat", "catamaran", "motorboat"}
    new = {**boats[0], "id": "my-boat", "name": "Seute Deern", "length": 9.4, "draft": 1.5}
    assert client.post("/api/boats", json=new).status_code == 201
    assert client.post("/api/boats", json=new).status_code == 422  # exists

    nav = client.get("/api/nav/settings").json()
    r = client.put("/api/nav/settings", json={**nav, "active_boat": "my-boat"})
    assert r.status_code == 200
    assert client.get("/api/info").json()["boat"]["name"] == "Seute Deern"
    assert client.delete("/api/boats/my-boat").status_code == 422  # in use
    assert client.put("/api/nav/settings", json={**nav, "active_boat": "nope"}).status_code == 422
    r = client.put("/api/boats/my-boat", json={**new, "draft": 1.6})
    assert r.json()["draft"] == 1.6
    assert client.put("/api/boats/my-boat", json={**new, "id": "other"}).status_code == 422

    toml = client.get("/api/boats/my-boat/export.toml").text
    assert 'name = "Seute Deern"' in toml
    r = client.post("/api/boats/import?id=copy", content=toml.encode())
    assert r.status_code == 201 and r.json()["id"] == "copy"
    assert client.post("/api/boats/import?id=copy", content=toml.encode()).status_code == 409

    client.put("/api/nav/settings", json=nav)
    assert client.delete("/api/boats/my-boat").status_code == 204
    assert "boat" in client.get("/api/nav/track?minutes=5").json()
