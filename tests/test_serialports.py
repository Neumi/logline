"""The serial port pickers: listing the ports, and the fields that offer them."""

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from serial.tools import list_ports

from logline.api.app import create_app
from logline.config import AppConfig
from logline.core.runtime import Runtime
from logline.plugins import Registry
from logline.sources.openecho import OpenEchoOptions
from logline.sources.serial import SerialOptions
from logline.sources.serialports import list_serial_ports


def _port(device: str, description: str = "n/a", hwid: str = "n/a") -> SimpleNamespace:
    return SimpleNamespace(device=device, description=description, hwid=hwid)


@pytest.fixture
def ports(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Fake ports: a built-in UART and two USB adapters, one with a by-id name."""
    dev = tmp_path / "dev"
    dev.mkdir()
    for name in ("ttyS0", "ttyUSB0", "ttyACM0"):
        (dev / name).touch()
    by_id = tmp_path / "by-id"
    by_id.mkdir()
    (by_id / "usb-FTDI_FT232R_A1-if00-port0").symlink_to(dev / "ttyUSB0")
    monkeypatch.setattr(list_ports, "comports", lambda: [
        _port(str(dev / "ttyS0")),
        _port(str(dev / "ttyUSB0"), "FT232R USB UART", "USB VID:PID=0403:6001"),
        _port(str(dev / "ttyACM0"), "u-blox 7 - GPS/GNSS Receiver", "USB VID:PID=1546:01A7"),
    ])  # fmt: skip
    return tmp_path


def test_usb_adapters_first_with_their_stable_names(ports: Path) -> None:
    got = list_serial_ports(ports / "by-id")
    assert [Path(p["device"]).name for p in got] == ["ttyACM0", "ttyUSB0", "ttyS0"]
    assert got[1]["by_id"] == str(ports / "by-id" / "usb-FTDI_FT232R_A1-if00-port0")
    assert got[1]["description"] == "FT232R USB UART"
    assert got[0]["by_id"] is None
    assert got[2] == {"device": str(ports / "dev" / "ttyS0"), "by_id": None,
                      "description": "", "hwid": ""}  # fmt: skip


def test_no_by_id_folder(ports: Path) -> None:
    assert all(p["by_id"] is None for p in list_serial_ports(ports / "missing"))


def test_port_fields_offer_the_ports() -> None:
    for options in (SerialOptions, OpenEchoOptions):
        assert options.model_json_schema()["properties"]["port"]["x-choices"] == "serial-ports"


@pytest.fixture
def client(sim_config: AppConfig) -> Iterator[TestClient]:
    runtime = Runtime(sim_config, registry=Registry.default(load_entry_points=False))
    with TestClient(create_app(runtime)) as c:
        yield c


def test_api_lists_the_ports(client: TestClient, ports: Path) -> None:
    r = client.get("/api/serial-ports")
    assert r.status_code == 200
    got = [p["description"] for p in r.json()]
    assert got == ["u-blox 7 - GPS/GNSS Receiver", "FT232R USB UART", ""]
