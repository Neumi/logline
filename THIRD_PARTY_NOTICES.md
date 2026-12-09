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

## Map data in the repository (browser demo only)

Data for Kiel Bay, downloaded once with `demo/fetch_data.py` (by the same code the
server uses for its downloads) and committed so the demo works without downloading
anything. The licences cover these data files only.

| What | Licence | Where | Attribution shown on the map |
|---|---|---|---|
| [GMRT](https://www.gmrt.org) depth grid (Global Multi-Resolution Topography, Lamont-Doherty Earth Observatory; GEBCO where there are no ship surveys): map image, contours, 3D mesh, thinned grid | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) ([terms](https://www.gmrt.org/about/terms_of_use.php)) | `demo/data/depth/` (`LICENSE.md`, with the citation) | depth GMRT (CC BY 4.0) |
| [OpenStreetMap](https://www.openstreetmap.org) seamarks, shoreline, harbours, fairways (an extract) | [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) | `demo/data/seamarks/` (`LICENSE.md`) | © OpenStreetMap contributors |

Both are **not for navigation**.

The screenshots in `docs/images/` (used by the README and the project site) show this
data as rendered by Logline, with the same attribution on the map.

## Loaded online by the browser demo, if chosen

Under Settings → Map & charts the demo offers OpenStreetMap's standard tiles as a map
background (the default is the built-in world map, as on the server). They are then
loaded by the visitor's browser from OpenStreetMap's servers, not copied anywhere.

| What | Licence / terms | Attribution shown on the map |
|---|---|---|
| [OpenStreetMap](https://www.openstreetmap.org) standard tiles (`tile.openstreetmap.org`) | data: [ODbL 1.0](https://opendatacommons.org/licenses/odbl/); tiles: [CC BY-SA 2.0](https://creativecommons.org/licenses/by-sa/2.0/); use under the [tile usage policy](https://operations.osmfoundation.org/policies/tiles/) | © OpenStreetMap contributors |

The OSM tile servers are run by volunteers for light use; the demo only loads them when
a visitor picks them.

## Charts in the repository

`demo/data/charts/` is empty. Charts added there must be free to redistribute (e.g. US
NOAA charts, public domain); their licence and attribution go into
`demo/data/charts.json` (see `demo/data/README.md`). Official charts of most
hydrographic offices (e.g. the German BSH) may not be redistributed.
