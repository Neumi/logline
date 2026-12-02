from pathlib import Path

import pytest

from logline.config import AppConfig, SourceConfig, StorageConfig


@pytest.fixture
def sim_config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        storage=StorageConfig(data_dir=tmp_path / "data", raw_flush_interval=0.1),
        sources=[
            SourceConfig(name="nmea", kind="sim-boat", parser="nmea", options={"rate_hz": 20}),
        ],
    )
