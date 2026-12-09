"""Plugin registry.

Built-in plugins are registered here; third-party packages add their own through the
``logline.sources`` / ``logline.parsers`` / ``logline.charts`` entry point groups. A
broken third-party plugin is logged and skipped, never fatal.
"""

import logging
from importlib.metadata import entry_points
from typing import Self

from pydantic import ValidationError

from logline.config import ConfigError, SourceConfig
from logline.core.chartlayers import BUILTIN_PROVIDERS, ChartProvider
from logline.parsers.aisstream import AisStreamParser
from logline.parsers.base import Parser
from logline.parsers.gpsd import GpsdParser
from logline.parsers.jsonlines import JsonLinesParser
from logline.parsers.nmea import NmeaParser
from logline.parsers.openecho import OpenEchoParser
from logline.parsers.signalk import SignalKParser
from logline.sources.aisstream import AisStreamSource
from logline.sources.base import EmitFn, Source
from logline.sources.gpsd import GpsdSource
from logline.sources.openecho import OpenEchoSource
from logline.sources.serial import SerialSource
from logline.sources.signalk import SignalKSource
from logline.sources.simulator import SIM_DEVICES
from logline.sources.tcp import TcpClientSource
from logline.sources.udp import UdpSource

log = logging.getLogger(__name__)

SOURCE_GROUP = "logline.sources"
PARSER_GROUP = "logline.parsers"
CHART_GROUP = "logline.charts"

BUILTIN_SOURCES: list[type[Source]] = [
    UdpSource,
    TcpClientSource,
    SerialSource,
    SignalKSource,
    GpsdSource,
    AisStreamSource,
    OpenEchoSource,
    *SIM_DEVICES,  # simulated devices on board, in this order
]
BUILTIN_PARSERS: list[type[Parser]] = [
    NmeaParser,
    SignalKParser,
    GpsdParser,
    AisStreamParser,
    OpenEchoParser,
    JsonLinesParser,
]


class Registry:
    def __init__(self) -> None:
        self.sources: dict[str, type[Source]] = {}
        self.parsers: dict[str, type[Parser]] = {}
        self.charts: dict[str, type[ChartProvider]] = {}

    @classmethod
    def default(cls, *, load_entry_points: bool = True) -> Self:
        reg = cls()
        for s in BUILTIN_SOURCES:
            reg.sources[s.kind] = s
        for p in BUILTIN_PARSERS:
            reg.parsers[p.name] = p
        for c in BUILTIN_PROVIDERS:
            reg.charts[c.format] = c
        if load_entry_points:
            reg._load_group(SOURCE_GROUP, reg.sources)
            reg._load_group(PARSER_GROUP, reg.parsers)
            reg._load_group(CHART_GROUP, reg.charts)
        return reg

    @staticmethod
    def _load_group[T](group: str, target: dict[str, T]) -> None:
        for ep in entry_points(group=group):
            try:
                target[ep.name] = ep.load()
            except Exception:
                log.exception("failed to load plugin %s from %s", ep.name, ep.value)

    def create_source(self, cfg: SourceConfig, emit: EmitFn) -> Source:
        cls = _lookup(self.sources, cfg.kind, f"source {cfg.name!r}: unknown kind")
        try:
            options = cls.Options.model_validate(cfg.options)
        except ValidationError as e:
            raise ConfigError(f"source {cfg.name!r} options: {e}") from None
        return cls(cfg.name, options, emit)

    def create_parser(self, cfg: SourceConfig) -> Parser | None:
        if cfg.parser is None:
            return None
        cls = _lookup(self.parsers, cfg.parser, f"source {cfg.name!r}: unknown parser")
        try:
            options = cls.Options.model_validate(cfg.parser_options)
        except ValidationError as e:
            raise ConfigError(f"source {cfg.name!r} parser_options: {e}") from None
        return cls(cfg.name, options)


def _lookup[T](table: dict[str, T], key: str, what: str) -> T:
    try:
        return table[key]
    except KeyError:
        available = ", ".join(sorted(table)) or "none"
        raise ConfigError(f"{what} {key!r} (available: {available})") from None
