"""Serial port (NMEA 0183 over RS-232/422 or a USB adapter) reading newline-framed messages.

Needs the optional dependency: ``pip install logline[serial]``.
"""

from typing import Any

from pydantic import Field

from logline.sources.base import MAX_LINE, Source, SourceOptions, emit_lines
from logline.sources.serialports import SERIAL_PORT_CHOICES


class SerialOptions(SourceOptions):
    port: str = Field(
        description="e.g. /dev/ttyUSB0 (Linux), /dev/cu.usbserial-… (macOS), COM3 (Windows)",
        json_schema_extra=SERIAL_PORT_CHOICES,
    )
    baudrate: int = Field(default=4800, gt=0)


class SerialSource(Source):
    """Read newline-terminated messages from a serial port (RS-232/422 via USB adapter)."""

    kind = "serial"
    Options = SerialOptions
    options: SerialOptions

    _open = False

    def status(self) -> dict[str, Any]:
        return {"port": self.options.port, "baudrate": self.options.baudrate, "open": self._open}

    async def run(self) -> None:
        try:
            import serial_asyncio
        except ImportError:
            raise RuntimeError("serial support missing: pip install 'logline[serial]'") from None
        reader, writer = await serial_asyncio.open_serial_connection(
            url=self.options.port, baudrate=self.options.baudrate, limit=MAX_LINE
        )
        self._open = True
        try:
            await emit_lines(self, reader)
        finally:
            self._open = False
            writer.close()
