"""Outliers in a depth series: single readings (or short bursts) far from the rest, as a
depth sounder sends in aerated water, over weed or in a wake. Used for the depth in the
navigation state (core/nav.py) and for its history in the charts
(storage/timeseries.py, ``despike``).

A reading is an outlier when it is more than ``jump_m`` from the last good one, plus
``max_rate_m_s`` for every second since then (normal movement, gaps in the data). A real
change of level (a sensor restarted, a new mapping) is taken once the new readings have
agreed with each other for ``confirm_s``.
"""

from dataclasses import dataclass, field

DEPTH_JUMP_M = 8.0
DEPTH_MAX_RATE_M_S = 2.0  # the bottom under a boat at 10 kn rarely changes faster
DEPTH_CONFIRM_S = 10.0


@dataclass
class SpikeFilter:
    jump_m: float = DEPTH_JUMP_M
    max_rate_m_s: float = DEPTH_MAX_RATE_M_S
    confirm_s: float = DEPTH_CONFIRM_S
    good: tuple[float, float] | None = None  # (t, value) of the last good reading
    last: tuple[float, bool] | None = None  # (t, kept) of the last reading checked
    _pending: list[tuple[float, float]] = field(default_factory=list)  # a new level?

    def _allowed(self, dt: float) -> float:
        return self.jump_m + self.max_rate_m_s * max(0.0, dt)

    def check(self, t: float, v: float) -> bool:
        """True: a good reading. ``t`` in seconds; the same or an older reading than the
        last one checked gets the same answer again (the live state is resolved often)."""
        if self.last is not None and t <= self.last[0]:
            return self.last[1]
        kept = self._check(t, v)
        self.last = (t, kept)
        return kept

    def _check(self, t: float, v: float) -> bool:
        if self.good is None or abs(v - self.good[1]) <= self._allowed(t - self.good[0]):
            self.good = (t, v)
            self._pending.clear()
            return True
        if self._pending:
            pt, pv = self._pending[-1]
            if abs(v - pv) > self._allowed(t - pt):
                self._pending.clear()  # not even close to the other odd ones: start again
        self._pending.append((t, v))
        if t - self._pending[0][0] >= self.confirm_s:  # held long enough: the new level
            self.good = (t, v)
            self._pending.clear()
            return True
        return False
