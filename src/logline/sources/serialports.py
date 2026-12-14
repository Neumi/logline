"""The serial ports of this computer, for the port pickers in the settings
(``GET /api/serial-ports``). Options fields offer them with
``json_schema_extra=SERIAL_PORT_CHOICES``.

Needs pyserial (``pip install logline[serial]``); without it the list is empty.
"""

from pathlib import Path
from typing import Any

# marks an options field whose value is a serial port (forms.js: a drop-down of ports)
SERIAL_PORT_CHOICES: dict[str, Any] = {"x-choices": "serial-ports"}

BY_ID = Path("/dev/serial/by-id")  # Linux: names that stay the same when replugged


def _by_id(by_id_dir: Path) -> dict[str, str]:
    """Device path → its stable name under ``/dev/serial/by-id`` (Linux)."""
    out: dict[str, str] = {}
    try:
        for link in sorted(by_id_dir.iterdir()):
            out.setdefault(str(link.resolve()), str(link))
    except OSError:
        pass
    return out


def list_serial_ports(by_id_dir: Path = BY_ID) -> list[dict[str, Any]]:
    """``[{device, by_id, description, hwid}]``, USB adapters first. ``by_id``: the stable
    name of the device (Linux), else null."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    by_id = _by_id(by_id_dir)
    ports = []
    for p in list_ports.comports():
        device = str(p.device)
        description = p.description if p.description and p.description != "n/a" else ""
        hwid = p.hwid if p.hwid and p.hwid != "n/a" else ""
        ports.append(
            {"device": device, "by_id": by_id.get(device), "description": description, "hwid": hwid}
        )
    # adapters with a USB id first (the ones you plug in), then the rest by name
    return sorted(ports, key=lambda p: (not p["hwid"].startswith("USB"), p["device"]))
