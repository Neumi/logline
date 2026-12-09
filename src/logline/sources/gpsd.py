"""gpsd (the GPS daemon on Linux / Raspberry Pi, port 2947): asks for its JSON reports
and reads them line by line. A USB GPS mouse or an AIS receiver attached to gpsd needs
no NMEA set-up of its own. Use with the ``gpsd`` parser. Reconnects via the runtime."""

import asyncio
from typing import Any

from pydantic import Field

from logline.sources.base import MAX_LINE, Source, SourceOptions, emit_lines

WATCH = b'?WATCH={"enable":true,"json":true,"scaled":true};\n'


class GpsdOptions(SourceOptions):
    host: str = "127.0.0.1"
    port: int = Field(default=2947, ge=1, le=65535)
    connect_timeout: float = Field(default=5.0, gt=0)


class GpsdSource(Source):
    """Connect to gpsd and read its JSON reports (TPV position, SKY satellites, AIS)."""

    kind = "gpsd"
    Options = GpsdOptions
    options: GpsdOptions

    _connected = False

    def status(self) -> dict[str, Any]:
        return {"remote": f"{self.options.host}:{self.options.port}", "connected": self._connected}

    async def run(self) -> None:
        o = self.options
        async with asyncio.timeout(o.connect_timeout):
            reader, writer = await asyncio.open_connection(o.host, o.port, limit=MAX_LINE)
        self._connected = True
        try:
            writer.write(WATCH)
            await writer.drain()
            await emit_lines(self, reader)
        finally:
            self._connected = False
            writer.close()
