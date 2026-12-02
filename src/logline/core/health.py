"""Per-source health tracking (DA-12)."""

import math
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from logline.core.clock import isoformat

RATE_WINDOW = 10  # ticks (≈ seconds) — smooths sources that send every few seconds


class SourceState(StrEnum):
    STARTING = "starting"  # running, no message yet
    OK = "ok"
    STALE = "stale"  # running, but no message within stale_after
    FAILED = "failed"  # crashed, waiting for restart
    STOPPED = "stopped"  # finished (e.g. end of replay)
    DISABLED = "disabled"


def age_state(age_s: float | None, stale_after: float, lost_after: float) -> SourceState:
    """Green / yellow / red of how old something is, in a source's terms: ``ok`` up to
    ``stale_after`` (the source's own setting), ``stale`` up to ``lost_after``, then
    ``failed``. Nothing received yet (``None``): ``failed``. Used for the sources
    themselves and for the age of the boat position."""
    if age_s is None or age_s > max(lost_after, stale_after):
        return SourceState.FAILED
    return SourceState.OK if age_s <= stale_after else SourceState.STALE


@dataclass
class SourceHealth:
    name: str
    kind: str
    parser: str | None
    stale_after: float
    state: SourceState = SourceState.STARTING
    messages: int = 0
    parse_errors: int = 0
    restarts: int = 0
    rate_hz: float = 0.0
    last_received: datetime | None = None
    last_error: str | None = None
    rejected: int = 0  # values failing a value check (core/quality.py)
    last_rejected: str | None = None
    _last_message_mono: float | None = field(default=None, repr=False)
    _started_mono: float = field(default_factory=time.monotonic, repr=False)
    # (monotonic time, message count) samples over the rate window
    _rate_window: deque[tuple[float, int]] = field(
        default_factory=lambda: deque(maxlen=RATE_WINDOW + 1), repr=False
    )

    def on_start(self) -> None:
        self.state = SourceState.STARTING
        self._started_mono = time.monotonic()

    def on_message(self, received: datetime) -> None:
        self.messages += 1
        self.last_received = received
        self._last_message_mono = time.monotonic()
        if self.state in (SourceState.STARTING, SourceState.STALE):
            self.state = SourceState.OK

    def on_error(self, error: str) -> None:
        self.state = SourceState.FAILED
        self.last_error = error

    def tick(self) -> None:
        """Called periodically: update message rate and stale state."""
        now = time.monotonic()
        self._rate_window.append((now, self.messages))
        t0, n0 = self._rate_window[0]
        if now > t0:
            self.rate_hz = (self.messages - n0) / (now - t0)
        if self.state in (SourceState.OK, SourceState.STARTING):
            last = self._last_message_mono or self._started_mono
            # a running source never "fails" by age alone: only ok → stale
            if age_state(now - last, self.stale_after, math.inf) is not SourceState.OK:
                self.state = SourceState.STALE

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "parser": self.parser,
            "state": self.state.value,
            "messages": self.messages,
            "parse_errors": self.parse_errors,
            "restarts": self.restarts,
            "rate_hz": round(self.rate_hz, 2),
            "last_received": isoformat(self.last_received) if self.last_received else None,
            "last_error": self.last_error,
            "rejected": self.rejected,
            "last_rejected": self.last_rejected,
        }
