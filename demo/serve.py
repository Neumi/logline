"""Build the browser demo and serve it locally, as GitHub Pages would.

    python demo/serve.py [--port 8000] [--base /logline]

Serves /instruments from instruments.html and /settings/ from settings/index.html like
GitHub Pages. Web Serial works on http://localhost (a "secure context") as on https.
"""

import argparse
import contextlib
import functools
import http.server
from pathlib import Path

from build import DEMO, build  # type: ignore[import-not-found]  # run as a script


class PagesHandler(http.server.SimpleHTTPRequestHandler):
    base = ""

    def translate_path(self, path: str) -> str:
        clean = path.split("?", 1)[0].split("#", 1)[0]
        if self.base and clean.startswith(self.base):
            clean = clean[len(self.base) :] or "/"
        fs = Path(super().translate_path(clean))
        if not fs.exists() and fs.with_suffix(".html").is_file():
            return str(fs.with_suffix(".html"))
        return str(fs)

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--base", default="", help="serve under a base path, as on GitHub Pages")
    a = ap.parse_args()
    out = build(DEMO / "_site", a.base)
    base = "/" + a.base.strip("/") if a.base.strip("/") else ""
    handler = type("Handler", (PagesHandler,), {"base": base})
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", a.port), functools.partial(handler, directory=str(out))
    )
    print(f"Logline demo on http://127.0.0.1:{a.port}{base}/  (Ctrl+C to stop)")
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()


if __name__ == "__main__":
    main()
