"""Source plugin API.

A source only *reads* — framing bytes into messages and calling :meth:`Source.emit`.
Parsing, raw logging, health tracking and restarts are done by the runtime, so a
driver stays small and a crash in one driver never affects another (DA-01).
"""

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import datetime
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

from logline.core.clock import utc_now
from logline.core.model import RawMessage

EmitFn = Callable[[RawMessage], None]
PositionFn = Callable[[], tuple[float, float] | None]  # the boat: lat, lon (None: no fix)

MAX_LINE = 64 * 1024


class SourceOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Source(ABC):
    kind: ClassVar[str]
    title: ClassVar[str] = ""  # a short name for the kind list (optional)
    Options: ClassVar[type[SourceOptions]] = SourceOptions

    def __init__(self, name: str, options: SourceOptions, emit: EmitFn) -> None:
        self.name = name
        self.options = options
        self._emit = emit
        # set by the runtime: for sources that ask for data around the boat (aisstream)
        self.boat_position: PositionFn = lambda: None

    def status(self) -> dict[str, Any]:
        """Transport details for the sources page (bound port, peers, …). JSON-safe."""
        return {}

    def emit(self, data: bytes, received: datetime | None = None) -> None:
        """Hand one message to the runtime. Timestamp is taken here unless given."""
        self._emit(RawMessage(self.name, received or utc_now(), data))

    @abstractmethod
    async def run(self) -> None:
        """Read until cancelled.

        Raise on errors (lost connection, missing device …): the runtime logs the
        error and restarts the source with backoff. Returning normally means the
        source is finished (e.g. end of replay) and will not be restarted.
        """


async def emit_lines(source: Source, reader: asyncio.StreamReader) -> None:
    """Emit each newline-terminated line from a stream until EOF (then raise)."""
    while True:
        try:
            line = await reader.readuntil(b"\n")
        except asyncio.IncompleteReadError as e:
            if e.partial.strip():
                source.emit(e.partial.rstrip(b"\r\n"))
            raise ConnectionError("stream closed by peer") from None
        except asyncio.LimitOverrunError:
            # Garbage without newlines (wrong baud rate, binary stream): skip it.
            await reader.read(MAX_LINE)
            continue
        line = line.rstrip(b"\r\n")
        if line:
            source.emit(line)
