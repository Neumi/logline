# Charts for the browser demo

Empty on purpose: the demo's background is OpenStreetMap with OpenSeaMap seamarks,
loaded online. Charts put here are shown on top of it, as the server shows chart files.

## Adding a chart

1. Only charts you may **redistribute**: they end up on a public website. Fine: US NOAA
   charts (public domain), your own surveys, maps under an open licence. Not fine:
   official charts of most hydrographic offices (e.g. the German BSH), commercial
   charts, screenshots of chart apps.
2. Cut it into XYZ tiles (256 px, web mercator), e.g. with QGIS (Generate XYZ tiles) or
   `gdal2tiles.py --xyz`, and put them in `charts/<id>/{z}/{x}/{y}.png`.
3. List it in `charts.json`:

```json
{
  "charts": [
    {
      "id": "noaa-12345",
      "name": "NOAA 12345 (example)",
      "minzoom": 8,
      "maxzoom": 15,
      "bounds": [-76.6, 38.9, -76.3, 39.4],
      "tile_format": "png",
      "attribution": "NOAA Office of Coast Survey",
      "license": "public domain",
      "source": "https://charts.noaa.gov/"
    }
  ]
}
```

`bounds` is west, south, east, north. `attribution` is shown on the map. Keep the
repository small: a few zoom levels of a small area.
