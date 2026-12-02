"""Common data model shared by sources, parsers, storage and the API."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from logline.core.clock import isoformat

FieldValue = float | int | str | bool | None


class Quality(StrEnum):
    GOOD = "good"
    SUSPECT = "suspect"
    BAD = "bad"


@dataclass(frozen=True, slots=True)
class RawMessage:
    """Bytes exactly as received from a source, stamped on arrival (DA-09)."""

    source: str
    received: datetime
    data: bytes


@dataclass(frozen=True, slots=True)
class Sample:
    """Parsed, normalised values from one message (DA-10).

    Channels are addressed as ``<source>.<field>``, e.g. ``gps.lat`` or ``sounder.water_depth``.
    ``time`` is the sensor's own timestamp if the message carries one; ``received``
    is always our clock at arrival (TI-04).
    """

    source: str
    kind: str
    received: datetime
    fields: Mapping[str, FieldValue]
    time: datetime | None = None
    units: Mapping[str, str] = field(default_factory=dict)
    quality: Quality = Quality.GOOD
    flags: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "kind": self.kind,
            "received": isoformat(self.received),
            "time": isoformat(self.time) if self.time else None,
            "fields": dict(self.fields),
            "units": dict(self.units),
            "quality": self.quality.value,
            "flags": list(self.flags),
        }
