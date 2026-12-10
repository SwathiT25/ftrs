# change_pixel – BBOX heat-map change detection

Current method (the only one used by the Change Detection page), everything computed inside the selected BBOX:
1. nights that are mostly cloud (confident cloud mask) are eliminated ("Fully cloudy"), usable night = at most 10 % cloud in the box
2. every usable night is a heat map of pixel radiance: black = no light (< 1 nW), green = low, yellow = average, red = peak (scale fixed from the box's first clear night)
3. each night's peak intensity is stored (dashboard table "Peak Intensity per Night")
4. a box that is >= 2x brighter than the other clear nights is FLAGGED with its quality-mask / cloud-mask summary
5. change = after minus before (previous clear, unflagged night, <= 7 days apart): new peak light, new light, lost light, pattern change

| Script | Role |
|---|---|
| `01_grid.py` | fixed 742 m cell grid per night (50 km context per monitored site) |
| `02_quality.py` | night / twilight / quality flags |
| `03_masks.py` | cloud mask + thermal masks (MOD/IMG) |
| `13_heat.py` | heat maps, peak table, flags, alerts, dashboard feed (`outputs/change_pixel/region_alerts.json`) |

Thresholds: `config.py` (HEAT_*). Run: `../../common_venv/bin/python 13_heat.py`.
UI: `ui/pixel_change.js` (map, timeline chips, Spike Telemetry text) and `ui/change_dashboard.js` (counters, Intelligence Hub, Peak Intensity table).

`_old_method/` (here, in `data/change_pixel/_old_method/` and `outputs/change_pixel/_old_method/`) holds the REMOVED earlier method (tile normalisation, 30-night baseline, z-score, 3-of-5 confirmation, hysteresis, alert states, validation). Nothing there is used any more; it is kept only so it can be restored.

## User-drawn AOIs (Change Detection > Custom Draw)

| What | Where |
|---|---|
| registry | `data/aoi_monitors.json` (`aoi_monitor.py` in `service/jpss_live` reads / writes it; `config.aoi_entries()` here) |
| on-demand build | `aoi_build.py --id aoi-xxxxxxxx` = `01_grid` -> `02_quality` -> `03_masks` -> `13_heat` for this one region (progress in `data/aoi_build/<id>.json`) |
| output | `outputs/change_pixel/heat/<id>_aoi.json` and `heat/<id>/aoi/<night>.png`: the box is the AOI's bounding rows / columns, pixels outside the drawn outline are left out |
| alerts | **none for a draft** (a freshly drawn area). When the user adds it as a daily monitor (`POST /api/v1/aoi/monitors`) its heat step is rebuilt with alerts and `monitor = true` puts it into `config.monitored_regions()`, so the daily chain (`01_grid`, `03_masks`, `13_heat` without `--regions`) keeps it up to date and `region_alerts.json` carries its alerts under the monitor's name |
| size | the cached grid is 100 km wide: the longest side of an AOI must be at most 96 km, at least 1.5 km² |
| removal | `DELETE /api/v1/aoi/monitors/<id>` removes the registry entry, its files and its alerts |
