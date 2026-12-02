"""Versioned records in one SQLite file (``<data_dir>/records.sqlite``): waypoints,
routes, map drawings and saved tracks.

Records are never deleted: every change bumps ``revision`` and appends the full new
state to ``record_revisions`` (so any edit, e.g. of a route, can be undone), deletion
is ``void`` with a reason. The body is JSON (``data``), validated by the API layer's
models (core/route.py, core/mapdata.py), so new record kinds need no schema change.
"""

import asyncio
import json
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from logline.core.clock import isoformat, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    data        TEXT NOT NULL,
    void        INTEGER NOT NULL DEFAULT 0,
    void_reason TEXT,
    revision    INTEGER NOT NULL,
    created     TEXT NOT NULL,
    created_by  TEXT NOT NULL,
    modified    TEXT NOT NULL,
    modified_by TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS records_kind ON records(kind);
CREATE TABLE IF NOT EXISTS record_revisions (
    record_id   TEXT NOT NULL REFERENCES records(id),
    revision    INTEGER NOT NULL,
    modified    TEXT NOT NULL,
    modified_by TEXT NOT NULL,
    state       TEXT NOT NULL,
    PRIMARY KEY (record_id, revision)
);
"""


class Record(BaseModel):
    id: str
    kind: str
    data: dict[str, Any]
    void: bool = False
    void_reason: str | None = None
    revision: int
    created: str
    created_by: str
    modified: str
    modified_by: str


class RecordNotFound(KeyError):
    pass


class RecordStore:
    """One connection, one lock: one writer at a time (from worker threads)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.Lock()

    async def open(self) -> None:
        await asyncio.to_thread(self._open)

    def _open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.executescript(SCHEMA)
        self._conn = conn

    async def close(self) -> None:
        if self._conn is not None:
            with self._lock:
                self._conn.close()
                self._conn = None

    # --- public async API --------------------------------------------------

    async def create(self, kind: str, data: dict[str, Any], author: str) -> Record:
        return await asyncio.to_thread(self._create, kind, data, author)

    async def update(self, record_id: str, author: str, data: dict[str, Any]) -> Record:
        """New revision with ``data`` (the whole body)."""
        return await asyncio.to_thread(self._modify, record_id, author, {"data": data})

    async def void(self, record_id: str, author: str, reason: str) -> Record:
        return await asyncio.to_thread(
            self._modify, record_id, author, {"void": True, "void_reason": reason}
        )

    async def restore(self, record_id: str, revision: int, author: str) -> Record:
        """A new revision equal to an older one (undo)."""
        old = next((r for r in await self.revisions(record_id) if r.revision == revision), None)
        if old is None:
            raise RecordNotFound(f"{record_id} revision {revision}")
        return await asyncio.to_thread(
            self._modify,
            record_id,
            author,
            {"data": old.data, "void": old.void, "void_reason": None},
        )

    async def get(self, record_id: str) -> Record:
        return await asyncio.to_thread(self._get, record_id)

    async def query(self, kind: str, include_void: bool = False) -> list[Record]:
        """Records of a kind, oldest first."""
        return await asyncio.to_thread(self._list, kind, include_void)

    async def revisions(self, record_id: str) -> list[Record]:
        return await asyncio.to_thread(self._revisions, record_id)

    # --- implementation (worker threads) ------------------------------------

    def _run(self, fn: Any) -> Any:
        with self._lock:
            if self._conn is None:
                raise RuntimeError("record store is not open")
            return fn(self._conn)

    def _create(self, kind: str, data: dict[str, Any], author: str) -> Record:
        now = isoformat(utc_now())
        rec = Record(
            id=str(uuid.uuid4()),
            kind=kind,
            data=data,
            revision=1,
            created=now,
            created_by=author,
            modified=now,
            modified_by=author,
        )

        def write(db: sqlite3.Connection) -> None:
            with _Tx(db):
                db.execute(
                    "INSERT INTO records (id, kind, data, void, void_reason, revision,"
                    " created, created_by, modified, modified_by)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    _to_row(rec),
                )
                _add_revision(db, rec)

        self._run(write)
        return rec

    def _modify(self, record_id: str, author: str, changes: dict[str, Any]) -> Record:
        def write(db: sqlite3.Connection) -> Record:
            with _Tx(db):
                current = _get(db, record_id)
                rec = current.model_copy(
                    update={
                        **changes,
                        "revision": current.revision + 1,
                        "modified": isoformat(utc_now()),
                        "modified_by": author,
                    }
                )
                db.execute(
                    "UPDATE records SET kind=?, data=?, void=?, void_reason=?,"
                    " revision=?, created=?, created_by=?, modified=?, modified_by=?"
                    " WHERE id=?",
                    (*_to_row(rec)[1:], rec.id),
                )
                _add_revision(db, rec)
                return rec

        result: Record = self._run(write)
        return result

    def _get(self, record_id: str) -> Record:
        result: Record = self._run(lambda db: _get(db, record_id))
        return result

    def _list(self, kind: str, include_void: bool) -> list[Record]:
        sql = "SELECT * FROM records WHERE kind = ?"
        args: list[Any] = [kind]
        if not include_void:
            sql += " AND void = 0"
        sql += " ORDER BY created"
        rows = self._run(lambda db: db.execute(sql, args).fetchall())
        return [_from_row(r) for r in rows]

    def _revisions(self, record_id: str) -> list[Record]:
        rows = self._run(
            lambda db: db.execute(
                "SELECT state FROM record_revisions WHERE record_id=? ORDER BY revision",
                (record_id,),
            ).fetchall()
        )
        if not rows:
            raise RecordNotFound(record_id)
        return [Record.model_validate_json(r["state"]) for r in rows]


class _Tx:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def __enter__(self) -> None:
        self.conn.execute("BEGIN IMMEDIATE")

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.conn.execute("COMMIT" if exc_type is None else "ROLLBACK")


def _get(db: sqlite3.Connection, record_id: str) -> Record:
    row = db.execute("SELECT * FROM records WHERE id=?", (record_id,)).fetchone()
    if row is None:
        raise RecordNotFound(record_id)
    return _from_row(row)


def _add_revision(db: sqlite3.Connection, rec: Record) -> None:
    db.execute(
        "INSERT INTO record_revisions (record_id, revision, modified, modified_by, state)"
        " VALUES (?, ?, ?, ?, ?)",
        (rec.id, rec.revision, rec.modified, rec.modified_by, rec.model_dump_json()),
    )


def _to_row(r: Record) -> tuple[Any, ...]:
    return (
        r.id,
        r.kind,
        json.dumps(r.data, ensure_ascii=False),
        int(r.void),
        r.void_reason,
        r.revision,
        r.created,
        r.created_by,
        r.modified,
        r.modified_by,
    )


def _from_row(r: sqlite3.Row) -> Record:
    return Record(
        id=r["id"],
        kind=r["kind"],
        data=json.loads(r["data"]),
        void=bool(r["void"]),
        void_reason=r["void_reason"],
        revision=r["revision"],
        created=r["created"],
        created_by=r["created_by"],
        modified=r["modified"],
        modified_by=r["modified_by"],
    )
