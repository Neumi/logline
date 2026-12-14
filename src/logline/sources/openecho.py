"""Open Echo sonar (TUSS4470 shield on an Arduino) on a USB serial port.

Reads the shield's binary packets (core/openecho.py) and hands each complete packet on;
use with the ``openecho`` parser (depth and the sonar window). On connecting it asks the
shield for its settings and, if ``start_pinging`` is on, switches continuous pinging on
(the shield may be set to wait for commands after power-up).

Needs the optional dependency: ``pip install logline[serial]``.
"""

import asyncio
from typing import Any, Literal

from pydantic import Field

from logline.core import openecho as oe
from logline.sources.base import Source, SourceOptions
from logline.sources.serialports import SERIAL_PORT_CHOICES

BOOT_S = 2.0  # opening the port resets the Arduino: its boot loader waits this long
READ_SIZE = 65536


class OpenEchoOptions(SourceOptions):
    port: str = Field(
        description="e.g. /dev/ttyUSB0 or /dev/ttyACM0 (Linux), COM3 (Windows)",
        json_schema_extra=SERIAL_PORT_CHOICES,
    )
    baudrate: Literal[1000000, 2000000] = Field(
        default=1000000, description="UART_BAUD in the firmware (settings.h)"
    )
    start_pinging: bool = Field(
        default=True, description="switch continuous pinging on when connected"
    )


class OpenEchoSource(Source):
    """Open Echo sonar (TUSS4470 shield) on a USB serial port: binary packets, use with the
    ``openecho`` parser. Gives the depth and the echoes for the Sonar page and window."""

    kind = "openecho"
    title = "Open Echo sonar (USB)"
    Options = OpenEchoOptions
    options: OpenEchoOptions

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.reader = oe.PacketReader()
        self.packets = 0
        self.settings_seen = False
        self._open = False

    def status(self) -> dict[str, Any]:
        return {
            "port": self.options.port,
            "baudrate": self.options.baudrate,
            "open": self._open,
            "packets": self.packets,
            "skipped_bytes": self.reader.bad,
        }

    def feed(self, data: bytes) -> None:
        for packet in self.reader.feed(data):
            self.packets += 1
            if packet[2] == oe.PKT_SETTINGS:
                self.settings_seen = True
            self.emit(packet)

    async def run(self) -> None:
        try:
            import serial_asyncio
        except ImportError:
            raise RuntimeError("serial support missing: pip install 'logline[serial]'") from None
        reader, writer = await serial_asyncio.open_serial_connection(
            url=self.options.port, baudrate=self.options.baudrate
        )
        self._open = True
        self.reader = oe.PacketReader()
        hello = asyncio.create_task(self._hello(writer))
        try:
            while True:
                data = await reader.read(READ_SIZE)
                if not data:
                    raise ConnectionError("serial port closed (unplugged?)")
                self.feed(data)
        finally:
            hello.cancel()
            self._open = False
            writer.close()

    async def _hello(self, writer: asyncio.StreamWriter) -> None:
        """Ask for the settings (again until they come) and start pinging."""
        await asyncio.sleep(BOOT_S)
        for _ in range(5):
            writer.write(oe.build_packet(oe.CMD_GET_SETTINGS))
            await asyncio.sleep(1.0)
            if self.settings_seen:
                break
        if self.options.start_pinging:
            writer.write(oe.set_param(oe.P_STREAMING, 1))
