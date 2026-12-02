"""Settings managed from the UI (sources, navigation, the active route), stored as JSON files.

Each document is one human-readable file in ``<data_dir>/settings/`` so it can be
inspected, diffed and fixed by hand::

    {"modified": "...Z", "modified_by": "jan", "data": ...}

Writes are atomic (temp file + fsync + rename): a crash leaves either the old or
the new version, never a half-written file. Every save first copies the previous
version to ``settings/history/`` so any change can be rolled back.
"""

import json
import os
import shutil
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from logline.config import ConfigError
from logline.core.clock import isoformat, utc_now

HISTORY_KEEP = 200


class JsonDocument[T]:
    def __init__(self, path: Path, adapter: TypeAdapter[T]) -> None:
        self.path = path
        self.adapter = adapter

    @property
    def history_dir(self) -> Path:
        return self.path.parent / "history"

    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> T:
        try:
            raw = json.loads(self.path.read_text("utf-8"))
            return self.adapter.validate_python(raw["data"])
        except (OSError, ValueError, KeyError, TypeError, ValidationError) as e:
            raise ConfigError(
                f"{self.path}: cannot load settings ({e}). Fix the file or restore a copy "
                f"from {self.history_dir}"
            ) from None

    def save(self, value: T, author: str) -> None:
        payload = {
            "modified": isoformat(utc_now()),
            "modified_by": author,
            "data": self.adapter.dump_python(value, mode="json", exclude_defaults=False),
        }
        text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self._archive()
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def _archive(self) -> None:
        self.history_dir.mkdir(exist_ok=True)
        stamp = utc_now().strftime("%Y%m%dT%H%M%S%fZ")
        shutil.copy2(self.path, self.history_dir / f"{self.path.stem}.{stamp}.json")
        old = sorted(self.history_dir.glob(f"{self.path.stem}.*.json"))
        for p in old[:-HISTORY_KEEP]:
            p.unlink(missing_ok=True)
