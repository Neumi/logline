"""Configuration: TOML files validated by pydantic at startup.

Plugin-specific ``options`` / ``parser_options`` are validated by the plugin's own
``Options`` model when the runtime is built (see :mod:`logline.plugins`).

The config file only seeds a fresh data folder: after the first start, data sources and
navigation settings are managed in ``<data_dir>/settings/`` and boats in the library.
"""

import json
import re
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from logline.core.boats import NavSettings
from logline.core.quality import ValueCheck

NAME_PATTERN = r"^[a-z][a-z0-9_-]{0,31}$"


class ConfigError(Exception):
    """Invalid or unreadable configuration; message is meant for the skipper."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServerConfig(_Strict):
    host: str = "127.0.0.1"
    port: int = Field(default=5051, ge=1, le=65535)


class StorageConfig(_Strict):
    data_dir: Path = Path("data")
    raw_flush_interval: float = Field(default=1.0, gt=0, le=10)
    # Channel history for the charts (derived data; raw logs are kept regardless).
    history_resolution_s: float = Field(default=1.0, ge=0.1, le=60)
    history_retention_days: float | None = Field(default=365.0, gt=0)


class LibraryConfig(_Strict):
    # Boat setups, one TOML file each (storage/library.py): share them, keep them in git.
    # Default: <data_dir>/library. Relative: to the config file.
    dir: Path | None = None


class UserConfig(_Strict):
    """Logline has a single local user: the name recorded with every change."""

    name: str = Field(default="skipper", min_length=1, max_length=100)


class SourceConfig(_Strict):
    name: str = Field(pattern=NAME_PATTERN)
    kind: str
    # Colour used for this source throughout the UI; automatic if not set.
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    parser: str | None = None
    enabled: bool = True
    stale_after: float = Field(default=5.0, gt=0)
    # keep every message on disk (raw log, for replays); off for a sonar's echoes: about
    # 100 MB an hour
    raw_log: bool = True
    options: dict[str, Any] = Field(default_factory=dict)
    parser_options: dict[str, Any] = Field(default_factory=dict)
    limits: dict[str, tuple[float, float]] = Field(default_factory=dict)
    checks: list[ValueCheck] = Field(default_factory=list)  # core/quality.py


class AppConfig(_Strict):
    server: ServerConfig = Field(default_factory=ServerConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    library: LibraryConfig = Field(default_factory=LibraryConfig)
    user: UserConfig = Field(default_factory=UserConfig)
    # The boat to use on the first start (a file name in the library); afterwards it is
    # chosen in Settings → Boat.
    boat: str | None = None
    # Initial values only, see the module docstring.
    sources: list[SourceConfig] = Field(default_factory=list)
    nav: NavSettings = Field(default_factory=NavSettings)

    @field_validator("sources")
    @classmethod
    def _unique_names(cls, v: list[SourceConfig]) -> list[SourceConfig]:
        seen: set[str] = set()
        for s in v:
            if s.name in seen:
                raise ValueError(f"duplicate source name {s.name!r}")
            seen.add(s.name)
        return v


def load_config(path: Path) -> AppConfig:
    try:
        with path.open("rb") as f:
            raw = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: invalid TOML: {e}") from None
    try:
        config = AppConfig.model_validate(raw)
    except ValidationError as e:
        raise ConfigError(f"{path}: {e}") from None
    # ~ is the user's home; relative paths are relative to the config file, not the
    # working directory.
    config.storage.data_dir = config.storage.data_dir.expanduser()
    if not config.storage.data_dir.is_absolute():
        config.storage.data_dir = (path.parent / config.storage.data_dir).resolve()
    if config.library.dir is not None:
        config.library.dir = config.library.dir.expanduser()
        if not config.library.dir.is_absolute():
            config.library.dir = (path.parent / config.library.dir).resolve()
    return config


# --- TOML export (sources edited in the UI → a config file under version control) ---

_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


def _toml_key(k: str) -> str:
    return k if _BARE_KEY.match(k) else json.dumps(k)


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int | float):
        return json.dumps(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)  # JSON escapes are valid TOML escapes
    if isinstance(v, list | tuple):
        return "[" + ", ".join(_toml_value(x) for x in v if x is not None) + "]"
    if isinstance(v, dict):
        items = [f"{_toml_key(k)} = {_toml_value(x)}" for k, x in v.items() if x is not None]
        return "{ " + ", ".join(items) + " }" if items else "{}"
    raise TypeError(f"cannot write {type(v).__name__} as TOML")


def dump_sources_toml(sources: list[SourceConfig]) -> str:
    out: list[str] = []
    for s in sources:
        out.append("[[sources]]")
        for key, value in s.model_dump(mode="json", exclude_defaults=True).items():
            if value is not None:
                out.append(f"{_toml_key(key)} = {_toml_value(value)}")
        out.append("")
    return "\n".join(out)
