# Feature check

2026-11-23T09:48:48.488Z against <geoint-host>

26/26 checks passed; server errors (5xx): 0; page script errors: 0; mutations blocked: 0

| Area | Check | Result | Detail |
|---|---|---|---|
| sign-in | SNSF sign-in | pass | signed in |
| sign-in | GeoInt is shown with the map and places | pass | places listed |
| map | a place opens in the Mosaic Timeline | pass | Changji Air Base: 1 date(s) |
| map | Trend analysis loads observations | pass | 3 observations |
| map | Border scan panel opens | pass |  |
| map | alerts list opens | pass |  |
| map | Processing menu offers Change Detection (not run) | pass |  |
| map | Tools menu offers Measure | pass |  |
| api | backend health | pass |  |
| api | customer module and access guard | pass | fortress_sicd (enforce) |
| api | ingestion container is connected and lists its feeds | pass | osm_sync:ready nightlight:not configured imagery_catalog:ready annotations:ready |
| api | OSM monitor reports its collector | pass | collector ok |
| api | alerts and scan status answer | pass |  |
| admin | Administration opens and reports healthy | pass | opened (some item needs attention, see the overview) |
| admin | User management: users, roles, sessions | pass |  |
| admin | Places & regions: places list | pass |  |
| admin | Places & regions: OSM changes page | pass |  |
| admin | Scans & data: scan settings and history | pass |  |
| admin | Scans & data: Data feeds page lists every ingestor | pass | feeds listed with Run now / Dry run |
| admin | OSM Border Monitoring page: beacon, KPIs, filters, map, five tabs | pass | header, KPIs, filters, map and tabs present |
| admin | OSM Border Monitoring: changes log lists real edits with a History button | pass | 17 row(s) |
| admin | OSM Border Monitoring: past vs now compares two periods | pass | Now: Nov 16 - Nov 23Before: Nov 9 - Nov 16 Edits 17 +17 (new |
| admin | OSM Border Monitoring: version history of a real object (past vs now) | pass | history opened with a past/now comparison |
| admin | OSM Border Monitoring: alerts and health tabs | pass | alerts and health render |
| admin | Activity & review: corrections and activity log | pass |  |
| security | no content-security-policy violation on any page | pass |  |
