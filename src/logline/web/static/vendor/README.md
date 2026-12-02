# Vendored front-end libraries

Served locally so the UI works without internet (NF-33). Do not edit; replace with
a new release from npm when upgrading.

| Library | Version | License | Files |
|---|---|---|---|
| Leaflet | 1.9.4 | BSD-2-Clause | `leaflet/leaflet.js`, `leaflet.css`, `images/` |
| uPlot | 1.6.31 | MIT | `uplot/uPlot.esm.js`, `uPlot.min.css` |
| Natural Earth (data) | 5.1.2 | public domain | `naturalearth/world-50m.json.gz`: 1:50m `ne_50m_land`, `ne_50m_lakes` (scalerank ≤ 2), `ne_50m_admin_0_boundary_lines_land` (coordinates rounded to 0.001°) and the 1:10m depth bands `ne_10m_bathymetry_*` (0 … 10,000 m, simplified to 0.06°, rounded to 0.01°) from github.com/nvkelso/natural-earth-vector, attributes dropped; `LICENSE.md` |
| Leaflet-Geoman (free) | 2.20.2 | MIT | `leaflet-geoman/leaflet-geoman.min.js`, `leaflet-geoman.css`, `LICENSE` (npm `@geoman-io/leaflet-geoman-free`, sha1 643f9f6c81a170c9486082d0c3dc53a82f72eb3f) |
| occt-import-js | 0.0.23 | LGPL-2.1 (OpenCascade: LGPL-2.1 with exception) | `occt-import-js/occt-import-js.js`, `occt-import-js.wasm`, `license.*.txt` (npm `occt-import-js`, sha1 1916aacd5b228e92da5de631ae048ca152281778): STEP → mesh in the browser, loaded only for a STEP upload (Settings → Objects) |
