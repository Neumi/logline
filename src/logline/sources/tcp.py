"""TCP client reading newline-framed messages. Reconnects via the runtime's restart."""

import asyncio
from typing import Any

from pydantic import Field

from logline.sources.base import MAX_LINE, Source, SourceOptions, emit_lines


class TcpClientOptions(SourceOptions):
    host: str
    port: int = Field(ge=1, le=65535)
    connect_timeout: float = Field(default=5.0, gt=0)


class TcpClientSource(Source):
    """Connect to a TCP server and read newline-terminated messages. Reconnects on loss."""

    kind = "tcp-client"
    Options = TcpClientOptions
    options: TcpClientOptions

    _local: str | None = None

    def status(self) -> dict[str, Any]:
        return {
            "remote": f"{self.options.host}:{self.options.port}",
            "connected": self._local is not None,
            "local": self._local,
        }

    async def run(self) -> None:
        o = self.options
        async with asyncio.timeout(o.connect_timeout):
            reader, writer = await asyncio.open_connection(o.host, o.port, limit=MAX_LINE)
        local = writer.get_extra_info("sockname")
        self._local = f"{local[0]}:{local[1]}" if local else "?"
        try:
            await emit_lines(self, reader)
        finally:
            self._local = None
            writer.close()
