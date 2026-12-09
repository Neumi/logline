# First steps

This guide assumes Logline is [installed](install.md) and running, and you have
`http://<computer>:5051` open in a browser. Everything below also works in the
[demo](https://neumi.github.io/logline/demo/), with a simulated boat.

> **Not for navigation.** Logline is hobby software. Use it alongside official charts
> and proper equipment, never instead of them.

## Two setups: simulated instruments and your boat

Logline has no simulation mode. It always works the same way: it reads its **data
sources**, decodes what they send and shows it. A config file says which sources to
read, where to keep the data and who may connect, and `logline run -c <file>` picks the
file.

`logline init` writes two of them into `~/logline`:

| | `simulator.toml` | `logline.toml` |
|---|---|---|
| Sources | simulated instruments (GPS, compass, echo sounder, log, wind, AIS, sonar) for a boat sailing a loop off Kiel | your instruments: an NMEA multiplexer on UDP port 10110, a serial port (off until you set it up) |
| Reachable from | this computer only (`127.0.0.1`) | every device on the boat's network (`0.0.0.0`) |
| Data in | `~/logline/data/simulator/` | `~/logline/data/boat/` |

A simulated instrument is a source like any other. It just makes up its NMEA sentences
instead of reading them from a port, and everything after that (navigation, history,
chart) is the same. So you can try Logline before anything is connected, and the
made-up trips never mix with your real ones. You can also mix the two: add a simulated
AIS (`sim-ais`) to your real boat, for example, to see how targets look.

The sources in the file are only the starting point. On the first start Logline copies
them into its data folder, and from then on you change them in the browser
(Settings → Data sources), which is also where you see whether they work. Editing the
file again later has no effect on a setup that has already run; **Export as TOML**
writes the current sources back to a file.

## 1. Connect your instruments

**Settings → Data sources → + Add source.** Each source is one connection, and Logline
works out the values from what arrives:

| Your equipment | Kind | Parser | Typical options |
|---|---|---|---|
| NMEA 0183 multiplexer or Wi-Fi gateway (broadcast) | `udp` | `nmea` | port 10110 |
| NMEA 0183 over TCP (many gateways, OpenCPN, AvNav) | `tcp-client` | `nmea` | host, port 10110 |
| USB-NMEA adapter, GPS mouse | `serial` | `nmea` | `/dev/ttyUSB0`, 4800 baud |
| AIS receiver on USB | `serial` | `nmea` | 38400 baud |
| gpsd (a GPS already used by the computer) | `gpsd` | `gpsd` | localhost:2947 |
| Signal K server | `signalk` | `signalk` | the server's address |
| Open Echo sonar | `openecho` | `openecho` | its serial port |
| Nothing yet | `sim-gps`, `sim-wind`, `sim-ais`, … | `nmea` | a simulated instrument each |

A source shows its state (`ok`, `stale`, `error`), its message rate and parse errors.
**Messages** shows the raw sentences as they arrive, and **Channels** the values decoded
from them. Changes take effect at once and restart only that source.

You can also write sources into `logline.toml` before the first start (see the
comments there and [Two setups](#two-setups-simulated-instruments-and-your-boat)).

## 2. Describe your boat

**Settings → Boat**: length, beam, draft, where the GPS antenna and the depth transducer
are, which source to trust for each value (for example SOG from the GPS, depth from the
echo sounder), and the shallow-water alarm. Draft and transducer
offset matter: Logline shows depth under the keel and the water depth from them.

## 3. Get charts for your area (while you have internet)

At sea, Logline uses only what is on the boat's disk. Prepare at home, under
**Settings → Map & charts**:

- **Depth data**: draw your area and download a depth grid from
  [GMRT](https://www.gmrt.org). You can also import your own GeoTIFF depth grids. You
  get depth colours, contours, a 3D seafloor and the depth under the cursor.
- **Seamarks**: download buoys, beacons, lights with their sectors, harbours and the
  shoreline from OpenStreetMap for the same area.
- **Charts**: put raster charts as `.mbtiles` files into `<data folder>/charts/`. KAP
  and S-57/S-63 files are recognised but not drawn yet. Convert them to MBTiles for now.
- **Overlays** from QGIS (GeoJSON, Shapefiles, tile sets) for anything else.

The world map underneath is built in, so Logline never needs online map tiles.

## 4. On the water

- **Chart**: **F** follows the boat, **R** is a ruler, **W** places a waypoint, **N**
  draws a route, and **P** shows or hides the side panel. The red button is MOB: it marks
  your position and navigates back to it.
- **Go somewhere**: right-click (or long-press) on the chart, or click a waypoint or
  route. The side panel then shows DTW, BTW, XTE, VMG and ETA.
- **Instruments**: pages of windows you arrange yourself with **Edit windows**, one
  layout for sailing and another for navigating, for example.
- **History**: click any channel to plot it, drag across a plot to zoom in. **Copy
  link** shares exactly that view.
- **Sonar**: the echogram of an Open Echo sonar with range and gain.

## 5. After the trip

- **Routes → Export all as GPX** for OpenCPN, Navionics, Garmin and others. GPX files
  from them can be imported too.
- On the chart, **save the track** of the last hours to keep it on the map.
- Replay a day: `logline run -c ~/logline/logline.toml --replay ~/logline/data/boat/raw --speed 10`
  plays the raw logs back through Logline, ten times faster.

## Where things are kept

All in the data folder (`~/logline/data/boat/` after `logline init`): `settings/`
(sources, navigation, with previous versions), `records.sqlite` (waypoints, routes,
drawings, tracks: every change can be undone), the history database and `raw/` (the raw
logs). Back up this folder and you have everything.
