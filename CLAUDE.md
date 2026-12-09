# Logline: notes for Claude

## Layout
- The real software: `src/logline/` (Python server, parsers, sources; web frontend in `src/logline/web/static/`), `config/`, `tests/`.
- The browser-only demo for GitHub Pages: `demo/`, with `backend/` (JS stand-in for the server), `build.py`, `serve.py`, `fetch_data.py`, `data/` and `tests/`.
- The project page on GitHub Pages: `site/` (served at `/<repo>/`, the demo at `/<repo>/demo/`). Docs and screenshots: `docs/`. Install script: `scripts/install.sh`.
- Releases: tag `vX.Y.Z` matching `__version__` in `src/logline/__init__.py` and a `CHANGELOG.md` section; `.github/workflows/release.yml` does the rest. Example setups in `config/` ship in the wheel for `logline init`.

## Checks
Use the venv at `.venv/bin/`.

```bash
ruff check . && mypy && pytest -q
python demo/build.py && (cd demo && node --test 'tests/*.test.mjs')
```

## Demo rule
The demo reuses `src/logline/web/static` unchanged through `demo/backend/shim.js`. When the frontend calls a new API, give the demo a matching route in `demo/backend/server.js`, or let it fall through to the 501 "not in demo" answer.

## Licences
- Code is MIT, "The Logline contributors".
- Only redistributable data goes in `demo/data/`: GMRT is CC BY 4.0, OpenStreetMap is ODbL, and each has a `LICENSE.md` next to its files.
- Add any new third-party code or data to `THIRD_PARTY_NOTICES.md`.

## Not for navigation
The real software uses offline charts only; never add online tiles.

## Git
- Commit only files you changed.
- Never stash, reset or switch branches; never push unless asked.
- Several sessions may edit the working tree at once, and there are many uncommitted changes from other work.
- No user docs, guides or README updates unless asked.
