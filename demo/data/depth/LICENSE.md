# Depth data: GMRT

`gmrt-kiel-bay.*` are made from a grid of the **Global Multi-Resolution Topography
(GMRT) synthesis**, downloaded from the GMRT GridServer with `demo/fetch_data.py`:
the map image, the depth contours, the 3D mesh and a thinned grid for the depth readout.

Licence: [Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/),
per the [GMRT terms of use](https://www.gmrt.org/about/terms_of_use.php). Changes: resampled,
coloured, contoured, thinned (by Logline's import, `src/logline/core/bathy.py`).

Credit: Global Multi-Resolution Topography (GMRT) synthesis, Lamont-Doherty Earth
Observatory, https://www.gmrt.org. Ryan, W. B. F., S. M. Carbotte, J. Coplan, S. O'Hara,
A. Melkonian, R. Arko, R. A. Weissel, V. Ferrini, A. Goodwillie, F. Nitsche,
J. Bonczkowski, and R. Zemsky (2009), Global Multi-Resolution Topography synthesis,
Geochem. Geophys. Geosyst., 10, Q03014, doi:10.1029/2008GC002332. Data DOI:
10.1594/IEDA/100001. Where GMRT has no ship surveys it uses the GEBCO grid (GEBCO
Compilation Group, public domain with attribution).

**Not for navigation** (GMRT's terms say so too).
