"""`logline init`: a starter setup that passes `check-config`."""

from pathlib import Path

from logline.cli import main
from logline.config import load_config


def test_init_writes_a_working_setup(tmp_path: Path) -> None:
    target = tmp_path / "setup"
    assert main(["init", str(target)]) == 0
    assert (target / "library" / "boats").is_dir()
    for name, data in (("logline.toml", "boat"), ("simulator.toml", "simulator")):
        config = load_config(target / name)
        assert config.storage.data_dir == (target / "data" / data).resolve()
        assert main(["check-config", "-c", str(target / name)]) == 0


def test_init_keeps_an_existing_setup(tmp_path: Path) -> None:
    assert main(["init", str(tmp_path)]) == 0
    (tmp_path / "logline.toml").write_text("# mine\n", "utf-8")
    assert main(["init", str(tmp_path)]) == 1
    assert (tmp_path / "logline.toml").read_text("utf-8") == "# mine\n"
    assert main(["init", str(tmp_path), "--force"]) == 0
    assert (tmp_path / "logline.toml").read_text("utf-8") != "# mine\n"
