"""Channel history for plots (LG-02): numeric values averaged into fixed time buckets.

Every numeric field of every sample is accumulated per channel into buckets of
``resolution`` seconds (default 1 s) and stored as average, minimum and maximum,
so zoomed-out plots still show spikes. Bad-quality samples are not recorded.

This is *derived* data: the raw logs remain the source of truth, so history has a
retention period (LG-05) and could be rebuilt from raw logs by replaying them.

Writes are batched: :meth:`record` only touches memory; :meth:`flush` (called
every second by the runtime) writes finished buckets in one transaction.
"""

import asyncio
import math
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from logline.core.despike import SpikeFilter
from logline.core.model import Quality, Sample

SCHEMA = """
CREATE TABLE IF NOT EXISTS series (
    id      INTEGER PRIMARY KEY,
    channel TEXT NOT NULL UNIQUE,
    unit    TEXT
);
CREATE TABLE IF NOT EXISTS points (
    series INTEGER NOT NULL,
    t      REAL NOT NULL,      -- bucket start, unix seconds UTC
    v      REAL NOT NULL,      -- average
    lo     REAL NOT NULL,      -- minimum
    hi     REAL NOT NULL,      -- maximum
    PRIMARY KEY (series, t)
) WITHOUT ROWID;
"""


@dataclass(slots=True)
class _Bucket:
    t: float
    total: float
    n: int
    lo: float
    hi: float
    unit: str | None


class TimeSeriesStore:
    def __init__(self, path: Path, resolution: float = 1.0) -> None:
        self.path = path
        self.resolution = resolution
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.Lock()
        self._open_buckets: dict[str, _Bucket] = {}
        self._done: list[tuple[str, _Bucket]] = []
        self._series: dict[str, int] = {}

    # --- lifecycle -------------------------------------------------------------

    async def open(self) -> None:
        await asyncio.to_thread(self._open)

    def _open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")  # derived data: speed over durability
        conn.executescript(SCHEMA)
        self._series = {ch: sid for sid, ch in conn.execute("SELECT id, channel FROM series")}
        self._conn = conn

    async def close(self) -> None:
        # Close all open buckets so the last second isn't lost.
        self._done.extend(self._open_buckets.items())
        self._open_buckets.clear()
        await self.flush()
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    # --- writing (event loop) -------------------------------------------------

    def record(self, sample: Sample) -> None:
        if sample.quality is Quality.BAD:
            return
        t = sample.received.timestamp()
        bucket_t = math.floor(t / self.resolution) * self.resolution
        for name, value in sample.fields.items():
            if isinstance(value, bool) or not isinstance(value, int | float):
                continue
            v = float(value)
            if not math.isfinite(v):
                continue
            channel = f"{sample.source}.{name}"
            b = self._open_buckets.get(channel)
            if b is not None and b.t != bucket_t:
                self._done.append((channel, b))
                b = None
            if b is None:
                self._open_buckets[channel] = _Bucket(bucket_t, v, 1, v, v, sample.units.get(name))
            else:
                b.total += v
                b.n += 1
                b.lo = min(b.lo, v)
                b.hi = max(b.hi, v)

    def close_stale_buckets(self, now: datetime) -> None:
        """Finish buckets of channels that stopped sending (otherwise never written)."""
        cutoff = now.timestamp() - 2 * self.resolution
        for channel in [c for c, b in self._open_buckets.items() if b.t < cutoff]:
            self._done.append((channel, self._open_buckets.pop(channel)))

    async def flush(self) -> int:
        if not self._done:
            return 0
        rows, self._done = self._done, []
        await asyncio.to_thread(self._write, rows)
        return len(rows)

    def _write(self, rows: list[tuple[str, _Bucket]]) -> None:
        with self._lock:
            conn = self._db
            conn.execute("BEGIN")
            try:
                for channel, b in rows:
                    sid = self._series_id(conn, channel, b.unit)
                    conn.execute(
                        "INSERT OR REPLACE INTO points (series, t, v, lo, hi)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (sid, b.t, b.total / b.n, b.lo, b.hi),
                    )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def _series_id(self, conn: sqlite3.Connection, channel: str, unit: str | None) -> int:
        sid = self._series.get(channel)
        if sid is None:
            cur = conn.execute("INSERT INTO series (channel, unit) VALUES (?, ?)", (channel, unit))
            sid = int(cur.lastrowid or 0)
            self._series[channel] = sid
        return sid

    async def prune(self, before: datetime) -> int:
        return await asyncio.to_thread(self._prune, before.timestamp())

    def _prune(self, before: float) -> int:
        with self._lock:
            return self._db.execute("DELETE FROM points WHERE t < ?", (before,)).rowcount

    # --- reading ---------------------------------------------------------------

    @property
    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("time series store is not open")
        return self._conn

    async def channels(self) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._channels)

    def _channels(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT s.channel, s.unit, MIN(p.t), MAX(p.t) FROM series s"
                " JOIN points p ON p.series = s.id GROUP BY s.id ORDER BY s.channel"
            ).fetchall()
        return [{"channel": c, "unit": u, "first": f, "last": la} for c, u, f, la in rows]

    async def query(
        self,
        channels: list[str],
        start: datetime,
        end: datetime,
        max_points: int = 1000,
        despike: frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        """``despike``: channels whose outliers are left out (core/despike.py)."""
        # Snapshot the unflushed buckets here, on the event loop that mutates them.
        pending = {
            c: _Bucket(b.t, b.total, b.n, b.lo, b.hi, b.unit)
            for c in channels
            if (b := self._open_buckets.get(c)) is not None
        }
        return await asyncio.to_thread(
            self._query, channels, start, end, max_points, pending, despike
        )

    def _despiked(
        self, sid: int, unit: str | None, t0: float, t1: float, step: float, open_: _Bucket | None
    ) -> dict[str, Any]:
        """A series bucketed like _query, without its outliers: the stored buckets in order
        through a SpikeFilter (one whose own min and max are that far apart has an
        outlier in its average: left out too), then grouped into ``step`` buckets."""
        rows = self._db.execute(
            "SELECT t, v, lo, hi FROM points WHERE series = ? AND t >= ? AND t < ? ORDER BY t",
            (sid, t0, t1),
        ).fetchall()
        if open_ and t0 <= open_.t < t1 and (not rows or rows[-1][0] < open_.t):
            rows.append((open_.t, open_.total / open_.n, open_.lo, open_.hi))
        f = SpikeFilter()
        groups: dict[int, list[Any]] = {}  # bucket → [first t, sum, n, lo, hi]
        for t, v, lo, hi in rows:
            if v is None or hi - lo > f.jump_m or not f.check(t, v):
                continue
            g = groups.get(k := int((t - t0) / step))
            if g is None:
                groups[k] = [t, v, 1, lo, hi]
            else:
                g[1] += v
                g[2] += 1
                g[3] = min(g[3], lo)
                g[4] = max(g[4], hi)
        ordered = [groups[k] for k in sorted(groups)]
        return {
            "unit": unit,
            "t": [g[0] for g in ordered],
            "v": [g[1] / g[2] for g in ordered],
            "lo": [g[3] for g in ordered],
            "hi": [g[4] for g in ordered],
        }

    def _query(
        self,
        channels: list[str],
        start: datetime,
        end: datetime,
        max_points: int,
        pending: dict[str, _Bucket],
        despike: frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        t0, t1 = start.timestamp(), end.timestamp()
        # Downsample in SQL: group stored buckets into wider ones when needed.
        step = max(self.resolution, (t1 - t0) / max(1, max_points))
        out: dict[str, Any] = {"start": t0, "end": t1, "step": step, "series": {}}
        with self._lock:
            for channel in channels:
                row = self._db.execute(
                    "SELECT id, unit FROM series WHERE channel = ?", (channel,)
                ).fetchone()
                if row is None:
                    out["series"][channel] = {"unit": None, "t": [], "v": [], "lo": [], "hi": []}
                    continue
                sid, unit = row
                if channel in despike:
                    out["series"][channel] = self._despiked(
                        sid, unit, t0, t1, step, pending.pop(channel, None)
                    )
                    continue
                rows = self._db.execute(
                    "SELECT MIN(t), AVG(v), MIN(lo), MAX(hi) FROM points"
                    " WHERE series = ? AND t >= ? AND t < ?"
                    " GROUP BY CAST((t - ?) / ? AS INTEGER) ORDER BY 1",
                    (sid, t0, t1, t0, step),
                ).fetchall()
                out["series"][channel] = {
                    "unit": unit,
                    "t": [r[0] for r in rows],
                    "v": [r[1] for r in rows],
                    "lo": [r[2] for r in rows],
                    "hi": [r[3] for r in rows],
                }
        # Values not yet flushed (current bucket) — so live plots reach "now".
        for channel in channels:
            b = pending.get(channel)
            s = out["series"][channel]
            if b and t0 <= b.t < t1 and (not s["t"] or s["t"][-1] < b.t):
                s["t"].append(b.t)
                s["v"].append(b.total / b.n)
                s["lo"].append(b.lo)
                s["hi"].append(b.hi)
                s["unit"] = s["unit"] or b.unit
        return out
