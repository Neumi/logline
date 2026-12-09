# Changelog

All notable changes. Versions follow [semantic versioning](https://semver.org); until
1.0, a minor version may change setups and APIs.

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
