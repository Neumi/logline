"""The setup library: boat setups as one TOML file each.

::

    <library>/boats/sailboat.toml

The folder is meant to be shared between installations and kept in git: files can be
written by hand, copied in, pulled, or imported and exported in the UI. The id is the
file name. Saving from the UI rewrites the whole file (comments are not kept); writes
are atomic. A deleted setup is moved to ``<trash>`` rather than removed.
"""

import json
import logging
import os
import re
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from logline.core.boats import BoatSetup
from logline.core.clock import isoformat, utc_now

log = logging.getLogger(__name__)

_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


# --- TOML writing (tomllib only reads) -------------------------------------------


def _key(k: str) -> str:
    return k if _BARE_KEY.match(k) else json.dumps(k, ensure_ascii=False)


def _value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int | float):
        return json.dumps(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)  # JSON escapes are valid TOML escapes
    if isinstance(v, list | tuple):
        return "[" + ", ".join(_value(x) for x in v if x is not None) + "]"
    if isinstance(v, dict):
        items = [f"{_key(k)} = {_value(x)}" for k, x in v.items() if x is not None]
        return "{ " + ", ".join(items) + " }" if items else "{}"
    raise TypeError(f"cannot write {type(v).__name__} as TOML")


def _is_table_array(v: Any) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(x, dict) for x in v)


def _table(out: list[str], path: list[str], d: dict[str, Any]) -> None:
    for k, v in d.items():
        if v is None or isinstance(v, dict) or _is_table_array(v):
            continue
        out.append(f"{_key(k)} = {_value(v)}")
    for k, v in d.items():
        if isinstance(v, dict):
            out += ["", f"[{'.'.join(_key(p) for p in [*path, k])}]"]
            _table(out, [*path, k], v)
    for k, v in d.items():
        if _is_table_array(v):
            for item in v:
                out += ["", f"[[{'.'.join(_key(p) for p in [*path, k])}]]"]
                _table(out, [*path, k], item)


def dump_toml(data: dict[str, Any]) -> str:
    """``data`` (JSON types) as TOML. None values are left out: models read from these
    files must default every optional field to None."""
    out: list[str] = []
    _table(out, [], data)
    return "\n".join(out).lstrip("\n") + "\n"


def to_toml(item: BaseModel, title: str, author: str = "") -> str:
    head = [
        f"# Logline {title}: {getattr(item, 'name', '')}",
        f"# Saved {isoformat(utc_now())}" + (f" by {author}" if author else "") + ".",
        "# Edit by hand, share, or keep in git; the id is the file name.",
        "",
    ]
    data = item.model_dump(mode="json", exclude_none=True)
    data.pop("id", None)
    return "\n".join(head) + dump_toml(data)


def from_toml[M: BaseModel](model: type[M], text: str, item_id: str) -> M:
    """Raises ValueError (bad TOML) or ValidationError."""
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"invalid TOML: {e}") from None
    raw.setdefault("id", item_id)
    return model.model_validate(raw)


# --- the folder --------------------------------------------------------------------


@dataclass
class Collection[M: BaseModel]:
    model: type[M]
    dir: Path
    title: str  # "boat setup"
    problems: dict[str, str] = field(default_factory=dict)  # file name → why it was skipped

    def path(self, item_id: str) -> Path:
        return self.dir / f"{item_id}.toml"

    def exists(self) -> bool:
        return self.dir.is_dir() and any(self.dir.glob("*.toml"))

    def load(self) -> list[M]:
        """Every readable file, by id; unreadable ones are skipped and listed in
        ``problems``."""
        self.problems = {}
        items: list[M] = []
        if not self.dir.is_dir():
            return items
        for p in sorted(self.dir.glob("*.toml")):
            try:
                item = from_toml(self.model, p.read_text("utf-8"), p.stem)
            except (OSError, ValueError, ValidationError) as e:
                self.problems[p.name] = str(e)
                log.warning("library: skipped %s: %s", p, e)
                continue
            if getattr(item, "id", None) != p.stem:
                self.problems[p.name] = f"id {getattr(item, 'id', None)!r} is not the file name"
                continue
            items.append(item)
        return items

    def save(self, item: M, author: str) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        target = self.path(str(getattr(item, "id")))  # noqa: B009 (a model with an id)
        tmp = target.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            f.write(to_toml(item, self.title, author))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
        self.problems.pop(target.name, None)

    def delete(self, item_id: str, trash: Path) -> None:
        p = self.path(item_id)
        if not p.exists():
            return
        trash.mkdir(parents=True, exist_ok=True)
        stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
        shutil.move(p, trash / f"{self.dir.name}-{item_id}.{stamp}.toml")


class Library:
    def __init__(self, root: Path, trash: Path) -> None:
        self.root = root
        self.trash = trash
        self.boats = Collection(BoatSetup, root / "boats", "boat setup")

    def problems(self) -> dict[str, str]:
        return {f"boats/{k}": v for k, v in self.boats.problems.items()}
