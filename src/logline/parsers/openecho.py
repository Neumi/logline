"""Open Echo sonar packets (core/openecho.py): the depth, and the echoes for the sonar window.

* **Depth**: from the bottom the shield finds in each ping (its depth mode: threshold or
  strongest echo), converted with the speed of sound, as ``depth_below_transducer`` in m:
  the same channel an echo sounder sends over NMEA 0183 (DPT/DBT), so the boat's depth,
  the depth under the keel and the shallow alarm work with it. The median of the last
  pings, a few times a second (a sonar pings 10-30 times a second).
* **Echoes**: each ping's signal, thinned to at most ``MAX_BINS`` values (the strongest of
  neighbouring samples, so small targets stay) and to ``sonar_rate_hz`` lines a second
  (the strongest of the pings in between), as ``sonar`` samples: not channels, they go to
  the sonar window (core/sonar.py, /ws/sonar).
* **Settings** of the shield: ``sonar_frequency`` (kHz), ``sonar_range`` (m), …
"""

import base64
import statistics
from collections import deque
from datetime import datetime

from pydantic import Field

from logline.core import openecho as oe
from logline.core.model import FieldValue, RawMessage, Sample
from logline.parsers.base import ParseError, Parser, ParserOptions

MAX_BINS = 1000  # echo values per line for the sonar window


class OpenEchoOptions(ParserOptions):
    sound_speed: float = Field(
        default=1500.0, ge=1300, le=1700,
        description="speed of sound in the water, m/s: about 1500 in the sea, 1440-1480 in"
        " cold or fresh water (the Baltic: 1440-1480)",
    )  # fmt: skip
    smoothing: int = Field(
        default=5, ge=1, le=50, description="depth: the median of this many pings"
    )
    depth_rate_hz: float = Field(default=2.0, gt=0, le=10, description="depth values a second")
    sonar_rate_hz: float = Field(
        default=10.0, gt=0, le=50, description="lines a second for the sonar window"
    )


def thin(samples: bytes, bins: int = MAX_BINS) -> tuple[bytes, int]:
    """At most ``bins`` values: the strongest of each ``k`` neighbouring samples; (values, k)."""
    k = -(-len(samples) // bins)
    if k <= 1:
        return bytes(samples), 1
    return bytes(max(samples[i : i + k]) for i in range(0, len(samples), k)), k


class OpenEchoParser(Parser):
    """Open Echo sonar (TUSS4470 shield, binary packets from the openecho source): depth
    as ``depth_below_transducer`` and the echoes for the sonar window."""

    name = "openecho"
    Options = OpenEchoOptions
    options: OpenEchoOptions

    def __init__(self, source: str, options: ParserOptions) -> None:
        super().__init__(source, options)
        self.settings: dict[str, int] | None = None
        self.depths: deque[float] = deque(maxlen=self.options.smoothing)
        self.last_depth: datetime | None = None
        self.last_line: datetime | None = None
        self.pending: bytearray | None = None  # strongest values since the last line
        self.last_seq: int | None = None
        self.lost = 0  # pings missing in the sequence

    def parse(self, msg: RawMessage) -> list[Sample]:
        try:
            kind, payload = oe.unpack(msg.data)
        except ValueError as e:
            raise ParseError(str(e)) from None
        if kind == oe.PKT_ECHO:
            echo = oe.decode_echo(payload)
            return self._echo(echo, msg) if echo else []
        if kind == oe.PKT_SETTINGS:
            return self._settings(payload, msg)
        return []  # text messages, register read-backs

    def _settings(self, payload: bytes, msg: RawMessage) -> list[Sample]:
        s = oe.decode_settings(payload)
        if s is None:
            raise ParseError(f"unexpected settings size {len(payload)}: firmware too new?")
        self.settings = s
        mps = oe.sample_period(s["adc_prescaler"] or 16) * self.options.sound_speed / 2
        fields: dict[str, FieldValue] = {
            "sonar_frequency": round(s["drive_freq"] / 1000, 2),
            "sonar_range": round(s["num_samples"] * mps, 2),
            "sonar_pinging": bool(s["streaming"]),
            "sonar_ping_interval": s["ping_interval"],
        }
        units = {"sonar_frequency": "kHz", "sonar_range": "m", "sonar_ping_interval": "ms"}
        return [Sample(self.source, "sonar_settings", msg.received, fields, units=units)]

    def _echo(self, e: oe.Echo, msg: RawMessage) -> list[Sample]:
        if self.last_seq is not None:
            gap = (e.seq - self.last_seq) & 0xFFFF
            if 1 < gap < 1000:
                self.lost += gap - 1
        self.last_seq = e.seq
        t = msg.received
        mps = e.sample_time * self.options.sound_speed / 2  # metres per sample
        out = []
        if e.depth_index is not None:
            self.depths.append(e.depth_index * mps)
        if self.depths and _due(self.last_depth, t, self.options.depth_rate_hz):
            self.last_depth = t
            depth = round(statistics.median(self.depths), 2)
            self.depths.clear()
            out.append(
                Sample(
                    self.source,
                    "depth",
                    t,
                    {"depth_below_transducer": depth},
                    units={"depth_below_transducer": "m"},
                )
            )
        values, k = thin(e.samples)
        if self.pending is None or len(self.pending) != len(values):
            self.pending = bytearray(values)
        else:
            p = self.pending
            for i, v in enumerate(values):
                if v > p[i]:
                    p[i] = v
        if _due(self.last_line, t, self.options.sonar_rate_hz):
            self.last_line = t
            fields: dict[str, FieldValue] = {
                "data": base64.b64encode(self.pending).decode("ascii"),
                "bin_m": mps * k,  # metres per value
                "depth": None if e.depth_index is None else round(e.depth_index * mps, 2),
                "frequency": self.settings["drive_freq"] if self.settings else None,
                "seq": e.seq,
                "lost": self.lost,
            }
            self.pending = None
            out.append(Sample(self.source, "sonar", t, fields))
        return out


def _due(last: datetime | None, now: datetime, rate_hz: float) -> bool:
    """The next value is due: 1/rate seconds since the last (or the clock went back)."""
    if last is None:
        return True
    dt = (now - last).total_seconds()
    return dt >= 1 / rate_hz * 0.95 or dt < 0
