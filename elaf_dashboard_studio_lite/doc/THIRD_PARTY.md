# Third-party components

| Component | Version | License | Files | Source |
|---|---|---|---|---|
| Apache ECharts | 5.5.1 | Apache License 2.0 | `static/lib/echarts/echarts.min.js`, `LICENSE`, `NOTICE.txt` | https://cdn.jsdelivr.net/npm/echarts@5.5.1/dist/echarts.min.js (downloaded once on 2026-12-05) |

* SHA-256 of `echarts.min.js`: `e84270bd0cd5bdf60fefc26d00c2a391cb2e81f4d26a7a9ee16185a54773a3cf` (1,030,855 bytes, header `version="5.5.1"`).
* The file is shipped unchanged with the module and loaded lazily from the module's own static path
  (`/elaf_dashboard_studio_lite/static/lib/echarts/echarts.min.js`) the first time a dashboard opens.
  No file is loaded from a CDN at run time.
* The Apache-2.0 `LICENSE` and `NOTICE` (as `NOTICE.txt`) files of ECharts sit next to the library, as the license requires.
* Charts are mirrored for right-to-left languages through ECharts options (inverse category axes,
  value axis on the right, legend aligned right); no change to the library.
* No world map (GeoJSON) is shipped: the Pro "By country" item is a ranked bar chart.
