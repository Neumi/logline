# Logline demo: the browser-only testing ground

A static website that runs Logline's web interface with a simulated boat, entirely in
the browser: no server, no installation, nothing sent anywhere. It is for trying the
software out and testing it in a simulated scenario. **It is not the software to use on
board**, and not for navigation: that is the Python server in `src/logline/`.

## How it works

The demo uses the real frontend (`src/logline/web/static/`) unchanged. `build.py`
copies it, and every page loads `backend/shim.js` first, which:

- runs the **demo backend** in the page: the simulated devices, the NMEA 0183 and AIS
  parsers, the navigation state (DTW, XTE, ETA, true wind, CPA/TCPA), history and
  storage, ported from the Python code (`sources/simulator.py`, `parsers/nmea.py`,
  `core/nav.py`, `core/route.py`, `core/ais.py`, …),
- answers the frontend's `fetch("/api/…")` calls (`backend/server.js`, same paths and
  JSON as the server) and its live WebSocket (`/ws/live`),
- makes the download links (GPX, TOML, GeoJSON) in the browser,
- serves the depth grid and the seamarks of Kiel Bay from the repository
  (`backend/mapdata.js`, see below), and OpenStreetMap tiles as a background if chosen,
- adds a banner: what this is, **Choose serial port**, **Reset demo**.

Input is checked against the JSON schemas of the server's own pydantic models
(exported by `build.py` into `demo/fixtures.json`), so the demo accepts what the
server accepts.

| Module | Port of |
|---|---|
| `backend/sim.js` | `sources/simulator.py`: sim-gps, sim-compass, sim-echosounder, sim-log, sim-wind, sim-ais, sim-boat |
| `backend/nmea.js`, `backend/ais.js` | `parsers/nmea.py`, `core/ais.py` (decoding, the simulator's encoder, targets, CPA) |
| `backend/route.js`, `backend/nav.js` | `core/route.py`, `core/nav.py`, `core/despike.py`, `core/health.py`, `core/latest.py` |
| `backend/history.js` | `storage/timeseries.py` (1 s buckets, in memory) |
| `backend/store.js` | `storage/records.py`, settings (in `localStorage`) |
| `backend/runtime.js`, `backend/server.js` | `core/runtime.py`, `api/*.py` |
| `backend/webserial.js` | `sources/serial.py`, through the Web Serial API |
| `backend/mapdata.js` | `api/bathy.py`, `core/chartdepth.py`, `api/seamarks.py`, `core/seamarks.py` (read only, from `data/`) |

### What the demo keeps

Settings, boats, data sources, waypoints, routes, drawings and saved tracks are kept in
this browser's `localStorage`; **Reset demo** deletes them. The history and the live
track start with the last hour of the simulated boat (worked out when a page loads,
since the simulator is driven by the clock) and are not kept when you leave a page.

### Simulator settings

The data sources are those of `config/simulator.toml` (without the sonar): one source
per device, all measuring the same boat, which sails a loop off Kiel. Change them in
Settings → Data sources like on the server: the loop's centre, size and speed in the
GPS simulator, the wind in the wind simulator, the rates, noise seeds, sources on and
off, new sources.

### A real device: Web Serial

In Chrome, Edge or Opera on a desktop computer, **Choose serial port** in the banner
lets you pick a USB serial port (a USB–NMEA 0183 adapter, a GPS mouse, an AIS
receiver). The demo then adds a source "serial" (kind `webserial`, NMEA 0183 at 4800
baud; AIS receivers mostly send at 38400: change it in Settings → Data sources). The
browser remembers the permission, so the port is opened again on every page. Firefox
and Safari have no Web Serial; the simulated boat works everywhere.

### Not in the demo

These need the server and answer "Not available in the browser demo": the sonar
(Open Echo), network sources (TCP, UDP, gpsd, Signal K), chart files, importing and
downloading depth data and seamarks (the demo has those of Kiel Bay, see below), GIS
overlays, value checks, cleaning saved tracks, replays.

## Build and run

`build.py` needs the `logline` package (for the schemas, default boats and simulator
setup):

```bash
pip install -e .
```

```bash
python demo/serve.py
```

builds into `demo/_site/` and serves it on http://127.0.0.1:8000. Web Serial works there
too (`localhost` counts as a secure origin). For a site under a path, as a GitHub
project page:

```bash
python demo/build.py --base /logline --repo https://github.com/<owner>/logline
```

Tests of the backend (run `build.py` first for the runtime tests, which use
`demo/_site/demo/fixtures.json`):

```bash
node --test 'demo/tests/*.test.mjs'
```

## Publish on GitHub Pages

`.github/workflows/demo-pages.yml` builds the demo on every push to `main` that
changes the frontend, the demo or the project page (`site/`), and publishes both: the
project page at `https://<owner>.github.io/<repository>/` and the demo at
`…/<repository>/demo/`. Once, in the repository: Settings → Pages → Source:
**GitHub Actions**.

## Map data from the repository

Like the server after its downloads under Settings → Map & charts, the demo shows for
Kiel Bay (54.30–54.75° N, 9.80–10.75° E, around the simulated boat):

- the **GMRT depth grid** (~35 m cells): depth colours with hillshade, contours, 3D
  seafloor, the depth under the cursor — `data/depth/`, CC BY 4.0,
- **seamarks** (buoys, beacons, lights with sectors, harbours …) and the **shoreline**
  with inland water, piers and fairways from OpenStreetMap — `data/seamarks/`, ODbL.

They were downloaded once with

```bash
python demo/fetch_data.py
```

which uses the server's own download and import code (`core/depthdownload.py`,
`api/bathy.py`, `api/seamarks.py`, `core/shore.py`) and writes what the server would
keep: the map image, contours, mesh, a thinned depth grid, the marks and the shoreline,
gzipped (2 MB in all). Run it again to refresh the data, or with `--area` for another
area. The depth grid's switches (on the map, contours, 3D, opacity) are kept in the
browser; its contours stay at the interval they were made with.

Charts: the demo shows chart files only if they are in `data/charts/` (see
[data/README.md](data/README.md)): XYZ tiles, listed in `data/charts.json` with their
licence. Only add charts you may redistribute.

## Licences and map data

The demo's code is MIT like the rest of Logline. The data in `data/` has licences of its
own, next to the files: the depth grid is GMRT (CC BY 4.0, credited on the map as
"depth GMRT"), the seamarks and shoreline are an OpenStreetMap extract (ODbL,
"© OpenStreetMap contributors"). The background is the built-in world map (Natural
Earth, public domain); OpenStreetMap's online tiles are loaded only if chosen under
Settings → Map & charts, under the
[tile usage policy](https://operations.osmfoundation.org/policies/tiles/). See
`THIRD_PARTY_NOTICES.md` in the repository root.
