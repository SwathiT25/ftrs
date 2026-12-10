# Border scanning, scan operations and map data (Fortress)

Everything here is **administrator-only** (`geoint.scan.*`, `geoint.locations.manage`) except the India outline, which every signed-in
user's map draws. It lives in the Fortress customer module (`services/satellite_imagery_service/fortress/src/fortress/capabilities/borders/`, UI in
`frontend/fortress/src/admin/`) and uses the scan engine through the SDK only.

## Where things are
| What | Where |
|---|---|
| India boundary (full resolution, never simplified) | `services/satellite_imagery_service/fortress/src/fortress/reference/india_boundary.geojson` |
| Land borders (7 neighbours) + India mask | `services/satellite_imagery_service/fortress/src/fortress/reference/border_atlas.geojson` |
| Tile maths (border / India side / other side) | `capabilities/borders/tiles.py` |
| Corridor -> scan targets | `capabilities/borders/planner.py` |
| Operations, run batches | `capabilities/borders/store.py`, routes in `api.py`, permissions in `policy.py` |
| Replaceable layers | `capabilities/borders/reference.py` |
| Admin pages | **Border & region scans**, **Border map** and **Map data** (admin console, group *Scans & data*) |
| Map screen | the **Border scan** panel in the left rail (`frontend/fortress/src/borders/`) |

No GeoJSON lives in `data/` or in a frontend `public/` folder. The packaged files are read-only module resources; a replacement an
administrator uploads is validated and stored in the operations database (the previous one is kept for undo).

## The Border scan panel and the Border map (what the original Border Atlas did, now in the app)
Open **Border scan** in the left rail of the map screen (administrators only), or **Border map** in the admin console (same explorer on a map of
its own). Everything the original `Border_pipeline` page did is there (except placing a sample tile image, which was dropped on request):

* **Borders**: the seven neighbours with their colours and border-tile counts; click to include/leave out, double-click to show one; *Show all*.
* **256 x 256 tile coverage (Z15)**: tiles on the **India side** and on the **other-country side** (steppers, any whole number 0-500), the
  three-part coverage drawn on the map (border / India / other country), and live counts: border, India, other-side and combined tiles, ground area
  in km2, and the one-line summary ("Pakistan: 4,007 border + ... = ... tiles").
* **Map display**: dual-side chevrons, boundary glow, three-part tile grid; hover a border for its name, click to select it.
* **Scan this corridor...** turns the current view into an operation. The **Operations** tab lists the operations with progress, *Run* (dry run
  first), *Edit*, *Targets*, *Show on the map* (draws the scan targets, green = queued before, amber = not yet) and *Delete*.

The counts equal the original page's (a test compares them for every border); the Python port now uses prefix-sum grids, so 500 tiles on both
sides of all borders count in about a second.

## Four kinds of operation
**Border** (a corridor along chosen borders), **Region** (an area you define: a rectangle typed or taken from the map you are looking at, a
circle, or a pasted GeoJSON polygon), **Predefined list** and **New coordinates**. Targets of a border or region are only *planned* when the
operation is made (instant, even for thousands); their scan locations are created the first time a batch is queued. One operation holds up
to 10,000 targets.

## Automatic border / region scanning (password)
Each operation has its own **Automatic** switch (the circular-arrows button). Turning it on asks the administrator's password and takes a
*targets per day* number; from then on the **automatic daily scan** adds that many targets of the operation to every day's run, least recently
scanned first, and starts again when everything has been covered. It only runs while the main automatic daily scan (Scan settings page) is on.
Audit rows: `operation.auto_enable` / `operation.auto_disable` and `auth.confirm`.

## Editing
* **Predefined list**: *Edit* on an operation changes its name and which monitored locations it scans. **New coordinates**: add places or take
  places out (a place taken out stays monitored). **Border**: change the corridor; blocks that stay keep their scan history, blocks that go are
  removed when they were never scanned.
* **Monitored locations** (Locations page): every location, including the original sectors, can be edited (where it is, watch radius). The name of
  an original sector follows its NAS folder and is locked. An administrator's scan area is never undone by a later catalog sync.

## One Administration, no Settings button, plain words
The account menu has one entry, **Administration** (people without admin rights get **Account**); "My account" lives inside Administration.
The map toolbar has **no Settings button** (`chrome.settings: "hidden"` in the customer manifest): everything that was in it is the
**Scan settings** page of Administration, written in plain words: *Scan now* (places + date, missing pictures are downloaded after
asking), *2. Automatic scanning* (the switch with the password, time of day, time zone), *3. Alerts*, and a collapsed *Advanced* part (satellite
connection, stored-picture list, spreadsheet import).

## Map sources
Only two map sources are used: Esri imagery and the deployment's own OSM server (`VITE_OSM_LIVE_SERVER_BASE_URL`). The basemap picker of the
map screen offers just those (`chrome.basemaps: "osm-esri"`), and the **Border map** page (which fills the whole area right of the menu, with a
collapsible panel) switches between *Satellite* (Esri) and *Map* (the OSM server).

## Corridors
`zoom 15` tiles. A corridor around a border = **border tiles** (the border line crosses them) + **India-side tiles** (inside India, within *N*
tiles of a border tile) + **other-side tiles** (outside India, within *M* tiles). *N* and *M* are 0-500. The counts reproduce the original
`Border_pipeline` browser app exactly (`services/satellite_imagery_service/fortress/tests/fixtures/border_counts_from_original_pipeline.json` is its output; a test compares every border).
The default corridor (0 + border + 0) is ~17,000 tiles (~19,700 km²) for all seven borders.

A corridor is cut into square **targets** of `block_tiles` x `block_tiles` tiles (default 6, about 6 km). Each target is a scan location
(source `border`, ids from 1,000,000,001) with a square area of interest, so the normal scan engine acquires and compares it. Border
targets never appear in the monitored list, the timeline or the sector assignments, and the daily/default scan never includes them.

## Operations (the modes)
| Mode | What it scans | Targets |
|---|---|---|
| **Border** | chosen borders (or all) with *N* India-side and *M* other-side tiles | corridor blocks (max 10,000 per operation) |
| **Predefined list** | chosen monitored locations, or all | the locations themselves |
| **New coordinates** | places typed or pasted as `name, lat, lon[, radius_m]` | each becomes a monitored location |

Creating an operation scans nothing. **Run** queues the next batch (default 100, max 500 targets; the ones scanned longest ago first, so
repeated runs sweep the whole operation). **Dry run** shows the batch without queuing. Only one scan can be queued/running at a time.
`POST /fortress/borders/plan` is the dry run for a corridor: tiles, area and number of targets before anything is created.

## Automatic scan: strictly off
The automatic daily scan is the stored setting `enabled` (default off). Turning it **on** asks the signed-in administrator for their own
password (`POST /fortress/scan/auto`, throttled; audit rows `auth.confirm` and `scan.auto_enable`); turning it off never asks. No environment
variable can switch it on, and an "on" no administrator confirmed is switched off at startup. The Scan settings page and *Border & region scans* both
show the switch.

## Changing the boundary files
*Map data* -> **Replace with a file...**. The file must be a GeoJSON FeatureCollection in longitude/latitude (WGS84):
* `india_boundary`: polygons or lines.
* `border_atlas`: one `country_border` feature per neighbour (`CODE`, `COUNTRY`, LineString/MultiLineString) and exactly one `india_mask`
  (Polygon/MultiPolygon). The corridor model is rebuilt from the new file; operations already created keep their targets.

Invalid files are refused with a message and nothing changes. **Back to version N** / **Back to the original** undo a replacement.

## The India outline on the map
`GET /fortress/reference/india-boundary` serves the stored bytes unchanged (ETag, `Cache-Control: private, max-age=3600`); the browser draws it
through `setIndiaBoundaryUrl` (registered by the Fortress UI). nginx may gzip it in transit (lossless) like any JSON.

## Data section (Administration -> Data)

One place for the health of the pictures and for bringing in what is missing. **Ingest reads the NAS only**: it never downloads from a satellite
provider and never writes to the NAS; it re-reads the NAS into the database (the same job as the historical sync) and reports what it found.

* **Health**: places by freshness (up to date, this week, older, none), pictures stored, plain checks (picture archive, NAS connection, places with a
  recent picture, daily check) and the places that need pictures. A running scan shows its live progress at the top of the page.
* **Ingest**: the automatic daily check (default **12:00 AM** in the scan time zone, for the day that just ended; turning it on asks the admin password;
  changing its time or turning it off never asks) and a manual check for a chosen day: all places, places you choose, or one scan operation. A running check
  shows a progress bar; the result lists each place as *added from the NAS*, *not on the NAS yet* or *failed* (the NAS could not be read).
* **By border**: per-border planned / scanned / with pictures / fresh (7 days) coverage and per-operation coverage, with "Check the NAS" for an operation's next targets.
* **By region**: a rectangle, circle or pasted polygon, the monitored places inside it with picture age, and "Check the NAS for these".

API: `GET /fortress/data/summary`, `GET /fortress/data/places`, `GET /fortress/data/borders`, `POST /fortress/regions/analyse`, `POST /fortress/regions/ingest`,
`POST /fortress/operations/{id}/ingest`, `GET /fortress/ingest/status`, `POST /fortress/ingest/auto`, `POST /fortress/ingest/run-now`, `GET /fortress/ingest/checks/{id}`;
audit rows `ingest.auto_enable` / `ingest.auto_disable`. Corridor blocks are not part of the daily check.

## Giving people border areas
Under Regions (group dialog) and Users -> Regions, **Add places by border, by region, or a new place**: *Along a border* lists the monitored places inside the
border area of tiles that gets scanned (the border tiles plus N tiles on the India side and M on the other side, cut into scan targets of the chosen size, or
exactly the targets of a chosen border/region operation). `POST /fortress/borders/places`. It assigns monitored places, not the individual border-scan blocks.
