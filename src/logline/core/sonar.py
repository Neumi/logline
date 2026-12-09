"""The echo lines of the sonars (parsers/openecho.py ``sonar`` samples), for the sonar window.

Kept in memory per source, the last ``KEEP`` lines (a couple of minutes), so a window that
opens shows the recent echogram at once; new lines are published on the bus
(``TOPIC_SONAR``, /ws/sonar). Not channels and not in the history: a line is up to a
thousand values.
"""

from collections import deque
from typing import Any

from logline.core.clock import isoformat
from logline.core.model import Sample

KEEP = 1500  # lines per sonar: 2.5 min at 10 lines a second


class SonarLines:
    def __init__(self, keep: int = KEEP) -> None:
        self.keep = keep
        self._lines: dict[str, deque[dict[str, Any]]] = {}

    def add(self, sample: Sample) -> dict[str, Any]:
        line = {"source": sample.source, "t": isoformat(sample.received), **sample.fields}
        self._lines.setdefault(sample.source, deque(maxlen=self.keep)).append(line)
        return line

    def recent(self, limit: int = KEEP) -> list[dict[str, Any]]:
        """The last ``limit`` lines of every sonar, oldest first per sonar."""
        return [x for q in self._lines.values() for x in list(q)[-limit:]]

    def forget(self, source: str) -> None:
        self._lines.pop(source, None)
