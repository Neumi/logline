"""Cache of the most recent value per channel — used for event snapshots and new clients."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from logline.core.clock import isoformat
from logline.core.model import FieldValue, Quality, Sample


@dataclass(slots=True)
class ChannelValue:
    value: FieldValue
    received: datetime
    unit: str | None
    quality: Quality


class LatestValues:
    def __init__(self) -> None:
        self._values: dict[str, ChannelValue] = {}

    def update(self, sample: Sample) -> None:
        for name, value in sample.fields.items():
            quality = Quality.SUSPECT if name in sample.flags else sample.quality
            self._values[f"{sample.source}.{name}"] = ChannelValue(
                value, sample.received, sample.units.get(name), quality
            )

    def get(self, channel: str) -> ChannelValue | None:
        return self._values.get(channel)

    def names(self) -> list[str]:
        """All channels, in the order first seen."""
        return list(self._values)

    def values(self) -> dict[str, FieldValue]:
        """Plain channel → value mapping, as stored in event snapshots (EV-02)."""
        return {k: v.value for k, v in self._values.items()}

    def to_dict(self) -> dict[str, dict[str, Any]]:
        return {
            k: {
                "value": v.value,
                "received": isoformat(v.received),
                "unit": v.unit,
                "quality": v.quality.value,
            }
            for k, v in self._values.items()
        }
