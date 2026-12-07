# Third-party software and data

Logline's own code is under the MIT licence (`LICENSE`). It includes, or loads, the
following works of others. Their licence texts are kept next to the files.

## Included in this repository

| What | Version | Licence | Where | Used by |
|---|---|---|---|---|
| [Leaflet](https://leafletjs.com) | 1.9.4 | BSD-2-Clause | `src/logline/web/static/vendor/leaflet/` (`LICENSE`) | server and demo |
| [Leaflet-Geoman (free)](https://github.com/geoman-io/leaflet-geoman) | 2.20.2 | MIT | `src/logline/web/static/vendor/leaflet-geoman/` (`LICENSE`) | server and demo |
| [uPlot](https://github.com/leeoniya/uPlot) | 1.6.31 | MIT | `src/logline/web/static/vendor/uplot/` (`LICENSE`) | server and demo |
| [Natural Earth](https://www.naturalearthdata.com) land, lakes, borders and depth bands | 5.1.2 | public domain | `src/logline/web/static/vendor/naturalearth/` (`LICENSE.md`) | server and demo |

The Python server's dependencies (FastAPI, Uvicorn, pydantic, httpx, websockets, and
optionally pyserial-asyncio) are installed by pip, not included here; all are under
MIT, BSD or Apache-2.0 licences.

## Loaded online by the browser demo only

The real Logline uses no map data from the internet (offline charts only). The demo
(`demo/`) shows online map tiles so it works without any chart files in the repository.
They are loaded by the visitor's browser straight from their servers and are not
copied into this repository or the built site.

| What | Licence / terms | Attribution shown on the map |
|---|---|---|
| [OpenStreetMap](https://www.openstreetmap.org) standard tiles (`tile.openstreetmap.org`) | data: [ODbL 1.0](https://opendatacommons.org/licenses/odbl/); tiles: [CC BY-SA 2.0](https://creativecommons.org/licenses/by-sa/2.0/); use under the [tile usage policy](https://operations.osmfoundation.org/policies/tiles/) | © OpenStreetMap contributors |
| [OpenSeaMap](https://www.openseamap.org) seamark tiles (`tiles.openseamap.org`) | data from OpenStreetMap (ODbL); tiles CC BY-SA | seamarks © OpenSeaMap contributors |

The OSM tile servers are run by volunteers for light use. The demo is a small test
site: if it ever gets heavy traffic, switch it to a tile provider meant for that (see
`demo/README.md`).

## Charts in the repository

`demo/data/charts/` is empty. Charts added there must be free to redistribute (e.g. US
NOAA charts, public domain); their licence and attribution go into
`demo/data/charts.json` (see `demo/data/README.md`). Official charts of most
hydrographic offices (e.g. the German BSH) may not be redistributed.
