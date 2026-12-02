from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from logline.core.model import RawMessage
from logline.storage.rawlog import RawLogWriter, first_timestamp, iter_raw, raw_files
from logline.storage.records import RecordNotFound, RecordStore

T = datetime(2026, 10, 30, 12, 59, 59, tzinfo=UTC)


def test_rawlog_roundtrip_rotation_and_binary(tmp_path: Path) -> None:
    w = RawLogWriter(tmp_path)
    msgs = [
        RawMessage("nmea", T, b"$GPGGA,1*00"),
        RawMessage("nmea", T + timedelta(seconds=2), b"\xff\x00binary"),  # next hour
        RawMessage("ais", T, "äöü".encode()),
    ]
    for m in msgs:
        w.write(m)
    w.flush()
    w.close()

    assert [p.name for p in raw_files(tmp_path, "nmea")] == [
        "nmea_20261030T12.jsonl",
        "nmea_20261030T13.jsonl",
    ]
    assert list(iter_raw(tmp_path, "nmea")) == msgs[:2]
    assert list(iter_raw(tmp_path, "ais")) == msgs[2:]
    assert first_timestamp(tmp_path, "nmea") == T
    assert first_timestamp(tmp_path, "missing") is None


def test_rawlog_skips_truncated_line(tmp_path: Path) -> None:
    w = RawLogWriter(tmp_path)
    w.write(RawMessage("wind", T, b"ok"))
    w.close()
    with raw_files(tmp_path, "wind")[0].open("ab") as f:
        f.write(b'{"t": "2026-10-30T12:')  # power loss mid-write
    assert [m.data for m in iter_raw(tmp_path, "wind")] == [b"ok"]


async def test_record_lifecycle(tmp_path: Path) -> None:
    store = RecordStore(tmp_path / "records.sqlite")
    await store.open()
    try:
        r = await store.create("waypoint", {"name": "Buoy", "lat": 54.5, "lon": 10.2}, "ana")
        assert (r.revision, r.created_by, r.data["name"]) == (1, "ana", "Buoy")

        r2 = await store.update(r.id, "ben", {"name": "Buoy 1", "lat": 54.5, "lon": 10.2})
        assert (r2.revision, r2.data["name"], r2.created_by, r2.modified_by) == (
            2,
            "Buoy 1",
            "ana",
            "ben",
        )

        r3 = await store.void(r.id, "ben", "deleted")
        assert r3.void and r3.revision == 3
        assert await store.query("waypoint") == []
        [listed] = await store.query("waypoint", include_void=True)
        assert listed.id == r.id and listed.void

        revs = await store.revisions(r.id)
        assert [x.revision for x in revs] == [1, 2, 3]
        assert revs[0].data["name"] == "Buoy"

        back = await store.restore(r.id, 1, "ana")
        assert not back.void and back.data["name"] == "Buoy" and back.revision == 4

        with pytest.raises(RecordNotFound):
            await store.update("nope", "x", {})
    finally:
        await store.close()


async def test_record_store_persists_and_filters_by_kind(tmp_path: Path) -> None:
    path = tmp_path / "records.sqlite"
    store = RecordStore(path)
    await store.open()
    for i in range(3):
        await store.create("waypoint", {"name": f"WP {i}"}, "a")
    await store.create("route", {"name": "R"}, "a")
    await store.close()

    store = RecordStore(path)
    await store.open()
    assert [r.data["name"] for r in await store.query("waypoint")] == ["WP 0", "WP 1", "WP 2"]
    assert len(await store.query("route")) == 1
    await store.close()
