# Logline

**A chart plotter for hobby boaters that runs in the browser.** Put it on a Raspberry Pi
or an old laptop on board, connect your instruments, and use the chart, the instruments
and the history of every value from any phone, tablet or laptop on the boat's network.
No app to install on them, no account, no internet needed at sea.

[**▶ Try the demo**](https://neumi.github.io/logline/demo/) · [Install](docs/install.md) ·
[First steps](docs/using.md) · [Releases](https://github.com/Neumi/logline/releases) ·
[Contributing](CONTRIBUTING.md)

> **Not for navigation.** Logline is hobby software. Carry official charts and proper
> navigation equipment; Logline is no substitute for either.

![The chart: a route out into Kiel Bay with depth contours, seamarks and the navigation panel](docs/images/chart.png)

## What it does

- **Chart** with the boat, its track and heading, AIS targets with CPA/TCPA, range rings,
  ruler, MOB, and the depth under the cursor. Offline: depth grids (download
  [GMRT](https://www.gmrt.org) for your area, or import GeoTIFFs), seamarks, lights with
  sectors and the shoreline from OpenStreetMap, MBTiles charts, GIS overlays from QGIS.
- **Instruments**: speed, course, heading, depth, wind (apparent and true), position,
  water temperature… in windows you arrange yourself, per page.
- **Routes and waypoints**: plan on the chart, follow them with DTW, BTW, XTE, VMG, ETA;
  GPX import and export for OpenCPN, Navionics, Garmin and others.
- **History** of every value from every source, kept in SQLite, plotted over minutes or
  weeks, plus raw logs of everything received, for replaying a trip later.
- **Sonar**: the echogram of an Open Echo sonar (an open source echo sounder board),
  live, next to the depth on the chart.
- **Data sources**: NMEA 0183 and AIS over serial, TCP or UDP, gpsd, Signal K, and a
  simulator for every instrument. Set them up in the browser and see their health, raw
  messages and parse errors.
- **Plugins** for new sources, parsers and chart formats (Python entry points).

| Instruments | Sonar | History |
|---|---|---|
| ![Instruments](docs/images/instruments.png) | ![Sonar echogram](docs/images/sonar.png) | ![History](docs/images/history.png) |
| **Routes** | **Data sources** | **On a phone** |
| ![Routes](docs/images/routes.png) | ![Data sources](docs/images/settings.png) | ![On a phone](docs/images/chart-phone.png) |

## Try it

**In your browser, nothing to install:** the [demo](https://neumi.github.io/logline/demo/)
runs Logline's own web interface with a simulated boat off Kiel. In Chrome or Edge it can
even read a real GPS or NMEA adapter on your USB port (Web Serial).

**On your computer, with Docker:**

```bash
docker run --rm -p 5051:5051 ghcr.io/neumi/logline
```

Then open http://localhost:5051 and you have a simulated boat.

## Install

On a Raspberry Pi (Raspberry Pi OS), Linux or macOS:

```bash
curl -fsSL https://raw.githubusercontent.com/Neumi/logline/main/scripts/install.sh | bash
```

```bash
logline run -c ~/logline/simulator.toml
```

Then open http://127.0.0.1:5051. `simulator.toml` is a setup whose instruments are
simulated, so you can try everything without a boat. For your boat, use
`~/logline/logline.toml` ([why two files](docs/using.md#two-setups-simulated-instruments-and-your-boat)).
To start Logline at boot, connect real instruments,
or install with pipx or Docker instead, see [docs/install.md](docs/install.md).

## How it compares

There are excellent open source plotters already. Logline doesn't replace them. It
takes a different angle:

| | Logline | [OpenCPN](https://opencpn.org) | [AvNav](https://www.wellenvogel.net/software/avnav/docs/beschreibung.html) | [Signal K](https://signalk.org) + [Freeboard-SK](https://github.com/SignalK/freeboard-sk) |
|---|---|---|---|---|
| What it is | one Python process; UI in any browser | desktop application | server on a Pi or Android; UI in the browser | Node.js data server + web plotter app |
| Try it without installing | yes: the full UI in the browser demo | no | no | no |
| Official ENC charts (S-57/S-63) | **not yet** (MBTiles and depth grids work) | **yes, mature** | with add-ons | with add-ons |
| Maturity | young, alpha | 15+ years, large community | mature | mature, large ecosystem |

What Logline puts first:

- **Every value is kept.** Each channel of every source goes into a history you can plot
  over minutes or weeks, and everything received is logged raw, so a trip can be
  replayed through the software later.
- **The depth under the keel.** Depth grids with contours and 3D seafloor, the chart
  depth under the cursor next to the echo sounder, and a live sonar echogram.
- **Small and readable.** Plain Python and plain JavaScript modules without a build step.
  You can follow a value from the serial port to the screen in an afternoon.
- **Setup in the browser.** Sources, boats and charts are configured in the web
  interface, and boat setups are TOML files you can share or keep in git.

Not there yet: official vector charts (S-57/S-63), NMEA 2000, autopilot control.

Choose **Logline** if that is what you want and you like to tinker. Choose **OpenCPN** if you
need official vector charts and a mature, full-featured plotter today. Signal K and
Logline get on well: Logline can read a Signal K server as a data source.

## Contributing

Bug reports from real boats help most: [open an issue](https://github.com/Neumi/logline/issues/new/choose)
with your instruments and a few lines of raw NMEA. Pull requests are welcome, see
[CONTRIBUTING.md](CONTRIBUTING.md).

## For developers

```bash
git clone https://github.com/Neumi/logline && cd logline
python -m venv .venv && . .venv/bin/activate && pip install -e ".[serial,dev]"
logline run -c config/simulator.toml
```

Checks: `ruff check . && mypy && pytest -q`. The browser demo lives in `demo/` and uses
the frontend in `src/logline/web/static/` unchanged; see [demo/README.md](demo/README.md).

```
src/logline/     the software: api/ (FastAPI), core/ (navigation, routes, AIS, charts,
                 depth), parsers/ + sources/ (NMEA, AIS, gpsd, Signal K, sonar …),
                 storage/ (history, raw logs, records), web/static/ (the web interface)
config/          example setups (simulator.toml: a simulated boat; boat.toml: a real one)
tests/           pytest
demo/            the browser demo (GitHub Pages)
site/            the project page on GitHub Pages
docs/            install, first steps, screenshots
scripts/         install.sh, setup-github.sh
```

## Licence

MIT, © The Logline contributors. Included libraries and map data have licences of their
own: see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Map data © OpenStreetMap
contributors (ODbL), depth data GMRT (CC BY 4.0).
