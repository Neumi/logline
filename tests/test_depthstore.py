"""Depth grids on disk (core/depthstore.py): levels, statistics, reading a piece."""

import math
import threading
from array import array
from pathlib import Path

import pytest

from logline.core import depthstore
from logline.core.bathy import _percentile, depths
from logline.core.depthstore import build_from_tif, ensure, level_sizes
from logline.core.geotiff import GridReader, read_geotiff
from test_bathy import make_tiff


def _values(w: int, h: int) -> list[float]:
    """Elevation sloping down to the east, a few gaps (the nodata value)."""
    return [-99999.0 if (c * 7 + r * 3) % 41 == 0 else -(1 + c * 0.5 + r * 0.25)
            for r in range(h) for c in range(w)]  # fmt: skip


def same(a: "list[float] | array[float]", b: list[float]) -> bool:
    """Equal, NaN equal to NaN."""
    return len(a) == len(b) and all(
        x == y or (math.isnan(x) and math.isnan(y)) for x, y in zip(a, b, strict=True)
    )


def test_level_sizes_halve_down_to_min_side() -> None:
    assert level_sizes(100, 50) == [(100, 50)]
    assert level_sizes(1000, 301) == [(1000, 301), (500, 151), (250, 76)]


@pytest.mark.parametrize(
    "kwargs", [{}, {"tile": 32}, {"compression": 8, "predictor": 3}, {"compression": 5}]
)
def test_levels_are_2x2_means_ignoring_gaps(tmp_path: Path, kwargs: dict[str, int]) -> None:
    w, h = 301, 263  # odd: the last column and row are averaged on their own
    vals = _values(w, h)
    (tmp_path / "a.tif").write_bytes(
        make_tiff(vals, w, h, epsg=4326, origin=(10, 55), cell=0.001, **kwargs)
    )
    store = build_from_tif(tmp_path / "a.tif", tmp_path / "a")
    assert store.levels == [(301, 263), (151, 132)]
    full = store.to_grid(0)
    assert full.values.tobytes() == read_geotiff((tmp_path / "a.tif").read_bytes()).values.tobytes()
    half = store.to_grid(1)
    assert half.dx == pytest.approx(0.002) and half.x0 == full.x0
    for c, r in [(0, 0), (37, 51), (150, 60), (100, 131), (150, 131)]:
        block = [full.values[rr * w + cc] for rr in (2 * r, 2 * r + 1) for cc in (2 * c, 2 * c + 1)
                 if rr < h and cc < w and not math.isnan(full.values[rr * w + cc])]  # fmt: skip
        assert half.values[r * 151 + c] == pytest.approx(sum(block) / len(block), rel=1e-6)
    # a piece, and single cells
    assert same(
        store.window(0, 10, 20, 15, 22),
        [full.values[r * w + c] for r in (20, 21) for c in range(10, 15)],
    )
    got = store.cells(0, [(5, 5), (300, 262), (301, 0), (-1, 3)])
    assert same(got[:2], [full.values[5 * w + 5], full.values[262 * w + 300]])
    assert all(math.isnan(v) for v in got[2:])


def test_statistics_match_sorting_every_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, h = 200, 150
    tif = make_tiff(_values(w, h), w, h)
    (tmp_path / "a.tif").write_bytes(tif)
    d, _ = depths(read_geotiff(tif), "elevation")
    every = sorted(v for v in d if not math.isnan(v))
    store = build_from_tif(tmp_path / "a.tif", tmp_path / "a")
    assert store.guess_values() == "elevation"
    s = store.depth_stats("elevation")
    assert (s["min"], s["max"]) == (every[0], every[-1])
    assert (s["p02"], s["p98"]) == (_percentile(every, 0.02), _percentile(every, 0.98))
    assert store.stats["valid"] == len(every) and store.stats["cells"] == w * h
    # a sample of every 7th value: the percentiles stay close
    monkeypatch.setattr(depthstore, "SAMPLE", w * h // 7)
    sampled = build_from_tif(tmp_path / "a.tif", tmp_path / "b").depth_stats("elevation")
    assert sampled["p02"] == pytest.approx(s["p02"], abs=0.5)
    assert sampled["p98"] == pytest.approx(s["p98"], abs=0.5)
    assert (sampled["min"], sampled["max"]) == (s["min"], s["max"])  # exact, not sampled


def test_blocks_are_rows_top_to_bottom() -> None:
    vals = _values(50, 40)
    for kwargs in ({}, {"tile": 16}):
        reader = GridReader(make_tiff(vals, 50, 40, **kwargs))  # type: ignore[arg-type]
        starts = [r0 for r0, _ in reader.blocks()]
        assert starts == sorted(starts) and starts[0] == 0


def test_ensure_builds_once_from_the_original_file(tmp_path: Path) -> None:
    (tmp_path / "old.tif").write_bytes(make_tiff(_values(60, 40), 60, 40))
    with pytest.raises(FileNotFoundError):
        ensure(tmp_path, "missing")
    stores = []
    threads = [
        threading.Thread(target=lambda: stores.append(ensure(tmp_path, "old"))) for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(stores) == 4 and all(s.levels == [(60, 40)] for s in stores)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["old", "old.tif"]  # no leftovers


def test_a_short_file_is_an_error(tmp_path: Path) -> None:
    tif = bytearray(make_tiff(_values(40, 30), 40, 30))
    reader = GridReader(bytes(tif))
    reader.grid.height = 31  # the header promises a row the file does not have
    with pytest.raises(ValueError, match="rows"):
        depthstore.build(reader, tmp_path / "a")
    assert not (tmp_path / "a").exists()
