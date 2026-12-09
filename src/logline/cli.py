"""Command line entry point: ``logline init | run | check-config | plugins``."""

import argparse
import logging
import os
import re
import shutil
import sys
from pathlib import Path

from logline import __version__
from logline.config import AppConfig, ConfigError, load_config
from logline.logs import setup_logging

log = logging.getLogger(__name__)
DEFAULT_CONFIG = Path(os.environ.get("LOGLINE_CONFIG", "logline.toml"))


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "-c",
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help="config file (default: $LOGLINE_CONFIG or ./logline.toml)",
    )
    common.add_argument("--log-level", default="INFO")
    common.add_argument("--log-format", choices=["text", "json"], default="text")

    p = argparse.ArgumentParser(prog="logline", description="Chart plotter for boaters")
    p.add_argument("--version", action="version", version=f"logline {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", parents=[common], help="start the chart plotter")
    run.add_argument("--host", help="override server.host")
    run.add_argument("--port", type=int, help="override server.port")
    run.add_argument("--replay", type=Path, metavar="RAW_DIR", help="replay recorded raw logs")
    run.add_argument("--speed", type=float, default=1.0, help="replay speed factor")

    init = sub.add_parser("init", parents=[common], help="create a folder with a starter setup")
    init.add_argument(
        "dir", nargs="?", type=Path, default=Path("~/logline"), help="default: ~/logline"
    )
    init.add_argument("--force", action="store_true", help="overwrite existing files")

    sub.add_parser("check-config", parents=[common], help="validate config and plugins")
    sub.add_parser("plugins", parents=[common], help="list available plugins")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    setup_logging(args.log_level, args.log_format)
    try:
        if args.command == "plugins":
            return _plugins()
        if args.command == "init":
            return _init(args.dir.expanduser(), args.force)
        config = load_config(args.config)
        if args.command == "check-config":
            return _check(config)
        return _run(config, args)
    except ConfigError as e:
        print(f"configuration error: {e}", file=sys.stderr)
        return 2


def _examples() -> Path:
    """The example setup: packaged in the wheel, or ``config/`` in a source checkout."""
    packaged = Path(__file__).parent / "examples"
    return packaged if packaged.is_dir() else Path(__file__).parents[2] / "config"


def _init(target: Path, force: bool) -> int:
    """Write ``logline.toml`` (a real boat), ``simulator.toml`` and the boat library, with
    their data kept in ``<target>/data/``."""
    src = _examples()
    plan = {  # file → (example, data folder)
        "logline.toml": (src / "boat.toml", "data/boat"),
        "simulator.toml": (src / "simulator.toml", "data/simulator"),
    }
    existing = [n for n in plan if (target / n).exists()]
    if existing and not force:
        print(f"{target}: {', '.join(existing)} already there (--force overwrites)")
        return 1
    target.mkdir(parents=True, exist_ok=True)
    for name, (path, data) in plan.items():
        text = path.read_text("utf-8")
        text = re.sub(r'(?m)^data_dir = ".*"', f'data_dir = "{data}"', text)
        text = text.replace("config/boat.toml", f"{target}/logline.toml")
        text = text.replace("config/simulator.toml", f"{target}/simulator.toml")
        (target / name).write_text(text, "utf-8")
    shutil.copytree(src / "library", target / "library", dirs_exist_ok=True)
    print(f"Logline setup in {target}\n")
    print(f"  try it with a simulated boat:  logline run -c {target / 'simulator.toml'}")
    print(f"  on board (edit it first):      logline run -c {target / 'logline.toml'}")
    print("\nthen open http://127.0.0.1:5051")
    return 0


def _plugins() -> int:
    from logline.plugins import Registry

    reg = Registry.default()
    tables: list[tuple[str, dict[str, type]]] = [
        ("sources", dict(reg.sources)),
        ("parsers", dict(reg.parsers)),
        ("charts", dict(reg.charts)),
    ]
    for title, table in tables:
        print(f"{title}:")
        for name, cls in sorted(table.items()):
            print(f"  {name:<14} {cls.__module__}.{cls.__qualname__}")
    return 0


def _check(config: AppConfig) -> int:
    from logline.core.runtime import Runtime

    Runtime(config).build()
    enabled = sum(s.enabled for s in config.sources)
    print(f"config OK: {len(config.sources)} sources ({enabled} enabled)")
    return 0


def _run(config: AppConfig, args: argparse.Namespace) -> int:
    import uvicorn

    from logline.api.app import create_app
    from logline.core.runtime import ReplaySettings, Runtime

    if args.host:
        config.server.host = args.host
    if args.port:
        config.server.port = args.port
    replay = None
    if args.replay:
        if not args.replay.is_dir():
            raise ConfigError(f"replay directory not found: {args.replay}")
        replay = ReplaySettings(args.replay, args.speed)
    runtime = Runtime(config, replay=replay)
    runtime.build()  # fail fast on plugin/option errors before binding the port
    log.info("Logline on http://%s:%d", config.server.host, config.server.port)
    uvicorn.run(
        create_app(runtime),
        host=config.server.host,
        port=config.server.port,
        log_config=None,
        access_log=False,
    )
    return 0
