# OpenStreetMap change monitor

Watch **areas** (geofences) on OpenStreetMap and be told when contributors edit something sensitive inside them. It replaces the standalone `osm-monitor` script
(same Overpass + history method, now area-based, with in-app alerts and the normal alert e-mail).

## Where things are (read this first)

| Place | Who | What |
|---|---|---|
| **Map -> OSM monitor** (left rail, next to Border scan; the icon is a map pin with signal arcs) | anyone with the **OSM analyst** role, Admin, Super admin | **Left panel = filters and the work.** Header: health badge, the **bell** (alert count: click to open all alerts in the panel), a thin progress bar while a check runs, KPI numbers. Map bar: Difference / Past & Now (+ Blink), Changes, Areas, Clear, All. **Filters** (one block, collapses to one line while a change is open): area + **Add area**, **date selector** (last 24 h / 7 / 30 / 90 days / all stored / *Choose dates* with a start and end day), **kind** (All, Sensitive, Added, Modified, Removed = a tag was added / changed / removed), search, and **sort** (newest, oldest, most moved, editor, object name). **Click any change** (table, map point) and its work opens in the panel: tag changes (filter chips Changes / Added / Modified / Removed / Unchanged), Past/Now pickers, XML compare, all versions, with **‹ › arrows (and the ← → keys) to step to the previous / next change** of the list ("3 of 166") and a Back arrow. **Bottom dock = the tables:** *Changes* (every change of the filters; click a heading to sort), *Changesets*, *Editors*, *Past vs now*, *Watched areas*, and Export CSV / GeoJSON. The dock is open by default and remembers if you close it; drag the panel or the dock to resize. |
| **Administration -> OSM operations** | Admin, Super admin | Running it: **Health** with the **live progress** of a running check (percentage, step, what it is doing, time gone and left, Stop), the checks, the collector, recent runs and areas; **Schedule & storage** (when it runs, retention, size, purge); **Tools** (Scan now, load history, test alert, demo data). A button opens the map panel. |

Nothing is shown in both places. Alert e-mails and old `/#/osm` links open the map panel (on the area named in the link). The pages below describe what each tab does; "the page" means the table under the map unless it says Administration.

## What a person does

**Administration → OSM Border Monitoring → Watched areas.** *Add area*: draw it on the map, upload a GeoJSON / KML / Shapefile, or give an OSM relation id (a whole border or district). Each area can be paused, resumed, removed (your own areas) or opened as *Show its changes*. The old separate "OSM changes" page is gone; everything it did lives on this one page.
Alerts appear in the bell and in *All alerts → OpenStreetMap changes*; one e-mail per check goes to the usual alert recipients (same To/Cc and SMTP as every alert).

## The OSM Border Monitoring page

**Administration -> OSM Border Monitoring** (its own entry in the menu, like Overview) is the border monitor as a native GeoInt page: the same look, theme and components as the rest of the app. It replaces the standalone monitor's separate website, and keeps everything that had.

* **Beacon and KPIs:** a bar that says *Monitor nominal / Warning / High alert* from the alert list, and four cards: total edits, sensitive changes, active contributors, and the pipeline's health verdict.
* **Filters:** region, time range, kind of change (all, sensitive, added, changed, removed) and a search over name, editor, tags and comment.
* **Live map and activity:** every change with a position on a map (Map or Satellite), clustered when crowded, red with a halo when sensitive; click a point to select it, a cluster to zoom in. The list beside it follows the filters.
* **Changes log:** a table with time, object, version, editor, comment, what changed, region and position; export the filtered list as CSV or GeoJSON.
* **Past vs now:** the last 24 hours, 3, 7, 14, 30 or 90 days against the same length of time before them: edits, sensitive, contributors, objects, new objects and moved points with the change in numbers and percent; a day-by-day chart of both periods on one scale; who is editing (now against before); which tags are being changed (added / changed / removed); the biggest moves and the sensitive changes (open any of them).
* **Version history of an object** (the *History* button on any change): every version with who, when, the changeset and its comment; pick **any two versions** as *Past* and *Now* and see the tags side by side (added, changed, removed, same; sensitive tags flagged), how far a point moved (with a small map of both positions, and a flag when it is over 200 m), and the full timeline with the versions GeoInt already knew. An object with a very long history (a border relation edited a thousand times) is answered from its latest versions and says so.
* **Changesets:** the stored edits grouped by changeset (one mapping session): last edit, editor, comment, edits, objects, sensitive count, region. Click one for the full changeset from OpenStreetMap: editor software, source, imagery, bounding box, discussion, how many objects were created / modified / deleted, every object it touched (with a *History* button each, and the ones in your areas marked), and the raw **osmChange XML** (show, copy, save as `.osc`).
* **Editors:** who is editing: edits in the period and in all stored data, sensitive edits, objects, changesets, last edit, regions; a **New** badge marks editors the monitor saw for the first time inside the period; click a name to filter the log to them.
* **Alerts:** the incidents of the last 30 days (sensitive tag change, boundary move over 200 m, bulk edit, a region that could not be read); administrators can send a test alert and clear the list (the bell and the stored edits are kept).
* **Health:** the verdict with its reasons, the checks, the collector, the recent runs and one card per region (see below).
* **More actions** (administrators): *Scan now*, *Load 30 days of history* (quiet, no alerts), *Send a test alert*, and *Show demo data* (seven sample edits for 30 minutes, marked `[DEMO]`, kept apart from the real data and never exported or alerted).

Behind it: `/fortress/osm-monitor/api/*` (health, summary, changes, compare, object history, alerts, exports, actions) with the person's own sign-in and access rules (reading: anyone who may see changes; actions: administrators; a person limited to their own areas sees only those, and can open the history only of objects found in them). The version history is asked of the **collector** (`GET /osm/{kind}/{id}/history` on its control API), because only it talks to OpenStreetMap; answers are kept for ten minutes.

The old standalone page's counts were inflated: it asked Overpass for `out meta center tags`, where the later `tags` drops the metadata, so every row showed version 1, no editor and no changeset, and old objects looked new. GeoInt reads `out meta center`, so editors, changesets, comments and versions are real.

## How it is built

```
 browser ──► frontend ──► backend (web) ──── Fortress `osm` add-on: areas, rules, store, alerts, e-mail
                              ▲   │ asks "run now / health"  (control token)
   /internal/v1/* (collector  │   ▼
   token)  watched areas ◄────┴── ingest (collector)  ──► Overpass + OSM API   (the only part that talks to OSM)
                                   own image, own ledger, no database, no GeoInt data
```

| Part | Where | Does |
|---|---|---|
| Collector | `services/ingestion_service` (`workers/osm_sync.py`, `osm_overpass.py`, `infrastructure/egress.py`) | reads the watched areas from the backend, asks Overpass what changed, reads each object's history, diffs tags, measures node moves, hands every edited version back. No rules, no database. |
| Rules + areas + alerts | `fortress/modules/osm` | `domain/rules.py` (pure), `infrastructure/store.py` (tables `monitoring_osm_*`), `application/service.py` (ingest, grouped alerts, e-mail), `api/routes.py` (person-facing), `api/internal.py` (collector-facing) |
| Alert row | `geoint/modules/alerts` | `create_osm_alert_record`, `send_notice_email`; source `osm_change` |
| Screen | `frontend/fortress/src/osm` | page, add-area dialog, client; alert bell/detail/list know the new kind |

### Rules (what raises an alert)
* **Sensitive tag**: a tag for name (any language), alt/int name, boundary, place, admin_level, disputed*, claimed_by*, military*, barrier* or ISO3166* was added, removed or changed.
* **Displacement**: a *node* moved more than 200 m between two versions (measured per version from the coordinates OSM stores; ways and relations have no per-version position, so they never trigger this).
* **Bulk edit**: one editor made 20 or more edits in one area in one check.
* **Monitor problem**: no area could be read, or only some could.
Alerts are **grouped**: one row per area and rule per check (not one per edit), keyed `osm:<run>:<area>:<rule>`, so the same check delivered twice never alerts twice.
Only edits from the last 48 h alert; older ones are stored as history. A *Load 30 days* run is quiet.

### Network and trust
* The collector is the only part of GeoInt that calls OSM, and it is the only container on the dedicated `ingest-egress` network. (The backend is **not** blocked from the internet by this design: it sits on the normal GeoInt network, which has outbound access for mail and other services. To block it, firewall that network's subnet.) The collector has two networks: `ingest-egress` (internet; nothing else on it) and `ingest-link` (Docker `internal`: no route out; shared only with the backend).
  Its code also refuses any host that is not on its allow-list (the two OSM hosts plus `INGEST_EGRESS_EXTRA_HOSTS`), refuses redirects and plain http to public hosts, caps answer size, paces requests (1/s per host) and retries only 429/5xx/timeouts with back-off.
* The container is read-only, non-root, all capabilities dropped, `no-new-privileges`, pid and memory limited, and holds only its run ledger (a Docker volume).
* **Two secrets, two directions.** `GEOINT_INGEST_TOKEN`: collector → backend (`/internal/v1/*`; empty = refused). `GEOINT_INGEST_CONTROL_TOKEN`: backend → collector (control API; empty = refused). Neither is a user credential; leaking one never exposes users or imagery.
* `/internal/v1` is outside the access guard on purpose (no person signs in there) and is **blocked in the front-end proxy** (`/sidecar/…/internal/` → 404), so it is reachable only on the private network.
* **Moving the collector to a sandbox host or DMZ**: run `services/ingestion_service/compose.yml` there; set `INGEST_DELIVERY_BASE_URL` (the backend's private address), `INGEST_DELIVERY_TOKEN`, `INGEST_CONTROL_TOKEN` there and `GEOINT_INGEST_CONTROL_URL` + both tokens here. Pin the egress network's subnet (`GEOINT_INGEST_EGRESS_SUBNET`) and, if wanted, add a host firewall rule that lets that subnet reach only the OSM hosts; the in-code allow-list already enforces the same list. Use HTTPS between hosts.

## The pipeline heals itself

The check (the `osm_sync` run in the collector) used to stay red until the next 02:30 if a container restart cut it off ("Failed: interrupted by a restart"). Now:
* A run cut off by a restart (SIGTERM, deploy, crash, power) ends as **`interrupted`**, not `failed`, and the collector **queues it again at once** with the same options (a 30-day back-fill resumes as a back-fill). After 4 cut-offs in a row it stops trying, so a run that is killed every time cannot loop.
* A run that really **failed** is retried after 15 min, then 30 min, 1 h ... up to every 6 h, until one works. It does not wait for tomorrow. Every retry reads from the last good check, so nothing is skipped; delivered edits are never doubled (idempotent keys).
* The Health tab says which it is: *"Was cut off by a restart ... It tries again by itself in N min"* is a warning; a real failure (3 or more in a row) is a problem. A banner shows the running check, since when, and whether it resumed an interrupted run; each recent run lists its steps with time and error. Administrators can **Stop the running check** (More actions).
* Stopping the container (`docker stop`) closes the running run honestly as `interrupted` before it exits.

## Operating it
* **Not connected?** The page says so in plain words (no tokens, collector down, token refused). Areas are still saved.
* **Schedule**: `INGEST_OSM_RUN_AT` (default 02:30 IST). Each check reads from two hours before the last success (late-arriving edits), or 26 h on the first run.
* **A newly added area** has no history until the next check reads it from the overlap window; press *Load 30 days* for more. A back-fill re-reads every active area, so on very large areas it may stop at the per-run history budget (`INGEST_OSM_MAX_HISTORY_CALLS`, default 4000 requests) and the run is then reported *partial*; the next day's check still works.
* **Public servers**: the free Overpass and OSM API servers have usage policies. Keep areas reasonable, or point `INGEST_OVERPASS_URL` / `INGEST_OSM_API_URL` at your own mirror.
* **Who sees what**: administrators see every area and every OSM alert. A person limited to their own places sees only the areas they added; the bell rows of OSM alerts have no place, so they show to administrators only (the e-mail goes to the configured recipients).
* CSV cells that start with `= + - @` are written as text (OSM text is public and anyone can write it).

## Part B (not built yet)
The daily OSM *update* (apply the diff to the Live Server data, rebuild tiles) plugs into the same feed: `OsmSyncFeed(update=...)` runs `fetch_diff → apply → rebuild_tiles` first, each optional, so a failed rebuild never stops the monitor. Nothing else changes.

## Tests
`services/ingestion_service` (egress, Overpass source with a fake network, feed, control API), `fortress/tests/test_osm.py` (rules, areas, ingest, grouped alerts, token, routes, CSV safety), `geoint/tests/unit/test_osm_alerts.py` (alert row and list filter), `frontend/fortress/src/osm/osm.test.ts`.
A live check on the dev stack (2026-11-23) ran the real collector against the real Overpass: a 1 km area, 90-day quiet back-fill, 57 edits from 7 editors stored, no alerts. It found that the Overpass query ended `out meta center tags;` (the later `tags` dropped the version/time/editor, so every edit was lost); fixed to `out meta center;` with a test.
An earlier end-to-end check ran the real collector image against a mock OSM server on two pinned networks (one `internal`): area added → collector read it → edits stored → two alerts → second run raised nothing new → quiet back-fill stored without alerts.

## Shape and XML of any two versions

Open a change's **Version history**, pick a *Past* and a *Now* version: below the tag table, **Shape and XML from OpenStreetMap** shows them two ways.

* **On the map:** the past shape (grey, dashed) and the present shape (blue) on one map (Map / Satellite), with a line "N positions unchanged, N new, N gone". A node is a point, a way a line or polygon, a relation the lines of its ways.
* **XML:** the raw OSM XML of both versions compared line by line (`-` only in the past, `+` only now), changed lines only or all, and a download of each.

How it works: the ingestion container asks Overpass for the object *as of the version's own timestamp* (`GET /osm/{kind}/{id}/snapshot?at=...`, proxied as `/fortress/osm-monitor/api/object/{kind}/{id}/snapshot`); the newest version is asked "as of now". Answers are cached 10 minutes. A very large object (a border relation) is drawn as its bounding box and its XML is cut; the screen says so. The public Overpass server can be slow or answer 502 for dated queries: a person waiting gets two tries, then a clear error with *Retry*.


## Live progress of a check
While a check runs, the collector reports where it is: a percentage that only goes forward (reading the areas 0-2 %, asking OpenStreetMap 2-86 %, storing the edits 86-98 %, closing the run 98-100 %), the step, and a one-line detail ("history of object 1,204 of 4,291 ..."). OSM operations shows it like the satellite scan does (bar, steps, time gone, a rough time left once 8 % is done, Stop); the map panel shows a thin read-only bar so analysts can see that data is being updated. A scheduled or self-retried check shows the same.


## Drawing a new area, and the screen at a glance
* **Add area** (filters block, or the Areas tab of the table) opens a form in the left panel and draws on the **main map**: click to place corners (a dashed line follows the cursor and the first corner is highlighted), **Enter**, a **double-click** or a click on the first corner finishes, **Esc** cancels (the first Esc clears the drawing, a second one leaves), **Backspace** undoes the last corner, and once it is closed any corner can be **dragged**. Upload (shown on the map before saving) and OSM relation id are in the same form.
* **First screen of the left panel:** the interactive *What changed* tiles (All, Sensitive, Added, Modified, Removed: click one to filter, the counts are for the whole period), the filters, the most active editors and the biggest changesets.
* **Map points:** clusters show their count, sensitive points have a soft pulsing halo, and hovering a point or cluster shows a small tooltip (what it is, who, when).
* **Resizing:** drag the panel's right edge, the table's top edge, or the round handle where they meet to resize both at once.


## Why a past shape was slow, and what is kept now
Edits, tags and positions of points are in GeoInt's database, but the **outline of a way or relation at a past moment** is not: it is a historical query on OpenStreetMap's public map server, which can take up to a minute or answer "at capacity". So:
* every shape that is read is **kept in the database for ever** (`monitoring_osm_shapes`, keyed by object and version; a version never changes), so each shape is read once, ever; opening it again, stepping with the arrows over a version already seen, or restarting anything is instant;
* after each check the **before and after shapes of the newest 20 sensitive ways and relations** are read in the background and kept (one at a time; it stops after three failures in a row), so the shapes people are most likely to open are already there;
* the **structure change** (nodes or members added and removed, or "same nodes, different order") is shown at once from the XML of the two versions, before any shape arrives;
* a point's positions come from its history and never wait. Settings -> Schedule & storage shows how many shapes are kept; retention deletes the old ones.
