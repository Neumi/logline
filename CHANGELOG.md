# Changelog

All notable changes. Versions follow [semantic versioning](https://semver.org); until
1.0, a minor version may change setups and APIs.

## [Unreleased]

- Settings → Data sources: the port of a serial source (and of an Open Echo sonar) can
  be picked from a list of the computer's serial ports, with their descriptions and,
  on Linux, their stable `/dev/serial/by-id` names. Typing a port still works.
- Depth grids are kept on disk as levels and read a piece at a time: importing a large
  grid takes a fraction of the memory (64 million cells: about 150 MB instead of several
  GB) and GeoTIFFs up to 4 GB can be imported (was 200 MB). The depth under the cursor
  now uses every cell of the grid.
- The chart draws depth grids as map tiles, at the detail of each zoom: a large grid shows
  its full detail when zoomed in (before, each grid was one image of at most 2 million
  pixels, and all grids together one of 8 million). Tiles are drawn on first view and kept.
- Depth downloads can be up to 256 million cells (was 16 million). Areas over 16 million
  cells are fetched in pieces, one after the other, and put together into one grid.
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
