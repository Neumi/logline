"""In-process publish/subscribe bus.

Publishing never blocks: every subscriber has a bounded queue, and a slow subscriber
(e.g. a laggy browser) loses its *oldest* items instead of stalling ingest. Not
thread-safe — publish and subscribe from the event loop thread only.
"""

import asyncio
from types import TracebackType
from typing import Self

TOPIC_SAMPLE = "sample"
TOPIC_EVENT = "event"
TOPIC_HEALTH = "health"
TOPIC_NAV = "nav"
TOPIC_SETTINGS = "settings"
TOPIC_RECORD = "record"  # a drawing, waypoint, route or saved track changed
TOPIC_AIS = "ais"  # the AIS targets around (core/ais.py)
TOPIC_SONAR = "sonar"  # an echo line of a sonar (core/sonar.py): only on /ws/sonar

Item = tuple[str, object]


class Subscription:
    def __init__(self, bus: "Bus", topics: frozenset[str] | None, maxsize: int) -> None:
        self._bus = bus
        self._topics = topics
        self._queue: asyncio.Queue[Item] = asyncio.Queue(maxsize)
        self.dropped = 0

    def matches(self, topic: str) -> bool:
        return self._topics is None or topic in self._topics

    def offer(self, topic: str, item: object) -> None:
        try:
            self._queue.put_nowait((topic, item))
        except asyncio.QueueFull:
            self._queue.get_nowait()
            self.dropped += 1
            self._queue.put_nowait((topic, item))

    async def get(self) -> Item:
        return await self._queue.get()

    def get_nowait_many(self, max_items: int) -> list[Item]:
        items: list[Item] = []
        while len(items) < max_items:
            try:
                items.append(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        return items

    def close(self) -> None:
        self._bus._subs.discard(self)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


class Bus:
    def __init__(self) -> None:
        self._subs: set[Subscription] = set()

    def subscribe(self, *topics: str, maxsize: int = 1000) -> Subscription:
        """Subscribe to the given topics (all topics if none given)."""
        sub = Subscription(self, frozenset(topics) if topics else None, maxsize)
        self._subs.add(sub)
        return sub

    def publish(self, topic: str, item: object) -> None:
        for sub in tuple(self._subs):
            if sub.matches(topic):
                sub.offer(topic, item)

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)
