"""The browser demo's build (demo/build.py): pages, base-path rewriting, fixtures."""

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

DEMO = Path(__file__).resolve().parents[1] / "demo"


@pytest.fixture(scope="module")
def build() -> ModuleType:
    spec = importlib.util.spec_from_file_location("demo_build", DEMO / "build.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["demo_build"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_rewrite_puts_root_urls_under_the_base(build: ModuleType) -> None:
    src = (
        'href="/static/style.css" fetch(`/api/charts/${id}/tiles`) ["/", "Chart"] '
        'h(\'a\', { href: "/" }) `${proto}://${location.host}/ws/live` "/settings" '
        '"https://example.org/api/x" "/elsewhere"'
    )
    out = build.rewrite(src, "/logline")
    assert 'href="/logline/static/style.css"' in out
    assert "`/logline/api/charts/${id}/tiles`" in out
    assert '["/logline/", "Chart"]' in out and 'href: "/logline/"' in out
    assert "${location.host}/ws/live" in out  # the shim catches it
    assert '"/logline/settings"' in out
    assert '"https://example.org/api/x"' in out and '"/elsewhere"' in out
    assert build.rewrite(src, "") == src


def test_build_writes_every_page_with_the_shim(build: ModuleType, tmp_path: Path) -> None:
    out = build.build(tmp_path / "site", "/logline", "https://example.org/logline")
    for url in build.PAGES:
        html = (out / build.page_file(url)).read_text("utf-8")
        head = html[: html.index("</head>")]
        assert '<script type="module" src="/logline/demo/shim.js">' in head
        if "leaflet.js" in head:  # the shim wraps Leaflet's tile layers
            assert head.index("shim.js") < head.index("leaflet.js")
        assert re.search(r'(src|href)="/(static|api)/', html) is None
    assert (out / "settings" / "index.html").is_file()  # /settings → /settings/sources
    assert (out / ".nojekyll").is_file()
    assert json.loads((out / "basemap" / "world.json").read_text("utf-8"))
    assert (out / "demo" / "data" / "charts.json").is_file()
    for png in (build.DEMO / "data" / "depth").glob("*.png"):  # <img> URLs, not fetch()
        assert (out / "api" / "bathy" / png.name).is_file()
    for f in (out / "static").glob("*.js"):
        text = f.read_text("utf-8")
        assert re.search(r"""["'`]/(api|static)/""", text) is None, f.name


def test_fixtures_come_from_the_package(build: ModuleType) -> None:
    fx = build.fixtures()
    assert {"SourceConfig", "BoatSetup", "NavSettings", "Route", "Activate"} <= set(fx["models"])
    kinds = {s["kind"] for s in fx["default_sources"]}
    assert "sim-gps" in kinds and "sim-ais" in kinds
    assert kinds <= build.DEMO_KINDS  # no sonar: it needs the server
    assert fx["nav_defaults"]["active_boat"] in {b["id"] for b in fx["boats"]}
    assert "nmea" in fx["parsers"]
    assert "fairway" in fx["seamark_line_area_types"]


def test_demo_data_has_its_licences() -> None:
    """Data in the repository says where it comes from and under which licence."""
    data = DEMO / "data"
    if (data / "depth" / "layers.json").exists():
        assert "CC BY 4.0" in (data / "depth" / "LICENSE.md").read_text("utf-8")
    if (data / "seamarks" / "areas.json").exists():
        assert "ODbL" in (data / "seamarks" / "LICENSE.md").read_text("utf-8")
