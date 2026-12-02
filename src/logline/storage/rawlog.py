"""Append-only raw logs (DA-09, LG-01, NF-50).

Layout: ``<root>/<source>/<source>_<YYYYmmddTHH>.jsonl`` — one file per source per
UTC hour. One JSON object per line::

    {"t": "2026-10-30T12:00:00.123456Z", "d": "$GPHDT,123.4,T*3C"}
    {"t": "...", "b64": "AAEC..."}            # when the bytes are not valid UTF-8

Writes go to a buffer; :meth:`RawLogWriter.flush` (called every second by the
runtime) pushes them to disk with fsync, bounding loss on power failure (LG-04).
"""

import base64
import json
import logging
import os
import threading
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from logline.core.clock import isoformat, parse_iso
from logline.core.model import RawMessage

log = logging.getLogger(__name__)


def encode_line(msg: RawMessage) -> bytes:
    rec = {"t": isoformat(msg.received)}
    try:
        rec["d"] = msg.data.decode("utf-8")
    except UnicodeDecodeError:
        rec["b64"] = base64.b64encode(msg.data).decode("ascii")
    return (json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def decode_line(source: str, line: bytes) -> RawMessage:
    rec = json.loads(line)
    data = rec["d"].encode("utf-8") if "d" in rec else base64.b64decode(rec["b64"])
    return RawMessage(source, parse_iso(rec["t"]), data)


class RawLogWriter:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._files: dict[str, tuple[str, BinaryIO]] = {}
        # Writes happen on the event loop, flush/fsync in a worker thread.
        self._lock = threading.Lock()

    def write(self, msg: RawMessage) -> None:
        line = encode_line(msg)
        hour = msg.received.strftime("%Y%m%dT%H")
        with self._lock:
            entry = self._files.get(msg.source)
            if entry is None or entry[0] != hour:
                if entry is not None:
                    _close(entry[1])
                f = self._open(msg.source, hour)
                self._files[msg.source] = (hour, f)
            else:
                f = entry[1]
            f.write(line)

    def _open(self, source: str, hour: str) -> BinaryIO:
        directory = self.root / source
        directory.mkdir(parents=True, exist_ok=True)
        return (directory / f"{source}_{hour}.jsonl").open("ab")

    def flush(self) -> None:
        with self._lock:
            for _, f in self._files.values():
                f.flush()
                os.fsync(f.fileno())

    def close(self) -> None:
        with self._lock:
            for _, f in self._files.values():
                _close(f)
            self._files.clear()


def _close(f: BinaryIO) -> None:
    f.flush()
    os.fsync(f.fileno())
    f.close()


def raw_files(root: Path, source: str) -> list[Path]:
    return sorted((root / source).glob(f"{source}_*.jsonl"))


def iter_raw(root: Path, source: str) -> Iterator[RawMessage]:
    """Yield all recorded messages of a source in file order.

    Undecodable lines (e.g. a line truncated by power loss) are logged and skipped.
    """
    for path in raw_files(root, source):
        with path.open("rb") as f:
            for lineno, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    yield decode_line(source, line)
                except (ValueError, KeyError) as e:
                    log.warning("%s:%d: skipping bad raw line: %s", path, lineno, e)


def first_timestamp(root: Path, source: str) -> datetime | None:
    return next((m.received for m in iter_raw(root, source)), None)
