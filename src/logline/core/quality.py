"""Plausibility checks (DA-11).

* ``limits``: out-of-range values are flagged as suspect, never dropped.
* ``checks`` (ValueCheck, per source, chosen in Settings → Data sources): implausible
  values are dropped (or flagged) before they reach the live values, history and
  charts. The raw log always keeps the message.

Example: a depth sounder that now and then sends 0.0 or a wild jump with a valid
checksum gets ``min = 0.3`` and ``max_rate`` checks.
"""

import dataclasses
import math
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from logline.core.model import Quality, Sample

Limits = Mapping[str, tuple[float, float]]


def apply_limits(sample: Sample, limits: Limits) -> Sample:
    """Flag non-finite and out-of-range fields; downgrade GOOD samples to SUSPECT."""
    flags = list(sample.flags)
    fields = dict(sample.fields)
    for name, value in sample.fields.items():
        if isinstance(value, bool) or not isinstance(value, int | float):
            continue
        if isinstance(value, float) and not math.isfinite(value):
            fields[name] = None  # NaN/inf are not valid JSON and mean "no value"
            flags.append(name)
        elif name in limits:
            lo, hi = limits[name]
            if not lo <= value <= hi:
                flags.append(name)
    if len(flags) == len(sample.flags):
        return sample
    quality = Quality.SUSPECT if sample.quality is Quality.GOOD else sample.quality
    return dataclasses.replace(sample, fields=fields, flags=tuple(flags), quality=quality)


class ValueCheck(BaseModel):
    """Plausibility check of one field of a source (without the source prefix)."""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1, max_length=100)
    enabled: bool = True
    min: float | None = None
    max: float | None = None
    # Largest believable change per second from the last accepted value.
    max_rate: float | None = Field(default=None, gt=0)
    # Must agree with another field of the same message: value ≈ ref * factor, within
    # ref_tolerance + ref_tolerance_pct % of the expected value.
    ref_field: str | None = None
    ref_factor: float = 1.0
    ref_tolerance: float = Field(default=10.0, ge=0)
    ref_tolerance_pct: float = Field(default=2.0, ge=0)
    # drop_message: the whole message (its other fields are as broken), drop_value:
    # this field only, flag: keep it, marked suspect.
    action: Literal["drop_message", "drop_value", "flag"] = "drop_message"


RATE_GAP_S = 60.0  # after this long without an accepted value, take the next one as is
RELOCK_COUNT = 3  # this many rejected values agreeing with each other: a real jump
# Times are arrival times: after a few lost messages the rest come in a burst, so allow
# this much extra time.
BURST_S = 5.0


def _number(v: object) -> float | None:
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
        return None
    return float(v)


@dataclasses.dataclass
class _RateState:
    last: tuple[datetime, float] | None = None
    pending: list[tuple[datetime, float]] = dataclasses.field(default_factory=list)


class ValueChecker:
    """Applies a source's ValueChecks; keeps the last accepted value per field for the
    rate check. ``rejected`` counts dropped/flagged values, ``last_reason`` says why."""

    def __init__(self, checks: Sequence[ValueCheck]) -> None:
        self.checks = [c for c in checks if c.enabled]
        self._rate: dict[str, _RateState] = {}
        self.rejected = 0
        self.last_reason: str | None = None

    def apply(self, sample: Sample) -> Sample | None:
        """The sample to use (possibly without or flagging fields), None to drop it."""
        drop: list[str] = []
        flag: list[str] = []
        for c in self.checks:
            raw = sample.fields.get(c.field)
            if raw is None:
                continue
            value = _number(raw)
            reason = (
                f"{c.field} {raw!r} is not a number"
                if value is None
                else self._reason(c, value, sample)
            )
            if reason is None:
                continue
            self.rejected += 1
            self.last_reason = reason
            if c.action == "drop_message":
                return None
            (drop if c.action == "drop_value" else flag).append(c.field)
        if not drop and not flag:
            return sample
        fields = {k: v for k, v in sample.fields.items() if k not in drop}
        if not fields:
            return None
        quality = Quality.SUSPECT if flag and sample.quality is Quality.GOOD else sample.quality
        return dataclasses.replace(
            sample, fields=fields, flags=(*sample.flags, *flag), quality=quality
        )

    def _reason(self, c: ValueCheck, value: float, sample: Sample) -> str | None:
        unit = sample.units.get(c.field, "")
        what = f"{c.field} {value:g}{f' {unit}' if unit else ''}"
        if (c.min is not None and value < c.min) or (c.max is not None and value > c.max):
            return f"{what} outside {c.min} … {c.max}"
        if c.ref_field:
            ref = _number(sample.fields.get(c.ref_field))
            if ref is not None:
                expected = ref * c.ref_factor
                if abs(value - expected) > c.ref_tolerance + c.ref_tolerance_pct / 100 * abs(
                    expected
                ):
                    return (
                        f"{what} does not match {c.ref_field} {ref:g} (expected ≈ {expected:.1f})"
                    )
        if c.max_rate is not None:
            return self._rate_reason(c, value, sample.received, what)
        return None

    def _rate_reason(self, c: ValueCheck, value: float, t: datetime, what: str) -> str | None:
        assert c.max_rate is not None
        s = self._rate.setdefault(c.field, _RateState())

        def believable(a: tuple[datetime, float], b: tuple[datetime, float]) -> bool:
            dt = abs((b[0] - a[0]).total_seconds())
            return abs(b[1] - a[1]) <= c.max_rate * (dt + BURST_S)  # type: ignore[operator]

        if (
            s.last is None
            or (t - s.last[0]).total_seconds() > RATE_GAP_S
            or believable(s.last, (t, value))
        ):
            s.last, s.pending = (t, value), []
            return None
        # A real jump (e.g. a sensor restart) repeats: accept once values agree again.
        s.pending = [p for p in s.pending if believable(p, (t, value))] + [(t, value)]
        if len(s.pending) >= RELOCK_COUNT:
            s.last, s.pending = (t, value), []
            return None
        dt = (t - s.last[0]).total_seconds()
        return f"{what}: jump of {value - s.last[1]:+.1f} in {dt:.1f} s (max {c.max_rate:g}/s)"
