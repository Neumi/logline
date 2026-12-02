"""JSON-lines parser: one JSON object per line, nested objects flattened with dots.

``{"depth": 812.3, "power": {"voltage": 2990}}`` → fields ``depth``, ``power.voltage``.
"""

import json
from typing import Any

from pydantic import Field

from logline.core.clock import parse_iso
from logline.core.model import FieldValue, RawMessage, Sample
from logline.parsers.base import ParseError, Parser, ParserOptions


class JsonLinesOptions(ParserOptions):
    kind: str = "telemetry"
    time_field: str | None = None  # ISO 8601 sensor timestamp, removed from the fields
    units: dict[str, str] = Field(default_factory=dict)


class JsonLinesParser(Parser):
    """One JSON object per message (or per line). Nested objects become dotted
    field names (power.voltage); numbers, text and booleans are kept."""

    name = "json"
    Options = JsonLinesOptions
    options: JsonLinesOptions

    def parse(self, msg: RawMessage) -> list[Sample]:
        samples = []
        for line in msg.data.splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as e:
                raise ParseError(f"invalid JSON: {e}") from None
            if not isinstance(obj, dict):
                raise ParseError("expected a JSON object")
            fields: dict[str, FieldValue] = {}
            _flatten(obj, "", fields)
            time = None
            if self.options.time_field:
                raw_time = fields.pop(self.options.time_field, None)
                if isinstance(raw_time, str):
                    time = parse_iso(raw_time)
            samples.append(
                Sample(
                    self.source,
                    self.options.kind,
                    msg.received,
                    fields,
                    time=time,
                    units=self.options.units,
                )
            )
        return samples


def _flatten(obj: dict[str, Any], prefix: str, out: dict[str, FieldValue]) -> None:
    for key, value in obj.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            _flatten(value, f"{name}.", out)
        elif value is None or isinstance(value, bool | int | float | str):
            out[name] = value
        else:
            raise ParseError(f"unsupported value for {name!r}: {type(value).__name__}")
