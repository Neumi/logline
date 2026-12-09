"""The runtime wires sources, parsers, storage and the bus together.

Pipeline per message (all on the event loop, no awaits — so ordering is preserved)::

    source.emit → raw log (disk) → parser → plausibility checks → latest values → bus

Every source runs in its own supervised task: an exception is logged, shown on the
Data sources page, and the source is restarted with exponential backoff.

Sources, the navigation settings and the active route are *managed settings*: seeded
from the TOML config on first start, then owned by ``<data_dir>/settings/*.json`` and
changed at runtime through the API. A source change restarts only that source. Boat
setups are files in the library (``storage/library.py``, shared and kept in git).
Waypoints, routes, drawings and saved tracks are records (``records.sqlite``).
"""

import asyncio
import logging
import shutil
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from logline import __version__
from logline.config import AppConfig, ConfigError, SourceConfig
from logline.core.ais import AisTargets
from logline.core.boats import DEFAULT_BOATS, BoatSetup, NavSettings
from logline.core.bus import (
    TOPIC_AIS,
    TOPIC_HEALTH,
    TOPIC_NAV,
    TOPIC_RECORD,
    TOPIC_SAMPLE,
    TOPIC_SETTINGS,
    TOPIC_SONAR,
    Bus,
)
from logline.core.chartdepth import ChartDepth
from logline.core.chartlayers import ChartLibrary
from logline.core.clock import isoformat, utc_now
from logline.core.health import SourceHealth, SourceState
from logline.core.latest import LatestValues
from logline.core.model import RawMessage
from logline.core.nav import DEFAULT_STALE_AFTER, NavTracker
from logline.core.quality import ValueChecker, apply_limits
from logline.core.route import ActiveNav, Route, RoutePoint, Waypoint
from logline.core.seamarks import SeamarkStore
from logline.core.shore import DepthAreas
from logline.core.sonar import SonarLines
from logline.parsers.base import Parser
from logline.plugins import Registry
from logline.sources.base import Source
from logline.sources.replay import ReplayClock, ReplayOptions, ReplaySource
from logline.storage.library import Library
from logline.storage.rawlog import RawLogWriter, first_timestamp
from logline.storage.records import Record, RecordNotFound, RecordStore
from logline.storage.settings import JsonDocument
from logline.storage.timeseries import TimeSeriesStore

log = logging.getLogger(__name__)

BACKOFF_MIN = 1.0
BACKOFF_MAX = 30.0
HEALTH_INTERVAL = 1.0
NAV_INTERVAL = 0.5
AIS_INTERVAL = 2.0
TRACE_LEN = 200
HISTORY_FLUSH_INTERVAL = 1.0
HISTORY_PRUNE_INTERVAL = 3600.0

# Distinct, dark-background friendly colours for sources without an explicit colour.
SOURCE_PALETTE = [
    "#4e9af1",
    "#f2a541",
    "#3fbf7f",
    "#e5534b",
    "#b083f0",
    "#2fb7c4",
    "#d4c84a",
    "#f07fb0",
    "#8fa1b3",
    "#7bc96f",
]


@dataclass(frozen=True)
class ReplaySettings:
    path: Path
    speed: float = 1.0


class SourceNotFound(KeyError):
    pass


class SetupNotFound(KeyError):
    pass


class ReadOnlyError(RuntimeError):
    """Raised for changes that are not allowed in the current mode (replay)."""


@dataclass(slots=True)
class Trace:
    """One received message and what the parser made of it — for live debugging."""

    received: datetime
    data: bytes
    samples: int
    error: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "received": isoformat(self.received),
            "text": self.data.decode("utf-8", errors="backslashreplace"),
            "bytes": len(self.data),
            "samples": self.samples,
            "error": self.error,
        }


@dataclass
class Pipeline:
    config: SourceConfig
    source: Source | None  # None when disabled
    parser: Parser | None
    health: SourceHealth
    traces: deque[Trace] = field(default_factory=lambda: deque(maxlen=TRACE_LEN))
    task: asyncio.Task[None] | None = None
    checker: ValueChecker = field(default_factory=lambda: ValueChecker([]))


_sources_adapter = TypeAdapter(list[SourceConfig])
_nav_adapter = TypeAdapter(NavSettings)
_active_adapter = TypeAdapter(ActiveNav)


class Runtime:
    def __init__(
        self,
        config: AppConfig,
        *,
        registry: Registry | None = None,
        replay: ReplaySettings | None = None,
    ) -> None:
        self.config = config
        self.registry = registry or Registry.default()
        self.replay = replay
        self.bus = Bus()
        self.latest = LatestValues()
        self.nav = NavTracker()
        self.ais = AisTargets()
        self.sonar = SonarLines()
        self.ais_state: list[dict[str, Any]] = []
        data_dir = config.storage.data_dir
        self.rawlog = None if replay else RawLogWriter(data_dir / "raw")
        # Replay sessions get their own databases so they never mix with live records.
        suffix = "-replay" if replay else ""
        self.records = RecordStore(data_dir / f"records{suffix}.sqlite")
        self.history = TimeSeriesStore(
            data_dir / f"timeseries{suffix}.sqlite", config.storage.history_resolution_s
        )
        settings_dir = data_dir / "settings"
        self.sources_doc = JsonDocument(settings_dir / "sources.json", _sources_adapter)
        self.nav_doc = JsonDocument(settings_dir / "nav.json", _nav_adapter)
        self.active_doc = JsonDocument(settings_dir / "active.json", _active_adapter)
        self.library = Library(
            config.library.dir or data_dir / "library", settings_dir / "history" / "library"
        )
        # depth under the cursor, from the bathymetry grids (api/bathy.py)
        self.chart_depth = ChartDepth(settings_dir / "bathy.json", data_dir / "bathy")
        # seamarks downloaded per area for offline use (api/seamarks.py)
        self.seamarks = SeamarkStore(data_dir / "seamarks")
        # their charted depth areas (dredged areas, harbour basins): depth readout fallback
        self.depth_areas = DepthAreas(data_dir / "seamarks")
        self.charts = ChartLibrary(data_dir / "charts", self.registry.charts.values())
        self.boats: list[BoatSetup] = []
        self.nav_settings = config.nav
        self.active = ActiveNav()
        self._route: list[RoutePoint] | None = None  # points of what is active
        self._active_name: str | None = None  # the name of the active route / waypoint
        self._seed_boats = False  # build(): the library is empty: write the defaults
        self.rawlog_errors = 0
        self.started_at: datetime | None = None
        self._pipelines: dict[str, Pipeline] = {}
        self._tasks: list[asyncio.Task[None]] = []
        self._replay_clock: ReplayClock | None = None
        self._lock = asyncio.Lock()
        self._built = False

    # --- setup ---------------------------------------------------------------

    @property
    def author(self) -> str:
        """The single local user, recorded with every change."""
        return self.config.user.name

    @property
    def health(self) -> dict[str, SourceHealth]:
        return {name: p.health for name, p in self._pipelines.items()}

    def build(self) -> None:
        """Load settings and validate all plugins without starting anything.

        Raises ConfigError. Reads, but never writes, the settings files.
        """
        if self._built:
            return
        sources = self.sources_doc.load() if self.sources_doc.exists() else self.config.sources
        if self.nav_doc.exists():
            self.nav_settings = self.nav_doc.load()
        elif self.config.boat:
            self.nav_settings = self.nav_settings.model_copy(
                update={"active_boat": self.config.boat}
            )
        if self.active_doc.exists():
            self.active = self.active_doc.load()
        self.boats = self.library.boats.load()
        if not self.boats:
            self.boats = [b.model_copy(deep=True) for b in DEFAULT_BOATS]
            self._seed_boats = True
        if self.active_boat is None:
            log.error(
                "boat %r is not in the library: using %s",
                self.nav_settings.active_boat,
                self.boats[0].id,
            )
            self.nav_settings = self.nav_settings.model_copy(
                update={"active_boat": self.boats[0].id}
            )
        if self.replay:
            self._replay_clock = self._make_replay_clock(sources)
        for sc in sources:
            self._pipelines[sc.name] = self._create_pipeline(sc)
        self._built = True

    def _make_replay_clock(self, sources: Iterable[SourceConfig]) -> ReplayClock:
        assert self.replay is not None
        starts = [
            t
            for sc in sources
            if sc.enabled and (t := first_timestamp(self.replay.path, sc.name)) is not None
        ]
        return ReplayClock(min(starts) if starts else utc_now(), self.replay.speed)

    def _create_pipeline(self, sc: SourceConfig) -> Pipeline:
        """Instantiate a source + parser from config. Raises ConfigError; starts nothing."""
        health = SourceHealth(sc.name, sc.kind, sc.parser, sc.stale_after)
        parser = self.registry.create_parser(sc)
        source: Source | None
        if self.replay and self._replay_clock:
            options = ReplayOptions(path=self.replay.path)
            source = ReplaySource(sc.name, options, self._handle_raw, self._replay_clock)
        else:
            # Validate options even for disabled sources, so a bad config is caught early.
            source = self.registry.create_source(sc, self._handle_raw)
            source.boat_position = self.boat_position
        if not sc.enabled:
            source = None
            health.state = SourceState.DISABLED
        return Pipeline(sc, source, parser, health, checker=ValueChecker(sc.checks))

    async def start(self) -> None:
        self.build()
        self.config.storage.data_dir.mkdir(parents=True, exist_ok=True)
        await self.records.open()
        await self.history.open()
        await asyncio.to_thread(self.charts.scan)
        try:
            await asyncio.to_thread(self.seamarks.load)
        except Exception:
            log.exception("seamarks in %s could not be read", self.seamarks.dir)
        if not self.replay:
            await self._seed_settings()
        await self._load_active()
        self.started_at = utc_now()
        self._spawn(self._health_loop(), "health")
        self._spawn(self._nav_loop(), "nav")
        self._spawn(self._ais_loop(), "ais")
        self._spawn(self._history_loop(), "history")
        if self.rawlog:
            self._spawn(self._flush_loop(self.rawlog), "rawlog-flush")
        for p in self._pipelines.values():
            self._start_pipeline(p)
        log.info(
            "runtime started with %d sources (settings: %s)",
            len(self._pipelines),
            self.sources_doc.path.parent,
        )

    async def _seed_settings(self) -> None:
        """First start: copy sources and settings from the TOML config into the managed
        settings, and the default boats into the library."""
        if not self.sources_doc.exists():
            await asyncio.to_thread(self.sources_doc.save, self.source_configs(), "config file")
            log.info("seeded %s from the config file", self.sources_doc.path)
        else:
            log.info(
                "sources are managed in %s; [[sources]] in the config file is ignored",
                self.sources_doc.path,
            )
        if not self.nav_doc.exists():
            await asyncio.to_thread(self.nav_doc.save, self.nav_settings, "config file")
        if self._seed_boats:
            for boat in self.boats:
                await asyncio.to_thread(self.library.boats.save, boat, "defaults")
            log.info("default boats written to %s", self.library.boats.dir)
            self._seed_boats = False

    async def stop(self) -> None:
        for p in self._pipelines.values():
            await self._stop_pipeline(p)
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self.rawlog:
            await asyncio.to_thread(self.rawlog.close)
        await self.history.close()
        await self.records.close()
        self.charts.close()
        log.info("runtime stopped")

    def _spawn(self, coro: Any, name: str) -> None:
        self._tasks.append(asyncio.create_task(coro, name=name))

    def _start_pipeline(self, p: Pipeline) -> None:
        if p.source is not None:
            p.task = asyncio.create_task(self._supervise(p), name=f"source:{p.config.name}")

    async def _stop_pipeline(self, p: Pipeline) -> None:
        if p.task is not None:
            p.task.cancel()
            await asyncio.gather(p.task, return_exceptions=True)
            p.task = None

    # --- data path -----------------------------------------------------------

    def _handle_raw(self, msg: RawMessage) -> None:
        pipeline = self._pipelines.get(msg.source)
        if pipeline is None:  # source was just removed
            return
        pipeline.health.on_message(msg.received)
        if self.rawlog and pipeline.config.raw_log:
            try:
                self.rawlog.write(msg)
            except Exception:
                self.rawlog_errors += 1
                log.exception("raw log write failed for %s", msg.source)
        if pipeline.parser is None:
            pipeline.traces.append(Trace(msg.received, msg.data, 0, None))
            return
        try:
            samples = pipeline.parser.parse(msg)
        except Exception as e:
            pipeline.health.parse_errors += 1
            pipeline.health.last_error = f"parse: {e}"
            pipeline.traces.append(Trace(msg.received, msg.data, 0, f"{type(e).__name__}: {e}"))
            log.debug("parse error on %s: %s", msg.source, e)
            return
        pipeline.traces.append(Trace(msg.received, msg.data, len(samples), None))
        for sample in samples:
            if sample.kind == "sonar":  # echo lines: for the sonar window, not channels
                self.bus.publish(TOPIC_SONAR, self.sonar.add(sample))
                continue
            if sample.kind == "ais":  # other vessels: not channels of this boat
                if not self._own_mmsi(sample.fields.get("mmsi")):
                    self.ais.update(dict(sample.fields), msg.received, msg.source)
                continue
            checked = pipeline.checker.apply(apply_limits(sample, pipeline.config.limits))
            pipeline.health.rejected = pipeline.checker.rejected
            pipeline.health.last_rejected = pipeline.checker.last_reason
            if checked is None:
                continue
            self.latest.update(checked)
            self.history.record(checked)
            self.bus.publish(TOPIC_SAMPLE, checked)

    async def _supervise(self, p: Pipeline) -> None:
        assert p.source is not None
        backoff = BACKOFF_MIN
        while True:
            p.health.on_start()
            started = time.monotonic()
            try:
                await p.source.run()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                p.health.on_error(f"{type(e).__name__}: {e}")
                log.error("source %s failed: %s (restart in %.0fs)", p.source.name, e, backoff)
            else:
                p.health.state = SourceState.STOPPED
                log.info("source %s finished", p.source.name)
                return
            if time.monotonic() - started > 60:
                backoff = BACKOFF_MIN  # it ran fine for a while; don't punish it
            await asyncio.sleep(backoff)
            p.health.restarts += 1
            backoff = min(backoff * 2, BACKOFF_MAX)

    async def _flush_loop(self, rawlog: RawLogWriter) -> None:
        while True:
            await asyncio.sleep(self.config.storage.raw_flush_interval)
            try:
                await asyncio.to_thread(rawlog.flush)
            except Exception:
                self.rawlog_errors += 1
                log.exception("raw log flush failed")

    async def _health_loop(self) -> None:
        while True:
            await asyncio.sleep(HEALTH_INTERVAL)
            for h in self.health.values():
                h.tick()
            self.bus.publish(TOPIC_HEALTH, self.health_report())

    async def _history_loop(self) -> None:
        retention = self.config.storage.history_retention_days
        last_prune = 0.0
        while True:
            await asyncio.sleep(HISTORY_FLUSH_INTERVAL)
            try:
                self.history.close_stale_buckets(utc_now())
                await self.history.flush()
                if retention and time.monotonic() - last_prune > HISTORY_PRUNE_INTERVAL:
                    last_prune = time.monotonic()
                    removed = await self.history.prune(utc_now() - timedelta(days=retention))
                    if removed:
                        log.info("pruned %d history points older than %s days", removed, retention)
            except Exception:
                log.exception("history write failed")

    def stale_after(self, channel: str) -> float:
        """Stale time of the source a channel comes from (``source.field``)."""
        health = self.health.get(channel.split(".", 1)[0])
        return health.stale_after if health else DEFAULT_STALE_AFTER

    def data_now(self) -> datetime:
        """The time the values' ages are judged against: the recording's clock in a replay."""
        return self._replay_clock.now() if self._replay_clock else utc_now()

    async def _nav_loop(self) -> None:
        while True:
            await asyncio.sleep(NAV_INTERVAL)
            try:
                await self.update_nav()
            except Exception:
                log.exception("navigation update failed")

    async def update_nav(self) -> dict[str, Any]:
        """Resolve the navigation state once and publish it (and a leg change)."""
        now = self.data_now()
        state = self.nav.update(
            self.latest,
            self.nav_settings,
            self.active_boat,
            now,
            route=self._route,
            leg=self.active.leg,
            stale_after=self.stale_after,
            sources=[c.name for c in self.source_configs()],
        )
        self.nav.prune(self.nav_settings.track_minutes, now)
        state["active"] = {
            "kind": self.active.kind,
            "id": self.active.id,
            "name": self._active_name,
            "reverse": self.active.reverse,
        }
        state["alarms"] = state["alarms"] + AisTargets.alarms(self.ais_state)
        navigation = state.get("navigation")
        if navigation and navigation["leg"] != self.active.leg and not self.replay:
            await self._save_active(self.active.model_copy(update={"leg": navigation["leg"]}))
        self.bus.publish(TOPIC_NAV, state)
        return state

    async def _ais_loop(self) -> None:
        while True:
            await asyncio.sleep(AIS_INTERVAL)
            try:
                self.update_ais()
            except Exception:
                log.exception("AIS update failed")

    def update_ais(self) -> list[dict[str, Any]]:
        """Range, bearing and CPA of the AIS targets from the boat now; published."""
        s = self.nav_settings
        self.ais_state = self.ais.snapshot(
            self.data_now(), self.nav.state.get("boat"), s.ais_cpa_nm, s.ais_tcpa_min
        )
        self.bus.publish(TOPIC_AIS, self.ais_state)
        return self.ais_state

    # --- queries ---------------------------------------------------------------

    def health_report(self) -> dict[str, Any]:
        data_dir = self.config.storage.data_dir
        try:
            disk = shutil.disk_usage(data_dir)
            disk_info: dict[str, Any] = {"free_bytes": disk.free, "total_bytes": disk.total}
        except OSError:
            disk_info = {"free_bytes": None, "total_bytes": None}
        return {
            "server_time": isoformat(utc_now()),
            "started_at": isoformat(self.started_at) if self.started_at else None,
            "version": __version__,
            "mode": "replay" if self.replay else "live",
            "sources": [self.source_summary(p) for p in self._pipelines.values()],
            "disk": disk_info,
            "rawlog_errors": self.rawlog_errors,
            "clients": self.bus.subscriber_count,
        }

    def source_summary(self, p: Pipeline) -> dict[str, Any]:
        return {
            **p.health.to_dict(),
            "enabled": p.config.enabled,
            "color": self.source_color(p.config.name),
            "transport": p.source.status() if p.source else {},
        }

    def source_color(self, name: str) -> str:
        """Explicit colour from the config, else a stable palette colour by position."""
        names = list(self._pipelines)
        p = self._pipelines.get(name)
        if p is not None and p.config.color:
            return p.config.color
        index = names.index(name) if name in names else len(names)
        return SOURCE_PALETTE[index % len(SOURCE_PALETTE)]

    def pipeline(self, name: str) -> Pipeline:
        try:
            return self._pipelines[name]
        except KeyError:
            raise SourceNotFound(name) from None

    def source_configs(self) -> list[SourceConfig]:
        return [p.config for p in self._pipelines.values()]

    def channels_of(self, name: str) -> dict[str, dict[str, Any]]:
        prefix = f"{name}."
        return {k: v for k, v in self.latest.to_dict().items() if k.startswith(prefix)}

    # --- source management -----------------------------------------------------

    def validate_source(self, sc: SourceConfig) -> None:
        """Raise ConfigError if the source can't be built. Starts nothing."""
        self._create_pipeline(sc)

    async def add_source(self, sc: SourceConfig, author: str) -> None:
        async with self._lock:
            self._check_writable()
            if sc.name in self._pipelines:
                raise ConfigError(f"a source named {sc.name!r} already exists")
            p = self._create_pipeline(sc)
            self._pipelines[sc.name] = p
            try:
                await self._save_sources(author)
            except Exception:
                del self._pipelines[sc.name]
                raise
            self._start_pipeline(p)
        log.info("source %s added by %s", sc.name, author)

    async def update_source(self, name: str, sc: SourceConfig, author: str) -> None:
        async with self._lock:
            self._check_writable()
            old = self.pipeline(name)
            if sc.name != name:
                raise ConfigError("sources cannot be renamed (raw logs are stored by name)")
            new = self._create_pipeline(sc)  # validate before touching the running one
            await self._stop_pipeline(old)
            new.traces = old.traces
            self._pipelines[name] = new
            try:
                await self._save_sources(author)
            except Exception:
                self._pipelines[name] = old
                self._start_pipeline(old)
                raise
            self._start_pipeline(new)
        log.info("source %s updated by %s", name, author)

    async def remove_source(self, name: str, author: str) -> None:
        async with self._lock:
            self._check_writable()
            p = self.pipeline(name)
            await self._stop_pipeline(p)
            del self._pipelines[name]
            try:
                await self._save_sources(author)
            except Exception:
                self._pipelines[name] = p
                self._start_pipeline(p)
                raise
        log.info("source %s removed by %s (raw logs are kept)", name, author)

    async def restart_source(self, name: str) -> None:
        async with self._lock:
            old = self.pipeline(name)
            new = self._create_pipeline(old.config)
            await self._stop_pipeline(old)
            new.traces = old.traces
            self._pipelines[name] = new
            self._start_pipeline(new)

    async def _save_sources(self, author: str) -> None:
        await asyncio.to_thread(self.sources_doc.save, self.source_configs(), author)
        self.bus.publish(TOPIC_SETTINGS, {"doc": "sources"})

    def _check_writable(self) -> None:
        if self.replay:
            raise ReadOnlyError("sources cannot be changed in replay mode")

    # --- boats & navigation settings ---------------------------------------------

    def boat_position(self) -> tuple[float, float] | None:
        """The boat's last position (for sources asking for data around it)."""
        b = self.nav.state.get("boat") or {}
        lat, lon = b.get("lat"), b.get("lon")
        return (lat, lon) if lat is not None and lon is not None else None

    def _own_mmsi(self, mmsi: object) -> bool:
        """Our own transponder, as other receivers (internet AIS) report it."""
        boat = self.active_boat
        return bool(boat and boat.mmsi and str(mmsi) == boat.mmsi.lstrip("0"))

    @property
    def active_boat(self) -> BoatSetup | None:
        return next((b for b in self.boats if b.id == self.nav_settings.active_boat), None)

    def boat(self, boat_id: str) -> BoatSetup:
        found = next((b for b in self.boats if b.id == boat_id), None)
        if found is None:
            raise SetupNotFound(f"boat setup {boat_id!r}")
        return found

    async def save_boat(self, boat: BoatSetup, author: str, *, new: bool) -> None:
        async with self._lock:
            exists = any(b.id == boat.id for b in self.boats)
            if new and exists:
                raise ConfigError(f"a boat with id {boat.id!r} already exists")
            if not new and not exists:
                raise SetupNotFound(f"boat setup {boat.id!r}")
            await asyncio.to_thread(self.library.boats.save, boat, author)
            self.boats = (
                [boat if b.id == boat.id else b for b in self.boats]
                if exists
                else [*self.boats, boat]
            )
        self.bus.publish(TOPIC_SETTINGS, {"doc": "boats"})

    async def delete_boat(self, boat_id: str, author: str) -> None:
        async with self._lock:
            self.boat(boat_id)
            if boat_id == self.nav_settings.active_boat:
                raise ConfigError(f"the boat in use ({boat_id!r}) can't be removed")
            await asyncio.to_thread(self.library.boats.delete, boat_id, self.library.trash)
            self.boats = [b for b in self.boats if b.id != boat_id]
        log.info("boat %s removed by %s (moved to %s)", boat_id, author, self.library.trash)
        self.bus.publish(TOPIC_SETTINGS, {"doc": "boats"})

    async def reload_library(self) -> None:
        """Read the library folder again (after a git pull or files copied in)."""
        boats = await asyncio.to_thread(self.library.boats.load)
        if not boats:
            raise ConfigError(f"no readable boat setup in {self.library.boats.dir}")
        async with self._lock:
            self.boats = boats
            if self.active_boat is None:
                self.nav_settings = self.nav_settings.model_copy(
                    update={"active_boat": boats[0].id}
                )
                await asyncio.to_thread(self.nav_doc.save, self.nav_settings, self.author)
        self.bus.publish(TOPIC_SETTINGS, {"doc": "boats"})
        self.bus.publish(TOPIC_SETTINGS, {"doc": "nav"})

    async def set_nav_settings(self, settings: NavSettings, author: str) -> None:
        if settings.active_boat not in {b.id for b in self.boats}:
            raise ConfigError(f"unknown boat {settings.active_boat!r}")
        await asyncio.to_thread(self.nav_doc.save, settings, author)
        self.nav_settings = settings
        self.bus.publish(TOPIC_SETTINGS, {"doc": "nav"})

    # --- waypoints, routes and what is active -------------------------------------

    def record_changed(self, rec: Record) -> Record:
        """Tell every client (map, route list) that a record changed."""
        self.bus.publish(TOPIC_RECORD, {"kind": rec.kind, "id": rec.id, "void": rec.void})
        if self.active.id == rec.id:
            self._spawn(self._load_active(), "active-route")
        return rec

    async def _load_active(self) -> None:
        """The points of the active route or waypoint (None: nothing / it is gone)."""
        a = self.active
        self._route = None
        self._active_name = None
        if a.kind == "position" and a.lat is not None and a.lon is not None:
            self._active_name = a.name or "position"
            self._route = [
                self._start_point(),
                RoutePoint(name=self._active_name, lat=a.lat, lon=a.lon),
            ]
            return
        if a.kind is None or a.id is None:
            return
        try:
            rec = await self.records.get(a.id)
        except RecordNotFound:
            rec = None
        if rec is None or rec.void or rec.kind != a.kind:
            log.info("the active %s is gone: navigation stopped", a.kind)
            await self._save_active(ActiveNav())
            return
        if a.kind == "route":
            route = Route.model_validate(rec.data)
            self._active_name = route.name
            self._route = list(reversed(route.points)) if a.reverse else route.points
        else:
            wp = Waypoint.model_validate(rec.data)
            self._active_name = wp.name
            start = self._start_point()
            self._route = [start, RoutePoint(name=wp.name, lat=wp.lat, lon=wp.lon)]

    def _start_point(self) -> RoutePoint:
        """Where a "go to" starts: the boat's position now (else the waypoint itself)."""
        boat = self.nav.state.get("boat") or {}
        lat, lon = boat.get("lat"), boat.get("lon")
        if lat is None or lon is None:
            return RoutePoint(name="start", lat=0.0, lon=0.0)
        return RoutePoint(name="start", lat=lat, lon=lon)

    async def _save_active(self, active: ActiveNav) -> None:
        await asyncio.to_thread(self.active_doc.save, active, self.author)
        self.active = active
        self.bus.publish(TOPIC_SETTINGS, {"doc": "active"})

    async def activate(
        self,
        kind: str | None,
        record_id: str | None,
        leg: int = 1,
        reverse: bool = False,
        point: tuple[float, float, str] | None = None,
    ) -> ActiveNav:
        """Navigate along a route (from ``leg``), to a waypoint, to a position (kind
        "position", ``point`` = lat, lon, name) or stop (kind None)."""
        if self.replay:
            raise ReadOnlyError("navigation cannot be changed in replay mode")
        if kind is None:
            active = ActiveNav()
        elif kind == "position":
            if point is None:
                raise ConfigError("a go-to position needs lat and lon")
            if self.nav.state.get("boat", {}).get("lat") is None:
                raise ConfigError("no current position: a go-to starts at the boat")
            lat, lon, name = point
            active = ActiveNav(
                kind="position",
                lat=lat,
                lon=lon,
                name=name or "position",
                started=isoformat(utc_now()),
            )
        else:
            try:
                rec = await self.records.get(record_id or "")
            except RecordNotFound:
                raise SetupNotFound(f"{kind} {record_id!r}") from None
            if rec.kind != kind or rec.void:
                raise SetupNotFound(f"{kind} {record_id!r}")
            if kind == "waypoint" and self.nav.state.get("boat", {}).get("lat") is None:
                raise ConfigError("no current position: a go-to starts at the boat")
            if kind == "route":
                n = len(rec.data.get("points", []))
                if not 1 <= leg < n:
                    raise ConfigError(f"leg {leg}: the route has {n - 1} legs")
            active = ActiveNav.model_validate(
                {
                    "kind": kind,
                    "id": record_id,
                    "leg": leg if kind == "route" else 1,
                    "reverse": reverse and kind == "route",
                    "started": isoformat(utc_now()),
                }
            )
        await self._save_active(active)
        await self._load_active()
        await self.update_nav()
        return self.active
