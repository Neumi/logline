# Changelog

All notable changes. Versions follow [semantic versioning](https://semver.org); until
1.0, a minor version may change setups and APIs.

## [Unreleased]

- Settings → Data sources: the port of a serial source (and of an Open Echo sonar) can
  be picked from a list of the computer's serial ports, with their descriptions and,
  on Linux, their stable `/dev/serial/by-id` names. Typing a port still works.
- Browser demo: the Web Serial source's port has the same list: the ports this browser
  may use, and "Allow another port…", which opens the browser's port chooser.

## [0.1.0] – 2026-12-09

The first public release.

- Chart with the boat, track, AIS targets (CPA/TCPA), range rings, ruler and MOB.
- Offline depth data (GMRT download, GeoTIFF import): colours, contours, 3D seafloor,
  depth under the cursor. Offline seamarks and shoreline from OpenStreetMap.
  MBTiles charts and GIS overlays.
- Instruments in windows you arrange yourself; routes and waypoints with DTW, BTW,
  XTE, VMG and ETA; GPX import and export.
- History of every value (SQLite), raw logs and replay.
- Sources: NMEA 0183 and AIS over serial, TCP or UDP, gpsd, Signal K, Open Echo sonar,
  simulators for every instrument.
- Browser demo on GitHub Pages, with Web Serial for a real device.
- `logline init`, an install script, Docker images and GitHub releases.
