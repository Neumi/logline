"""Build the browser demo of Logline: a static site for GitHub Pages (or any web server).

    python demo/build.py --base /logline        # → demo/_site, served at https://<user>.github.io/logline/
    python demo/serve.py                         # build for "/" and serve it on http://127.0.0.1:8000

Takes Logline's own web frontend (src/logline/web/static) unchanged, and puts the demo
backend (demo/backend: simulator, NMEA parser, navigation, storage in the browser) in
front of it: every page loads demo/backend/shim.js first, which answers the frontend's
API calls and live connection in the browser. Needs the logline package importable
(``pip install -e .``): the schemas, default boats and simulator setup come from it, so
the demo checks input as the real server does.

Root-absolute URLs in the frontend ("/static/…", "/api/…") are rewritten for the site's
base path; pages are written as ``<page>.html`` (GitHub Pages serves /instruments from
instruments.html).
"""

import argparse
import gzip
import json
import re
import shutil
import tomllib
from pathlib import Path
from typing import Any

from logline import __version__
from logline.api.app import PAGES, REDIRECTS, STATIC_DIR, WORLD_BASEMAP
from logline.api.sources import _describe
from logline.api.waypoints import Activate
from logline.config import SourceConfig
from logline.core.boats import DEFAULT_BOATS, BoatSetup, NavSettings
from logline.core.mapdata import MapFeature, Track
from logline.core.route import Route, Waypoint
from logline.core.runtime import SOURCE_PALETTE
from logline.core.seamarks import LINE_AREA_TYPES
from logline.parsers.nmea import NmeaParser

DEMO = Path(__file__).resolve().parent
ROOT = DEMO.parent
SIM_CONFIG = ROOT / "config" / "simulator.toml"
# source kinds the demo backend runs (demo/backend/sim.js, webserial.js)
DEMO_KINDS = {
    "sim-gps",
    "sim-compass",
    "sim-echosounder",
    "sim-log",
    "sim-wind",
    "sim-ais",
    "sim-boat",
    "webserial",
}
TEXT = {".html", ".js", ".css"}
# "/static/…", '/api/…', `/ws/…` and the page links: everything the server serves from "/"
URL_RE = re.compile(
    r"""(?P<q>["'`(])/(?P<p>static|api|ws|basemap|tiles|settings|instruments|sonar|routes|data)(?=[/"'`?#)])"""
)
# links to the chart page: href="/", and ["/", "Chart"] in common.js
ROOT_LINK_RE = re.compile(r"""(?P<a>href=|href:\s*|\[)(?P<q>["'])/(?P=q)""")


def rewrite(text: str, base: str) -> str:
    """Root-absolute URLs → under ``base``. ``${location.host}/ws/live`` stays as it is:
    the shim catches any URL ending in /ws/live."""
    if not base:
        return text
    text = URL_RE.sub(lambda m: f"{m['q']}{base}/{m['p']}", text)
    return ROOT_LINK_RE.sub(lambda m: f"{m['a']}{m['q']}{base}/{m['q']}", text)


def page_file(url: str) -> str:
    return "index.html" if url == "/" else url.strip("/") + ".html"


def fixtures() -> dict[str, Any]:
    """What the demo backend takes from the Python package: schemas, defaults, the
    simulator setup (config/simulator.toml without the sonar, which needs the server)."""
    sim = tomllib.loads(SIM_CONFIG.read_text("utf-8"))
    sources = [SourceConfig.model_validate(s) for s in sim.get("sources", [])]
    return {
        "version": __version__,
        "palette": SOURCE_PALETTE,
        "parsers": {"nmea": _describe(NmeaParser)},
        "models": {
            m.__name__: m.model_json_schema()
            for m in (
                SourceConfig,
                BoatSetup,
                NavSettings,
                Waypoint,
                Route,
                MapFeature,
                Track,
                Activate,
            )
        },
        "boats": [b.model_dump(mode="json") for b in DEFAULT_BOATS],
        "nav_defaults": NavSettings(active_boat=sim.get("boat", "sailboat")).model_dump(
            mode="json"
        ),
        "default_sources": [s.model_dump(mode="json") for s in sources if s.kind in DEMO_KINDS],
        "seamark_line_area_types": sorted(LINE_AREA_TYPES),
    }


def inject(html: str, base: str, repo: str) -> str:
    head = f'\n  <script type="module" src="{base}/demo/shim.js"></script>'
    if repo:
        head = f'\n  <meta name="logline-repo" content="{repo}">' + head
    return re.sub(r"(<meta charset=[^>]*>)", lambda m: m[1] + head, html, count=1)


def redirect_page(target: str) -> str:
    return (
        '<!doctype html><meta charset="utf-8">'
        f'<meta http-equiv="refresh" content="0; url={target}">'
        f'<link rel="canonical" href="{target}"><a href="{target}">{target}</a>\n'
    )


def build(out: Path, base: str = "", repo: str = "") -> Path:
    base = "/" + base.strip("/") if base.strip("/") else ""
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    # the frontend, unchanged apart from the base path
    shutil.copytree(
        STATIC_DIR, out / "static", ignore=shutil.ignore_patterns("*.gz", "__pycache__")
    )
    for f in (out / "static").rglob("*"):
        if f.suffix in TEXT and "vendor" not in f.parts:
            f.write_text(rewrite(f.read_text("utf-8"), base), "utf-8")
    for url, name in PAGES.items():
        html = rewrite((STATIC_DIR / name).read_text("utf-8"), base)
        target = out / page_file(url)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(inject(html, base, repo), "utf-8")
    for url, to in REDIRECTS.items():
        target = out / url.strip("/") / "index.html"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(redirect_page(base + to), "utf-8")

    # the built-in world map, served uncompressed (no Content-Encoding on a static host)
    (out / "basemap").mkdir()
    (out / "basemap" / "world.json").write_bytes(gzip.decompress(WORLD_BASEMAP.read_bytes()))

    # the demo backend and what it needs from the Python package
    shutil.copytree(DEMO / "backend", out / "demo")
    (out / "demo" / "fixtures.json").write_text(
        json.dumps(fixtures(), separators=(",", ":")), "utf-8"
    )

    # charts and data from the repository
    # (under demo/: /data is the History page)
    shutil.copytree(
        DEMO / "data", out / "demo" / "data", ignore=shutil.ignore_patterns("README.md", ".*")
    )
    # the depth grids' map images are <img> / image overlay URLs, not fetch() calls: put
    # them where the frontend asks for them (/api/bathy/<id>.png; "?v=…" is ignored)
    for png in sorted((DEMO / "data" / "depth").glob("*.png")):
        (out / "api" / "bathy").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(png, out / "api" / "bathy" / png.name)
    (out / ".nojekyll").write_text("")
    (out / "404.html").write_text(redirect_page(base + "/"), "utf-8")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--base",
        default="",
        help='base path of the site, e.g. "/logline" for a GitHub project page',
    )
    ap.add_argument("--out", type=Path, default=DEMO / "_site")
    ap.add_argument(
        "--repo", default="", help="link to the repository, shown as About in the demo banner"
    )
    a = ap.parse_args()
    print(f"demo built in {build(a.out, a.base, a.repo)}")


if __name__ == "__main__":
    main()
