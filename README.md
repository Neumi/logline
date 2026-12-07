# Logline

A chart plotter for hobby boaters: instruments over NMEA 0183 and AIS, a chart with
the boat, its track and the vessels around, waypoints and routes, and the history of
every value. Logline runs on a small computer on board (a Raspberry Pi, an old laptop)
and is used from any browser on the boat's network.

> **Not for navigation.** Logline is hobby software. Use official charts and proper
> navigation equipment; Logline is no substitute for either.

This repository holds two things:

| | **Logline** (the real software) | **Logline demo** (a testing ground) |
|---|---|---|
| What | Python server + web interface | the same web interface, with everything else in the browser |
| Where | `src/logline/`, `config/`, `tests/` | `demo/` |
| Runs on | the boat's computer | GitHub Pages (or any static web host) |
| Data | your instruments: serial, TCP, UDP, files, gpsd, Signal K, sonar | a simulated boat off Kiel; optionally one device on a serial port via Web Serial |
| Charts | offline only: chart files, tile sets, depth data on the boat's disk | Kiel Bay from the repository: GMRT depth grid, OpenStreetMap seamarks and shoreline; optional free charts from `demo/data/` |
| Keeps | history (SQLite), raw logs for replays, versioned records | settings and records in your browser's `localStorage`, history only for the open page |
| For | use on board | trying Logline out without installing anything |

The demo is only for testing and showing the software in a simulated scenario. It is
built from the real software's own web frontend, unchanged, so what you see there is
what runs on board.

## Folder structure

```
LICENSE                     MIT
THIRD_PARTY_NOTICES.md      libraries, map data and their licences
pyproject.toml              the Python package "logline"
src/logline/                the real software
  api/                        HTTP and WebSocket API (FastAPI)
  core/                       runtime, navigation, routes, AIS, charts, depth data
  parsers/  sources/          NMEA 0183, AIS, gpsd, Signal K, sonar; serial, TCP, UDP, …
  storage/                    history, raw logs, records, settings, boat library
  web/static/                 the web interface (plain ES modules, no build step)
config/                     example configurations (simulator.toml: a simulated boat)
tests/                      pytest
demo/                       the browser demo
  README.md                   how it works, how to build and deploy it
  build.py  serve.py          build the static site / serve it locally
  backend/                    the server's job, in the browser: simulator, NMEA and AIS,
                              navigation, storage, Web Serial; shim.js connects the frontend
  fetch_data.py               downloads the demo's depth grid and seamarks (run by hand)
  data/                       Kiel Bay: depth/ (GMRT, CC BY 4.0), seamarks/ (OSM, ODbL);
                              charts/ (empty); licences next to the files
  tests/                      node --test
.github/workflows/
  demo-pages.yml              builds the demo and publishes it on GitHub Pages
```

## Logline on board

Needs Python 3.12 or newer.

```bash
python -m venv .venv && . .venv/bin/activate
```

```bash
pip install -e ".[serial,dev]"
```

```bash
logline run -c config/simulator.toml
```

Then open http://127.0.0.1:5051. `config/simulator.toml` starts a simulated boat;
`config/boat.toml` is the starting point for a real one (serial ports, network
sources). Data sources, boats and charts are set up in the browser afterwards
(Settings).

Checks: `ruff check . && mypy && pytest -q`.

## The demo

Try it on the project's GitHub Pages site, or locally:

```bash
python demo/serve.py
```

and open http://127.0.0.1:8000. See [demo/README.md](demo/README.md) for what it
can and cannot do, Web Serial, charts and publishing.

## Licence

Logline is under the [MIT licence](LICENSE), © The Logline contributors. Included
libraries and map data have licences of their own: see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Map data © OpenStreetMap
contributors (ODbL), depth data GMRT (CC BY 4.0).
