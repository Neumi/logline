"""Replay of recorded raw logs (UI-12, NF-32).

All replay sources share one :class:`ReplayClock`, so streams stay in sync with
each other at any speed. Messages keep their original receive timestamps.
"""

import asyncio
from datetime import datetime, timedelta
from pathlib import Path

from logline.sources.base import EmitFn, Source, SourceOptions
from logline.storage.rawlog import iter_raw


class ReplayClock:
    def __init__(self, data_start: datetime, speed: float) -> None:
        self.data_start = data_start
        self.speed = speed
        self._wall_start: float | None = None

    async def wait_until(self, t: datetime) -> None:
        loop = asyncio.get_running_loop()
        if self._wall_start is None:
            self._wall_start = loop.time()
        due = self._wall_start + (t - self.data_start).total_seconds() / self.speed
        delay = due - loop.time()
        if delay > 0:
            await asyncio.sleep(delay)

    def now(self) -> datetime:
        """The replayed moment: data start + elapsed wall time * speed (data start
        until the first message is due)."""
        if self._wall_start is None:
            return self.data_start
        elapsed = asyncio.get_running_loop().time() - self._wall_start
        return self.data_start + timedelta(seconds=elapsed * self.speed)


class ReplayOptions(SourceOptions):
    path: Path


class ReplaySource(Source):
    """Not configured directly — the runtime swaps every source for one in replay mode."""

    kind = "replay"
    Options = ReplayOptions
    options: ReplayOptions

    def __init__(self, name: str, options: SourceOptions, emit: EmitFn, clock: ReplayClock) -> None:
        super().__init__(name, options, emit)
        self.clock = clock

    async def run(self) -> None:
        for msg in iter_raw(self.options.path, self.name):
            await self.clock.wait_until(msg.received)
            self.emit(msg.data, msg.received)
