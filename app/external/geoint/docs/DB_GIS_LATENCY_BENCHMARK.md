# GeoInt Data Layer Benchmark: which database for 200+ users (and growth)?

*Vector part measured 2026-11-15 on GeoInt development data; extended 2026-11-21 with **200 / 400 / 800 virtual users**, **10x more data**, **GeoInt's own code under load** and **real NAS reads**. Part II (raster / NAS serving) follows the database part.*


**Contents:** [0 Verdict](#0-the-verdict-read-this-first) · [1 What was tested](#1-what-was-tested) · [2 Environment](#2-environment-and-safety) · [3 Data](#3-the-data) · [4 Method](#4-method) · [5 Compatibility](#5-compatibility-findings) · [6 Results](#6-results) (single user 6.2 · many users 6.9-6.10 · **GeoInt's own wiring 6.11** · 10x data 6.12 · NAS 6.13 · **why ShaktiGIS is slower 6.14**) · [7 Strengths and weaknesses](#7-strengths-and-weaknesses-of-each-stack) · [8 Recommendation](#8-recommendation) · [9 Limits](#9-limits-of-this-benchmark-what-it-does-not-tell-you) · [10 How to repeat](#10-how-to-repeat-it) · Part II raster / NAS (11-15)

**How to read the numbers.** *p50* = the typical request (half are faster); *p95* = the slow one in twenty, which is what a user remembers; *p99* = the slow one in a hundred. *Users with think time* = people who ask, read for about 3 s, and ask again (N users offer about N/3 requests/s), unlike a "hammer" test that fires requests back to back. *Pass* = p95 at or below 500 ms with no errors. *One client process* is about how GeoInt itself runs (one Gunicorn worker). Bold in a table = best of that row. Where a number is an estimate or an interpolation it says so.

---

## 0. The verdict (read this first)

### 0.0 The five stacks that were compared

| Id | Stack | What it is here |
|---|---|---|
| **A0** | DuckDB as GeoInt is today | Polygons stored as WKT text, no spatial index, Shapely parsing in Python |
| **A1** | DuckDB + Spatial extension | Polygons stored as native `GEOMETRY`, R-tree spatial index, `ST_AsGeoJSON` in SQL |
| **B** | ShaktiDB + ShaktiGIS 0.2.0 | PostgreSQL 18 fork with the Rust-based ShaktiGIS GiST index, client-server database |
| **C** | ShaktiDB + ShaktiGIS + GeoServer 2.26.0 | GeoServer in front, serving WFS/WMS, with a compatibility SQL shim |
| **Ref** | PostgreSQL 18 + PostGIS 3.7.0dev | Baseline mature spatial engine (a development build: use a release in production) |

### 0.1 Final verdict for 200+ users and more

| Question | Answer |
|---|---|
| **Best database for 200+ users and growth** | **PostgreSQL + PostGIS (Ref).** The only stack that served **800 users at p95 264 ms** (255 of 267 requests/s, 4 client processes) and that kept 200 users at p95 183 ms with **10x more data**. It also has 20x the write throughput (2,276 vs 115 commits/s at 16 writers), many processes and replication. |
| **Best step to take now (no new service)** | **A1: DuckDB + Spatial.** Holds **200 users at p95 237 ms** (and 316 ms with 10x more data) as GeoInt runs it: one process. Its ceiling lies between the 200 users that pass and the 400 that fail (p95 1.7 s), **roughly 250-300 users** (an interpolation: it was not tested at 300), because one process is one process. |
| **ShaktiDB + ShaktiGIS (B)** | **Not ready for the map workload.** Fails the 200-user test (p95 6.6 s, 8.6 s even with 4 client processes and 64 connections): its server is pinned at 100% CPU because every window query costs 5-6x PostGIS. **Why (section 6.14, measured):** it uses about **12 microseconds of CPU for every polygon it touches, even for a bounding-box test where PostGIS needs 0.7**, and its validity check is 70x slower. It is the same PostgreSQL underneath (reading rows costs the same); the difference is inside the spatial extension. Excellent at keyed and point queries, so keep it for what it already does; re-test every release. |
| **GeoServer (C)** | **Never in the interactive path.** 21 requests/s ceiling; at 50 users already p95 1.5 s; at 200 users p95 12.9 s. |
| **DuckDB as it is today (A0)** | **Fails at 50 users** (p95 19.8 s). The 200-user result is 4.5 requests/s completed. |
| **The biggest risk is not the engine** | GeoInt's own code path serialises *all* database work behind one process-wide lock. Measured with GeoInt's real functions: **about 4 requests/s** whenever a quarter of the requests are trend pages, **about 35 requests/s** without them. That caps today's backend at roughly **10-100 users whichever engine is under it** (section 6.11). Fix this first. |

### 0.2 Evidence at a glance: the map screen with 200 real users

Each virtual user asks for something (review layer 50%, map window 30%, click 20%), reads it for about 3 seconds, asks again; 200 users offer about 67 requests/s. p95 is what a user occasionally feels; **pass = p95 at or below 500 ms, no errors**. Every engine was run alone on the host. Single client process unless written otherwise (one process is also how GeoInt runs: one Gunicorn worker).

| Stack | Done (req/s) | p50 ms | p95 ms | Pass at 200 users? | At 400 users | At 800 users |
|---|---:|---:|---:|:---:|---|---|
| A0 DuckDB as today | 4.5 | 14,596 | 79,107 | **no** | p95 127,228 | not run |
| **A1 DuckDB + spatial** | 50.4 | 10.2 | **237** | **yes** | p95 1,674 (no) | p95 6,944 (no) |
| B ShaktiDB + ShaktiGIS | 33.5 | 1,190 | 6,555 | **no** | p95 9,201 | p95 24,743 |
| C GeoServer on ShaktiGIS | 14.0 | 5,385 | 12,916 | **no** | p95 26,507 | not run |
| **Ref PostGIS, one process** | 51.0 | 2.5 | **187** | **yes** | p95 914 (no, client-bound) | p95 7,723 (client-bound) |
| **Ref PostGIS, 4 client processes** | 69.2 | 1.9 | **176** | **yes** | **p95 175, 136 req/s** | **p95 264, 255 req/s** |
| B ShaktiGIS, 4 client processes, 64 connections | 49.0 | 73 | 8,625 | **no** | p95 12,531 | p95 22,698 |

How to read the two PostGIS rows: with one client process the *client* (Python building multi-megabyte GeoJSON bodies) becomes the limit near 50 requests/s, exactly as it does for DuckDB in GeoInt's single worker. Spread over 4 processes the PostGIS *server* serves the full load (its CPU peaked at 366-478% of 800% available). ShaktiDB's server, in contrast, was at 834% (all 8 CPUs) with the same load: it is genuinely server-bound.

### 0.3 With 10x more data (1,135,810 polygons)

| | A1 DuckDB + spatial | B ShaktiGIS | Ref PostGIS |
|---|---:|---:|---:|
| 200 users, p95 | **316 ms (pass)** | 12,573 ms (fail) | **183 ms (pass, 4 processes)** |
| Map window ~4 km, p50 | 8.8 ms | 33.9 ms | 7.6 ms |
| Map window ~40 km, p50 | 42 ms | 223 ms | 37 ms |
| Spatial index size | (inside a 1.18 GB file) | **352 MB**, built in **57.8 s** | **46 MB**, built in **2.4 s** |
| Whole-table aggregate (changed area per place), p50 | 7.9 ms | 209 ms | 189 ms |

### 0.4 What to do, in order

1. **Now (days): fix the wiring, then add the spatial index.** The wiring is the dominant limit (section 6.11): read-only database calls should not queue behind one global lock (DuckDB cursors in one process served 200 users at p95 237 ms in this benchmark); the trend cache holds 8 places and is dropped by any write; the trend page recomputes polygon unions under the lock. Then store polygons as `GEOMETRY` with an R-tree (map window 1,642 -> 7 ms, click 16.9 -> 0.6 ms) and remove the duplicated polygons.
2. **When any of these becomes true: move the shared store to PostgreSQL + PostGIS (a release build).** Sustained **more than about 250 concurrent users**; a second backend process or high availability is needed; more than **about 100 writes per second** (DuckDB commits at about 115/s, flat with writers); reporting jobs that must read while the application writes. Keep DuckDB for analytical exports if wanted.
3. **Keep ShaktiDB where it is** (users and access data) and **re-run this benchmark on each ShaktiGIS release** (one command, section 10). It becomes a candidate for the map store when its window queries are within 2x of PostGIS, `ST_DWithin` uses the index, and its GiST is no longer 7-16x larger.
4. **Do not put GeoServer in front of the map calls.** Use it only if an outside GIS tool needs WMS/WFS.

### 0.5 The same numbers for a single user (the first benchmark)

| | Today (DuckDB, polygons as text) | **DuckDB + spatial (recommended)** | ShaktiDB + ShaktiGIS 0.2.0 | + GeoServer in front |
|---|---:|---:|---:|---:|
| Review layer of one scan (small / large), p50 | 4.0 / 12.6 ms | 2.8 / 2.9 ms | **0.3 / 2.2 ms** | 22.7 / 49.2 ms |
| Polygons in a ~4 km map window, p50 | 1,642 ms | **7.0 ms** | 49.7 ms | 186 ms |
| Polygons in a ~40 km window, p50 | 1,493 ms | **34.0 ms** | 233 ms | 629 ms |
| Which place is under a click, p50 | 16.9 ms | 0.6 ms | **0.2 ms** | 21.6 ms |
| Spatial join (polygons inside 5 places), p50 | 1,152 ms | 805 ms | **14.1 ms** | n/a |
| Map-screen request mix, 16 users: requests/s | 9.9 | **198** | 62.6 | 21.2 |
| Map-screen request mix, 16 users: median / p95 ms | 78.8 / 6,411 | 46.4 / **258** | **2.5** / 1,615 | 99.0 / 3,562 |
| Single-row commit (1 writer) | 12.7 ms | 12.0 ms | **2.9 ms** | n/a |
| Commits per second with 16 writers | 110 | 115 | **722** | n/a |
| New services to run | 0 | 0 | a database server | database + GeoServer (JVM) |

Bold = best of the four columns. The numbers are medians of single-client runs, except where "users" is written. The reference engine **PostgreSQL + PostGIS** (not one of the three stacks asked about; it was added to show what a mature spatial engine does on the same data) is in the full tables below: it beats ShaktiGIS on every spatial query, and it is the reason the ShaktiGIS conclusions can be trusted rather than blamed on the test.

### 0.6 NAS note (Part II)

Stored mosaics are **small today** (mean 3.1 MB, p90 5.4 MB, maximum 59 MB in a 600-file sample; none above 100 MB), but the NAS link tops out at **about 85-110 MB/s whatever the number of readers** (measured, section 6.13), so waits grow linearly with concurrent readers and with picture size. Tile serving (COG + tile endpoint + cache) is the right design for larger areas; its latency figures in Part II are design estimates, not measurements.


### 0.7 Questions people ask

**"ShaktiGIS is built in Rust and ShaktiDB is PostgreSQL. Isn't it as fast as PostGIS, or faster?"** It is the same PostgreSQL (reading rows, joins on keys and point lookups were as fast or faster), and the Rust code *can* be fast. Today it is not, in the one place that matters for a map: touching many polygons. Measured on one core with no index, ShaktiGIS spends about 12 microseconds of CPU per polygon on any spatial operator, PostGIS about 0.7 for a bounding-box test (section 6.14). A language does not decide that; the algorithms and years of tuning do (PostGIS stores each polygon's bounding box in its header and the GEOS library has been optimised for about 20 years; ShaktiGIS is version 0.2.0).

**"Then why not keep DuckDB for everything?"** It is the right step *now* (A1 held 200 users at p95 237 ms) but it is one process behind one lock: it fails the 400-user test, commits about 115 writes/s whatever the number of writers, and a second backend process cannot open the same file.

**"Will changing the database make GeoInt fast?"** Not by itself. GeoInt's own code serialises all database work behind one lock, so today's backend completes about 4-35 requests/s on *any* engine (section 6.11). Fix that first.

**"Is the PostGIS build safe to use?"** The benchmark used a development build (3.7.0dev), the only PostGIS 18 image available offline. Deploy a released PostGIS; re-run the benchmark on it (one command) to confirm.

**"Why not GeoServer?"** It parses and re-serialises every request: 22-91x the latency of asking the database directly, about 21 requests/s at best, fails at 50 users. It is for outside WMS/WFS consumers, not for GeoInt's own map.

---

## 1. What was tested

You asked for three setups, all on the **same data that GeoInt holds**, measured live:

| # | Stack | What it is here |
|---|---|---|
| A | **DuckDB only** | Two variants: **A0 "as GeoInt is today"** (a copy of the real GeoInt database file, queried the way GeoInt's code queries it: polygons stored as WKT text, no spatial index, Python/shapely builds the GeoJSON) and **A1 "DuckDB + spatial"** (same rows, polygons stored as `GEOMETRY`, R-tree and ART indexes, DuckDB's spatial extension). |
| B | **ShaktiDB + ShaktiGIS** | `shaktigis-runtime:eval`: ShaktiDB 18.4.1.0 (PostgreSQL 18.4) with the `shaktigis` 0.2.0 extension (Rust, GiST index), queried over TCP from a client container. |
| C | **ShaktiDB + ShaktiGIS + GeoServer** | GeoServer 2.26.0 (WFS and WMS) reading the same ShaktiDB through GeoServer's PostGIS data store. This needed a small SQL compatibility shim (section 5.3). |
| ref | **PostgreSQL 18 + PostGIS** (and GeoServer on it) | A reference, not a candidate: it shows what is achievable with a mature engine, so that "slow" can be told apart from "this machine/test is slow". It is a PostGIS **3.7.0dev** build (the image `postgis/postgis:18-master`, the only PostGIS 18 image available offline), i.e. a development version. |

"Real time" here means: real engines, real network hops between containers, real requests of the kind the GeoInt screens make, many clients at once, no mocked data and no caching tricks. It does **not** mean the full GeoInt application was driven through a browser; the data layer was measured directly so that the three stacks could be compared like for like.

## 2. Environment and safety

* **Host:** Intel Xeon 6740E, 96 cores, 125 GB RAM, Linux 6.8, Docker 29.4.3. **The host is shared with many other services** (load average 8 to 17 during the runs), so absolute numbers carry some noise; every engine was exercised alone and in the same order, and a second full run reproduced the first within a few percent (section 4.6).
* **Isolation:** a separate Docker network `geoint-bench-net` (subnet pinned to 172.16.246.0/24), containers `geoint-bench-*`, ports bound to 127.0.0.1 only, CPU and memory caps on every container (database servers 8 CPUs / 16 GB, GeoServer 8 CPUs / 10 GB with a 6 GB heap, client 8 CPUs / 16 GB). **Production (:8096) and the dev stack (:8196) were not touched**; the data came from a **copy** of the dev DuckDB file (DuckDB allows only one process on a file, so the running dev backend could not be shared anyway). No scan, download or Planet call was made.
* **Versions:** DuckDB 2.0.0 + spatial extension (the version GeoInt runs), ShaktiDB 18.4.1.0 / shaktigis 0.2.0, PostgreSQL 18.4, PostGIS 3.7.0dev (GEOS 3.15.0dev, PROJ 9.9.0), GeoServer 2.26.0 (GeoTools 32), Python 3.12, psycopg 3.3.9, requests 2.32.5.
* **Server settings:** both PostgreSQL-family servers were given **identical settings** for the final run (shared_buffers 2 GB, effective_cache_size 6 GB, work_mem 16 MB, maintenance_work_mem 512 MB, random_page_cost 1.1, max_wal_size 4 GB, checkpoint_timeout 15 min, `synchronous_commit = on`, parallel workers per gather 2, JIT on). The first pass had not done this (section 4.5).
* **Clients** ran in their own container on the same Docker network (container-to-container, no host-loopback proxy in the path). The DuckDB variants run **inside** that client container (DuckDB is embedded, there is no server hop, exactly as in GeoInt's backend).

## 3. The data

Taken from the real GeoInt master database (the dev copy of the production backup of 2026-11-14), unchanged:

| Table (benchmark name) | Rows | What it is |
|---|---:|---|
| `change_features` | **113,581** polygons | every changed-area polygon: 42,695 from `monitoring_change_features` + 70,886 from the older `change_features`; 10,923 scan results ("runs"); 574 + 89 places |
| `places` | 1,310 | active places with their area (circle polygons) |
| `change_runs` | 4,431 | one row per comparison (dates, changed area, percentages) |
| `scan_items` | 1,635 | scan history rows |
| `imagery_runs` / `imagery_tiles` | 69,522 / 64,573 | stored pictures; each tile also gets its footprint as a polygon so "which pictures cover this window" is a spatial question |
| `alerts` | 795 | alerts |

Polygons: 97% `POLYGON`, 3% `MULTIPOLYGON`, 0 invalid; WKT length 135 to 40,079 characters (mean 1,106); coordinates in WGS 84 over India's northern border (lon 72.5-103.5, lat 27.1-43.9). A scan result has a median of 3 polygons, a 95th percentile of 48 and a maximum of 449 in the newer table.

**A finding about the data itself (independent of any engine):** the same scan results are stored **twice** in GeoInt. **3,406 scan results have their polygons in both** the old `change_features` table and the newer `monitoring_change_features` table (19,793 polygons in the newer copy, **48,983** in the older copy of those same runs: the two copies disagree on how many polygons a result has). Reading a review layer returns whichever copy the code asks for, so the answer can differ by table, and the database carries about 2.5x more polygon rows than it needs. This is worth cleaning up whatever engine is chosen.

Loaded into every engine from the same CSV exports, so that all four engines hold the same rows (the correctness check in 6.1 verifies it).

## 4. Method

### 4.1 Workloads (what the GeoInt screens ask of the data layer)

| Id | What is asked | How each engine answers |
|---|---|---|
| **W1** | The review layer of one scan result (all its polygons as GeoJSON). Three sizes: 1-5, 6-50, over 50 polygons. This is `GET /fortress/change-runs/{id}/geojson`, GeoInt's most used geometry call. | A0: GeoInt's own code path (SQL by run id, `shapely.wkt.loads` per polygon, `json.dumps`). A1 / B: `ST_AsGeoJSON(geom)` in SQL, GeoJSON assembled by string splicing. C: WFS `GetFeature` with `CQL_FILTER`. |
| **W2** | All changed polygons in a map window (about 4 km, 40 km, 400 km wide), capped at 5,000. A capability GeoInt does **not** have today because there is no spatial index. | A0: parse every stored WKT and test it (no index). A1: R-tree. B: GiST (`geom && env AND ST_Intersects`). C: WFS `bbox` + `count`. |
| **W3** | Which place contains this point (a map click), and **W3b** the nearest places within 0.25 degree. | A0: parse the area GeoJSON of all 1,310 places. A1/B: spatial index. C: WMS `GetFeatureInfo` on the places layer (a real click request). |
| **W4** | How many stored picture tiles cover a window. | A0: tile arithmetic from z/x/y. A1/B: spatial index on tile footprints. C: WFS `resultType=hits`. |
| **W5a/b/c** | Analytics: changed area per place (aggregate over all polygons), top places by changed area in the last 90 days (join), and a **spatial join** (all polygons that intersect each of 5 places). | SQL in each engine; GeoServer does not do analytics (n/a). |
| **W6** | Scan history of a place (three-table join, 50 rows): the Administration page that was just added. | SQL in each engine. |
| **WMS** | A 768x512 server-drawn PNG of a window, GeoServer only. | What GeoServer is for; shown separately. |
| **Mixes** | Concurrency: "map screen" mix = 50% W1, 30% W2 (4 or 40 km), 20% W3. "Whole application" mix = 35% W1, 20% W2, 15% W3, 20% W6, 10% W5b. | Same requests, same order for every engine. |
| **Writes** | One-row inserts committed one at a time (like recording an alert or a scan item), with 1, 4 and 16 writers. | `INSERT` + commit in each engine. |

### 4.2 Request sets

All request sets were drawn **once** from the data with a fixed seed (`samples.json`) so every engine answers exactly the same requests: 200 scan results (80 small, 80 medium, 40 large; drawn from the 8,300 / 2,325 / 298 of each size), 200 map windows centred on real polygons (80 small, 80 medium, 40 large), 200 click points (100 on places, 100 random), 150 places, 20 sets of 5 places.

### 4.3 Measurement

* Wall-clock time of the **whole request as the application would see it**: query, transfer, building the GeoJSON bytes (or the HTTP response for GeoServer). Median (p50), p95 and p99 are reported; means hide the tail, which is what users feel.
* 5 untimed warm-up requests per workload; 3 repetitions of each request set (1 for A0, whose window queries take 1.5 s each); every request timed individually.
* **Concurrency:** 1, 4, 16 and 64 client threads, each running the mix as fast as it can for 20 seconds; throughput and latency of all completed requests. Each PostgreSQL client thread has its own connection; each DuckDB thread its own cursor (this is how GeoInt uses DuckDB); each GeoServer thread its own HTTP session.
* Prepared-statement plan caching was switched off for PostgreSQL (`prepare_threshold=None`) so that every request is planned with its own values.
* CPU and memory of the serving container were sampled every 2 seconds with `docker stats` (section 6.7).

### 4.4 Correctness check before any timing

110 answers that must be identical in every engine were compared with the PostGIS reference: the number of polygons in 40 windows, the id of the place containing each of 40 points, and the polygon count and total area of 30 scan results. **DuckDB (both variants) and ShaktiGIS matched PostGIS on all 110.** GeoServer matched on the scan results and differed by 2-3 polygons in 6-8 of 40 windows (e.g. 20,065 vs 20,063): GeoServer's PostGIS store runs in *loose bbox* mode by default, which filters by bounding box, not exact intersection. That is GeoServer's documented behaviour, not an engine fault, and it is why the WFS window rows in section 6.2 show 417-418 features where the databases return 415.

### 4.5 What was corrected during the benchmark (and why you can trust the final numbers)

A first full pass found three unfairness problems; **all three were fixed and the whole benchmark was run again from scratch**. The final numbers are the second run.

1. **Different server settings.** ShaktiDB ships tuned (2 GB buffers, `synchronous_commit = off`) while the PostGIS image ships with PostgreSQL defaults (163 MB buffers, durable commits). Both now use the identical settings listed in section 2. With the settings equal, ShaktiDB's single-row commit changed from an apparently miraculous 0.1 ms to a durable 2.9 ms, the same as PostgreSQL's 2.7 ms; its as-shipped speed with `synchronous_commit = off` is reported separately in 6.5.
2. **The same scan result is stored twice** (section 3). The first pass looked up a result by id in the union of both copies on the PostgreSQL and DuckDB-spatial sides but in one copy on the as-is side, so the work was not equal (617 against 144 polygons for a large result). All engines now read the same copy; the payload table in 6.2 shows identical row counts.
3. **A broken write test** for the as-is database (every insert reused one key and failed on a unique constraint). Keys are now unique.

Two analyses that were **checked, not assumed**: the slow spatial results of ShaktiGIS were traced with `EXPLAIN ANALYZE` (6.8), and DuckDB's slow R-tree results were traced with its own plans and a simpler bounding-box variant (6.8).

### 4.6 Reproducibility

Median latencies of the two full runs (first pass, with the unfair settings; final run) for engines unaffected by the fixes, in ms: DuckDB as-is window 4 km 1637.6 / 1,642, DuckDB-spatial 4 km 7.8 / 7.0, ShaktiGIS 4 km 48.6 / 49.7, PostGIS 4 km 8.8 / 8.8; ShaktiGIS 40 km 227.5 / 233, PostGIS 40 km 41.9 / 41.6; ShaktiGIS spatial join 13.1 / 14.1, PostGIS 2.5 / 2.5. Agreement is within a few percent, so the ranking is not an accident of one run on a busy host.

### 4.7 How the 200-user tests were run (2026-11-21)

* **Virtual users with think time, not a hammer.** N users each ask for something, read it for an exponentially distributed time with a **mean of 3 s**, and ask again, for 45-60 s per level (users start staggered). N users offer about N/3 requests per second. A *pass* is **p95 at or below 500 ms and no errors**. Mixes: "map screen" = 50% review layer, 30% window (4 or 40 km), 20% click; "whole application" adds scan history and rankings.
* **Connections.** ShaktiDB and PostGIS were reached through a **pool of 32 connections shared by all users** (a real application never opens a connection per user: `max_connections` is 100); the wait for a free connection counts in the latency. DuckDB had one cursor per user in one process, as GeoInt uses it. GeoServer one HTTP session per user.
* **One client process vs several.** One Python process (the GIL, building multi-megabyte GeoJSON bodies) saturates at about 50 requests/s on the window-heavy mix; GeoInt's backend is also one process. For the networked engines the test was therefore repeated with **4 client processes and a pool of 64** so the *server's* capacity shows (`users_multi.py`). DuckDB is embedded and cannot be spread.
* **Same rows everywhere.** The data of the first benchmark (113,581 polygons) was re-exported from the benchmark database and every DuckDB variant was **rebuilt from that same export** (the dev database copy of 2026-11-14 no longer exists), so all five stacks hold identical rows. The correctness check was repeated: **A0, A1 and B matched PostGIS on 110 of 110 answers.** Each engine ran alone on the host; the host is shared (load average about 7-9), so differences of a few percent mean nothing.
* **Ten times more data** (`make_scaled.py`): every polygon copied 9 more times, shifted by a degree or two, run keys suffixed: 1,135,810 polygons, loaded from one identical CSV into each engine. The shifted copies keep the local density of a map window about the same, so this measures **how the engines scale with table size** (index size, build time, scans), not a denser map.
* **GeoInt's own code** (`bench_app.py`): the real functions (chat polling, places list, review layer, trend timeline, an operations write) run from N virtual users through a **thread pool of 40** (FastAPI's default for synchronous routes) on a copy of the real database, behind the real locks.
* **NAS reads:** plain read-only reads of real mosaic files from the mounted NAS, a different never-read file per reader.

---

## 5. Compatibility findings

### 5.1 ShaktiGIS 0.2.0 compared with PostGIS

| | ShaktiGIS 0.2.0 | PostGIS (reference) |
|---|---:|---:|
| Distinct SQL function names | 180 | 583 |
| `ST_` functions | 117 (62 share a name with PostGIS; the rest are raster/topology/alias names) | 330 |
| Of **114 PostGIS functions applications commonly use**: available | **52 (46%)** | 114 |
| Geography type (distances in metres on the globe) | **no** | yes |
| Typed geometry columns `geometry(Polygon,4326)` | **no** ("type modifier is not allowed for type geometry") | yes |
| Vector tiles (`ST_AsMVT`, `ST_AsMVTGeom`, `ST_TileEnvelope`) | **no** | yes |
| Index-assisted `ST_DWithin` | **no** (sequential scan) | yes |

Functions an application or GeoServer commonly needs that ShaktiGIS 0.2.0 **lacks** (checked in the catalog): `ST_AsText`, `ST_AsEWKT`, `ST_AsEWKB`, `ST_GeomFromText`, `ST_GeomFromEWKT`, `ST_MakeEnvelope`, `ST_MakePoint`, `ST_Point`, `ST_Extent`, `ST_XMin/XMax/YMin/YMax`, `ST_Collect`, `ST_Dump`, `ST_DumpPoints`, `ST_Multi`, `ST_Force2D/3D`, `ST_CollectionExtract`, `ST_NumPoints`, `ST_NumGeometries`, `ST_GeometryN`, `ST_PointOnSurface`, `ST_SimplifyPreserveTopology`, `ST_SnapToGrid`, `ST_Subdivide`, `ST_ClusterDBSCAN`, `ST_GeoHash`, `ST_ClosestPoint`, `ST_ShortestLine`, `ST_Reverse`, `ST_UnaryUnion`, `ST_LineMerge`, `ST_Split`, `ST_Snap`, `ST_Polygonize`, `ST_AsGML/KML/SVG`, `Find_SRID`, `PostGIS_Version/Lib_Version`, `UpdateGeometrySRID`, `geometry_columns`. (Full lists in `results/ingest/fn_shaktigis.txt` and `fn_postgis.txt`.) Geometry is loaded and printed through EWKT casts (`'SRID=4326;POLYGON(...)'::geometry`), which does work.

What ShaktiGIS has that PostGIS-based tools do not usually bring: in-database **raster** map algebra and zonal statistics, a **topology** model, and no GEOS/GPL dependency (pure Rust). Those were not part of this benchmark.

### 5.2 DuckDB's spatial extension

Complete enough for GeoInt's needs (`ST_GeomFromText`, `ST_AsGeoJSON`, `ST_Intersects`, `ST_Contains`, `ST_DWithin`, `ST_MakeEnvelope`, R-tree indexes). It installs from the DuckDB extension server on first use (GeoInt's own loader already does `INSTALL spatial; LOAD spatial;`); on a machine with no internet access the extension file must be pre-installed.

### 5.3 GeoServer in front of ShaktiGIS needs a shim

Connecting GeoServer's PostGIS data store to ShaktiDB **fails immediately** ("Could not load datastore") because GeoServer's first query is `PostGIS_Lib_Version()`. Seven additions, all plain SQL and purely additive, made it work (`tools/db_latency_bench/shakti_geoserver_shim.sql`): `postgis_lib_version()`, `postgis_version()`, `st_geomfromtext(text,int)` and `(text)`, a `geometry_columns` view, a `spatial_ref_sys` table, and then `st_asewkb()`, `st_hasarc()`, `st_force2d()` and a 3-argument `st_simplify()` that GeoServer's reader and WMS renderer emit. With the shim, WFS returned the same features as with PostGIS and WMS drew maps. **This is a workaround, not a supported integration**: any GeoServer upgrade or new layer type may need more functions (for example `ST_Extent` for automatic layer bounds, which is why the layers were published with explicit bounds).

---

## 6. Results

### 6.1 Correctness

See 4.4. Result: DuckDB-asis, DuckDB-spatial, ShaktiGIS = PostGIS on 110 of 110 checks; GeoServer on both back ends differs only by loose-bbox effects.

### 6.2 Single-client latency (milliseconds)

**Median (p50)**

| Workload | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| W1 review layer: small run (1-5 polygons) | 4.0 | 2.8 | 0.3 | 0.4 | 22.7 | 16.2 |
| W1 review layer: medium run (6-50) | 3.0 | 2.1 | 0.3 | 0.3 | 23.1 | 17.4 |
| W1 review layer: large run (>50) | 12.6 | 2.9 | 2.2 | 1.7 | 49.2 | 39.4 |
| W2 map view: ~4 km window | 1,642 | 7.0 | 49.7 | 8.8 | 186 | 116 |
| W2 map view: ~40 km window | 1,493 | 34.0 | 233 | 41.6 | 629 | 434 |
| W2 map view: ~400 km window | 340 | 44.9 | 388 | 88.0 | 1,714 | 689 |
| W3 click: which place contains this point | 16.9 | 0.6 | 0.2 | 0.2 | 21.6 | 18.3 |
| W3b nearest places within 0.25 deg | 24.5 | 5.9 | 11.0 | 0.3 | n/a | n/a |
| W4 which picture tiles cover this window (~40 km) | 4.1 | 155 | 15.5 | 2.3 | 25.8 | 16.2 |
| W5a changed area per place (aggregate, all polygons) | 4.0 | 7.1 | 39.3 | 33.5 | n/a | n/a |
| W5b top places by changed area, last 90 days | 3.6 | 2.6 | 1.9 | 2.0 | n/a | n/a |
| W5c spatial join: polygons inside 5 places | 1,152 | 805 | 14.1 | 2.5 | n/a | n/a |
| W6 scan history of a place (3-table join) | 4.3 | 10.4 | 6.1 | 5.7 | n/a | n/a |
| WMS server-side map picture (768x512 PNG, ~40 km) | n/a | n/a | n/a | n/a | 241 | 91.9 |

**95th percentile (p95)**: the slow tail a user occasionally feels

| Workload | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| W1 review layer: small run (1-5 polygons) | 8.1 | 6.2 | 0.6 | 0.8 | 27.7 | 17.7 |
| W1 review layer: medium run (6-50) | 7.4 | 6.1 | 1.5 | 0.7 | 38.4 | 27.1 |
| W1 review layer: large run (>50) | 46.6 | 7.6 | 10.8 | 8.7 | 159 | 146 |
| W2 map view: ~4 km window | 1,778 | 88.9 | 755 | 117 | 1,471 | 929 |
| W2 map view: ~40 km window | 1,704 | 165 | 1,403 | 221 | 3,294 | 1,808 |
| W2 map view: ~400 km window | 788 | 56.3 | 651 | 241 | 3,788 | 1,119 |
| W3 click: which place contains this point | 50.0 | 0.8 | 0.8 | 0.3 | 31.3 | 22.7 |
| W3b nearest places within 0.25 deg | 62.5 | 10.4 | 12.4 | 0.7 | n/a | n/a |
| W4 which picture tiles cover this window (~40 km) | 8.8 | 296 | 40.4 | 5.1 | 42.4 | 19.3 |
| W5a changed area per place (aggregate, all polygons) | 8.1 | 8.8 | 52.7 | 40.5 | n/a | n/a |
| W5b top places by changed area, last 90 days | 6.9 | 5.5 | 2.0 | 2.3 | n/a | n/a |
| W5c spatial join: polygons inside 5 places | 1,295 | 915 | 173 | 5.3 | n/a | n/a |
| W6 scan history of a place (3-table join) | 17.6 | 18.6 | 7.3 | 12.1 | n/a | n/a |
| WMS server-side map picture (768x512 PNG, ~40 km) | n/a | n/a | n/a | n/a | 1,623 | 387 |

**99th percentile (p99)**

| Workload | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| W1 review layer: small run (1-5 polygons) | 9.2 | 8.2 | 0.9 | 2.6 | 29.8 | 18.8 |
| W1 review layer: medium run (6-50) | 10.6 | 7.5 | 2.4 | 1.4 | 48.0 | 33.6 |
| W1 review layer: large run (>50) | 158 | 20.4 | 33.9 | 24.8 | 344 | 300 |
| W2 map view: ~4 km window | 1,832 | 99.1 | 813 | 129 | 1,555 | 1,038 |
| W2 map view: ~40 km window | 1,722 | 262 | 1,626 | 322 | 3,590 | 2,124 |
| W2 map view: ~400 km window | 1,726 | 58.1 | 1,009 | 295 | 3,879 | 1,180 |
| W3 click: which place contains this point | 60.2 | 0.9 | 0.9 | 0.5 | 36.5 | 24.0 |
| W3b nearest places within 0.25 deg | 65.9 | 13.1 | 34.1 | 1.8 | n/a | n/a |
| W4 which picture tiles cover this window (~40 km) | 12.3 | 395 | 62.4 | 6.7 | 51.7 | 20.5 |
| W5a changed area per place (aggregate, all polygons) | 10.1 | 9.3 | 56.1 | 41.4 | n/a | n/a |
| W5b top places by changed area, last 90 days | 8.1 | 8.1 | 2.3 | 2.7 | n/a | n/a |
| W5c spatial join: polygons inside 5 places | 1,296 | 935 | 234 | 9.0 | n/a | n/a |
| W6 scan history of a place (3-table join) | 21.8 | 20.2 | 10.8 | 19.2 | n/a | n/a |
| WMS server-side map picture (768x512 PNG, ~40 km) | n/a | n/a | n/a | n/a | 1,721 | 445 |

**What each request returned** (average rows and size; identical row counts across the engines confirm that all of them did the same work; sizes differ only by how the GeoJSON is written, for example coordinate precision)

| Workload | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| W1 review layer: small run (1-5 polygons) | 2 rows / 2 KB | 2 rows / 2 KB | 2 rows / 2 KB | 2 rows / 2 KB | 2 rows / 2 KB | 2 rows / 2 KB |
| W1 review layer: medium run (6-50) | 15 rows / 20 KB | 15 rows / 18 KB | 15 rows / 18 KB | 15 rows / 14 KB | 15 rows / 13 KB | 15 rows / 13 KB |
| W1 review layer: large run (>50) | 144 rows / 281 KB | 144 rows / 250 KB | 144 rows / 250 KB | 144 rows / 225 KB | 144 rows / 189 KB | 144 rows / 189 KB |
| W2 map view: ~4 km window | 415 rows / 2,347 KB | 415 rows / 2,347 KB | 415 rows / 2,347 KB | 415 rows / 2,276 KB | 417 rows / 2,030 KB | 418 rows / 2,030 KB |
| W2 map view: ~40 km window | 3,043 rows / 4,901 KB | 3,043 rows / 4,901 KB | 3,043 rows / 6,135 KB | 3,043 rows / 6,251 KB | 3,043 rows / 5,534 KB | 3,043 rows / 5,360 KB |
| W2 map view: ~400 km window | 4,899 rows / 4,915 KB | 4,899 rows / 4,915 KB | 4,899 rows / 7,462 KB | 4,899 rows / 12,141 KB | 4,899 rows / 10,132 KB | 4,899 rows / 6,100 KB |
| W3 click: which place contains this point | 1 rows / 0 KB | 1 rows / 0 KB | 1 rows / 0 KB | 1 rows / 0 KB | 1 rows / 1 KB | 1 rows / 1 KB |
| W3b nearest places within 0.25 deg | 9 rows / 1 KB | 9 rows / 1 KB | 9 rows / 1 KB | 9 rows / 1 KB | n/a | n/a |
| W4 which picture tiles cover this window (~40 km) | 918 rows / 0 KB | 918 rows / 0 KB | 918 rows / 0 KB | 918 rows / 0 KB | 918 rows / 1 KB | 918 rows / 1 KB |
| W5a changed area per place (aggregate, all polygons) | 20 rows / 1 KB | 20 rows / 1 KB | 20 rows / 1 KB | 20 rows / 1 KB | n/a | n/a |
| W5b top places by changed area, last 90 days | 20 rows / 1 KB | 20 rows / 1 KB | 20 rows / 1 KB | 20 rows / 1 KB | n/a | n/a |
| W5c spatial join: polygons inside 5 places | 2 rows / 0 KB | 2 rows / 0 KB | 2 rows / 0 KB | 2 rows / 0 KB | n/a | n/a |
| W6 scan history of a place (3-table join) | 1 rows / 0 KB | 1 rows / 0 KB | 1 rows / 0 KB | 1 rows / 0 KB | n/a | n/a |
| WMS server-side map picture (768x512 PNG, ~40 km) | n/a | n/a | n/a | n/a | 1 rows / 84 KB | 1 rows / 84 KB |

**How much faster than today (A0 = DuckDB as GeoInt is today), by median**

| Workload | DuckDB + spatial | ShaktiDB + ShaktiGIS | GeoServer on ShaktiGIS |
|---|---:|---:|---:|
| W1 review layer: small run (1-5 polygons) | 1.4x faster | 16x faster | 5.7x slower |
| W1 review layer: medium run (6-50) | 1.4x faster | 9.9x faster | 7.8x slower |
| W1 review layer: large run (>50) | 4.4x faster | 5.6x faster | 3.9x slower |
| W2 map view: ~4 km window | 234x faster | 33x faster | 8.8x faster |
| W2 map view: ~40 km window | 44x faster | 6.4x faster | 2.4x faster |
| W2 map view: ~400 km window | 7.6x faster | 1.1x slower | 5.0x slower |
| W3 click: which place contains this point | 29x faster | 70x faster | 1.3x slower |
| W3b nearest places within 0.25 deg | 4.1x faster | 2.2x faster | n/a |
| W4 which picture tiles cover this window (~40 km) | 38x slower | 3.8x slower | 6.3x slower |
| W5a changed area per place (aggregate, all polygons) | 1.8x slower | 9.8x slower | n/a |
| W5b top places by changed area, last 90 days | 1.4x faster | 1.9x faster | n/a |
| W5c spatial join: polygons inside 5 places | 1.4x faster | 82x faster | n/a |
| W6 scan history of a place (3-table join) | 2.4x slower | 1.4x slower | n/a |

### 6.3 What the single-client numbers say

* **Fetching one scan result (W1) is already fast in today's GeoInt** (4.0 ms small, 12.6 ms large) and gets no meaningful help from a new engine: ShaktiDB is faster in absolute terms (0.3 ms) but the difference is a few milliseconds that the user cannot see next to the network and the map drawing. The large results are dominated by moving about 250 KB of GeoJSON, not by the database.
* **Spatial questions are where today's design is slow, and where a spatial index fixes it.** Without one, a map window costs 1,642 ms because DuckDB must parse the text of all 113,581 polygons for every request; with geometry stored natively and an R-tree it costs 7.0 ms. The click lookup drops 16.9 to 0.6 ms.
* **ShaktiGIS answers point and join questions faster than DuckDB but window questions slower than PostGIS.** Click 0.2 ms, spatial join 14.1 ms (DuckDB-spatial 805 ms, because DuckDB rebuilds an index structure for the join on every query instead of reusing a stored one). But a 4 km window takes 49.7 ms against PostGIS's 8.8 ms and DuckDB-spatial's 7.0 ms, and a 40 km window 233 ms against 34.0 ms (6.9x slower than DuckDB-spatial). The tail is worse still: p95 for the 40 km window is 1,403 ms.
* **Aggregates over all polygons favour the columnar engine**: W5a is 4.0 ms in DuckDB against 39.3 ms in ShaktiDB (33.5 ms in PostGIS): DuckDB is built for scans and group-bys; row stores pay for the wide geometry rows.
* **Everything relational is a draw** (W5b, W6: 2-10 ms in every engine).
* **GeoServer is the slowest path for every request it can serve**: the review layer 22.7 ms vs 0.3 ms straight from the database; a click 21.6 ms vs 0.2 ms; a 4 km window 186 ms vs 49.7 ms. It parses an HTTP and OGC request, builds a query, converts geometry to its own model and serialises it again. Over ShaktiGIS the 400 km window took 1,714 ms, with a p95 of 3,788 ms. Its server-drawn map picture (the thing it exists for) took 241 ms on ShaktiGIS against 91.9 ms on PostGIS.

### 6.4 Many users at once

**"Map screen" mix** (50% review layer, 30% window, 20% click). Throughput is how many requests per second the stack completes with that many users hammering it; latency is per request.

**requests per second**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 2.2 | 70.0 | 10.4 | 66.8 | 3.4 | 5.6 |
| 4 | 6.8 | 182 | 43.2 | 219 | 13.5 | 22.9 |
| 16 | 9.9 | 198 | 62.6 | 238 | 21.2 | 20.9 |
| 64 | 6.1 | 146 | 45.7 | 169 | 18.8 | 17.8 |

**median latency (ms)**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 23.1 | 2.9 | 1.1 | 0.7 | 25.6 | 23.4 |
| 4 | 24.7 | 4.7 | 1.0 | 1.0 | 28.3 | 25.3 |
| 16 | 78.8 | 46.4 | 2.5 | 28.4 | 99.0 | 51.0 |
| 64 | 2,122 | 292 | 86.3 | 188 | 1,902 | 1,743 |

**p95 latency (ms)**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 1,717 | 79.3 | 708 | 99.4 | 1,469 | 1,104 |
| 4 | 1,779 | 112 | 628 | 109 | 1,339 | 823 |
| 16 | 6,411 | 258 | 1,615 | 262 | 3,562 | 4,189 |
| 64 | 28,409 | 828 | 7,814 | 914 | 7,147 | 8,814 |

**p99 latency (ms)**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 1,895 | 156 | 1,413 | 209 | 3,285 | 1,739 |
| 4 | 1,848 | 231 | 1,485 | 220 | 3,236 | 1,811 |
| 16 | 7,977 | 425 | 3,436 | 476 | 8,283 | 8,569 |
| 64 | 31,235 | 1,319 | 15,060 | 2,331 | 13,764 | 15,426 |

**failed requests**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| 4 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| 16 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| 64 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |

**"Whole application" mix** (adds scan-history and ranking queries; GeoServer cannot serve those, so it is not in this table)

**requests per second**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 3.3 | 94.4 | 23.0 | 92.7 |
| 4 | 13.4 | 216 | 56.6 | 286 |
| 16 | 14.6 | 270 | 89.2 | 293 |
| 64 | 12.6 | 239 | 58.4 | 212 |

**median latency (ms)**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 9.7 | 3.5 | 2.9 | 2.3 |
| 4 | 11.3 | 6.2 | 3.3 | 3.1 |
| 16 | 50.5 | 28.0 | 7.1 | 22.2 |
| 64 | 1,502 | 182 | 93.2 | 155 |

**p95 latency (ms)**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 1,649 | 56.5 | 286 | 57.1 |
| 4 | 1,648 | 88.8 | 503 | 75.1 |
| 16 | 5,282 | 203 | 1,036 | 212 |
| 64 | 17,482 | 553 | 5,524 | 737 |

**p99 latency (ms)**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 1,872 | 143 | 875 | 172 |
| 4 | 1,860 | 203 | 1,446 | 184 |
| 16 | 6,689 | 408 | 2,644 | 474 |
| 64 | 21,641 | 867 | 15,699 | 1,904 |

**failed requests**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 0.0 | 0.0 | 0.0 | 0.0 |
| 4 | 0.0 | 0.0 | 0.0 | 0.0 |
| 16 | 0.0 | 0.0 | 0.0 | 0.0 |
| 64 | 0.0 | 0.0 | 0.0 | 0.0 |

Reading the concurrency results:

* **Peak throughput:** PostGIS 238 requests/s and DuckDB-spatial 198 at 16 users, ShaktiGIS 62.6, GeoServer 21.2, today's DuckDB 9.9 (it saturates at about 6.8 because each window request uses all 8 CPUs for over a second).
* **ShaktiGIS has the best *median* under load** (2.5 ms at 16 users against 46.4 ms for DuckDB-spatial and 28.4 ms for PostGIS) because most requests are tiny and a client-server database runs them in parallel, but its **p95 is 1,615 ms against 258 ms**: the expensive window requests dominate its tail and its overall throughput. A user with a quiet map is served instantly; a user who pans to a big window waits.
* **64 users is past comfortable for every stack on 8 CPUs** (medians rise to 90-2,100 ms); the order of the stacks does not change.
* **No stack failed a single request** in any run.
* **GeoServer peaks at about 21.2 requests/s** (one JVM, 8 CPUs, about 2.3 GB) regardless of the database behind it; GeoServer on PostGIS peaks at 20.9.

### 6.5 Writes

Single-row inserts, each committed on its own. All engines durable (`synchronous_commit = on`, DuckDB commits to disk). DuckDB has one writer at a time, so more writers queue.

**commits per second**

| Writers | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 76.6 | 83.6 | 341 | 355 |
| 4 | 106 | 115 | 164 | 711 |
| 16 | 110 | 115 | 722 | 2,276 |

**median commit latency (ms)**

| Writers | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 12.7 | 12.0 | 2.9 | 2.7 |
| 4 | 35.6 | 34.0 | 23.9 | 5.6 |
| 16 | 127 | 129 | 20.8 | 6.6 |

**p95 commit latency (ms)**

| Writers | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 18.0 | 12.6 | 3.3 | 3.2 |
| 4 | 73.0 | 50.3 | 50.7 | 6.3 |
| 16 | 415 | 364 | 47.0 | 9.7 |

**errors**

| Writers | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 0.0 | 0.0 | 0.0 | 0.0 |
| 4 | 0.0 | 0.0 | 0.0 | 0.0 |
| 16 | 0.0 | 0.0 | 0.0 | 0.0 |

With `synchronous_commit = off` (ShaktiDB's shipped default; trades the last fraction of a second of commits on a crash for speed; DuckDB has no equivalent):

| Writers | ShaktiDB + ShaktiGIS commits/s (median ms) | PostgreSQL + PostGIS commits/s (median ms) |
|---|---:|---:|
| 1 | 6,679 (0.09) | 6,720 (0.08) |
| 4 | 3,475 (0.97) | 3,477 (0.98) |
| 16 | 2,827 (3.72) | 2,369 (4.95) |

* DuckDB commits cost about 12.0 ms each (a flush to disk) and **the rate does not rise with more writers** (83.6 to 115 commits/s): writes are serialised. GeoInt's writes (scan items, alerts, audit rows) are infrequent bursts, so this is not today's bottleneck, but many simultaneous users each writing would be.
* ShaktiDB with durable commits matches PostgreSQL for one writer (341 vs 355 commits/s) but **scales worse with concurrent writers** (164 commits/s at 4 writers, where PostgreSQL does 711; 722 vs 2,276 at 16). Something in its commit path serialises more than PostgreSQL's group commit does; with commits unflushed the two are equal, so the cost is in the flush path. This was observed, not diagnosed.

### 6.6 Loading, index build, validity, storage

Load of the same CSV exports (seconds; the PostgreSQL engines through `COPY` + SQL, DuckDB through `read_csv` + SQL):

| Step | DuckDB + spatial | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS |
|---|---:|---:|---:|
| Load 113,581 polygons from text | 2.7 | 3.4 + 4.6 (convert) | 3.1 + 4.6 (convert) |
| Build the spatial index on the polygons | **0.26** | **5.7** | **0.2** |
| Build the spatial index on 64,573 tile footprints | 0.04 | 1.7 | 0.2 |
| **`ST_IsValid` over all 113,581 polygons** | 3.0 | **193.8** | 1.3 |
| Whole loading script | about 4.5 | **212.6** | 13.8 |

Storage for the same data:

| | DuckDB + spatial | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS |
|---|---:|---:|---:|
| Whole data set on disk | **138 MB** | 388 MB | 315 MB |
| `change_features` table with indexes | n/a | 319 MB | 246 MB |
| **Spatial index on `change_features`** | (R-tree, in the 138 MB) | **74 MB** | **4.7 MB** |

ShaktiGIS's validity check is **about 150x slower** than PostGIS's (and 65x slower than DuckDB's), its index build **28x slower**, its index **16x larger**. These three are consistent with a geometry representation and index build that were written for correctness first (the extension's own reports say so) and have not been tuned. The large index also explains part of the slow window queries: each lookup reads more pages.

### 6.7 CPU and memory while serving

Peak of the serving container (DuckDB: the client container, since it is embedded), sampled every 2 s:

| Engine / phase | peak CPU % | peak memory |
|---|---:|---:|
| duck_asis_check | 171 | 420 MiB |
| duck_asis_concmixapp | 820 | 2,464 MiB |
| duck_asis_concmixgis | 840 | 2,699 MiB |
| duck_asis_single | 149 | 615 MiB |
| duck_asis_write | 68 | 109 MiB |
| duck_spatial_concmixapp | 611 | 4,847 MiB |
| duck_spatial_concmixgis | 520 | 4,732 MiB |
| duck_spatial_single | 130 | 497 MiB |
| duck_spatial_write | 63 | 69 MiB |
| gs_postgis_check | 138 | 1,761 MiB |
| gs_postgis_concmixgis | 523 | 2,338 MiB |
| gs_postgis_single | 144 | 2,222 MiB |
| gs_shakti_check | 122 | 1,706 MiB |
| gs_shakti_concmixgis | 417 | 2,292 MiB |
| gs_shakti_single | 229 | 2,108 MiB |
| postgis_check | 40 | 165 MiB |
| postgis_concmixapp | 670 | 982 MiB |
| postgis_concmixgis | 584 | 965 MiB |
| postgis_explain | 8 | 402 MiB |
| postgis_single | 195 | 349 MiB |
| postgis_write | 84 | 108 MiB |
| shakti_check | 101 | 309 MiB |
| shakti_concmixapp | 828 | 2,643 MiB |
| shakti_concmixgis | 812 | 2,504 MiB |
| shakti_explain | 13 | 775 MiB |
| shakti_single | 112 | 483 MiB |
| shakti_write | 7 | 96 MiB |

DuckDB-spatial uses up to about 4.8 GB at 64 users (cursors share one buffer pool and the R-tree/result sets); ShaktiDB 2.6 GB with `shared_buffers` of 2 GB; PostGIS about 1 GB (its small index fits in cache); GeoServer 2.1-2.3 GB (JVM heap).

### 6.8 Why the slow ones are slow (checked with query plans, not assumed)

* **ShaktiGIS window query (W2): the index is used, the work after it is slower.** `EXPLAIN ANALYZE` shows the same plan as PostGIS (index scan on the GiST index, then the exact test) but 30.8 ms against 6.6 ms for the same 298 rows: reading 152 index+heap buffers for ShaktiGIS (a 16x larger index) and a slower exact intersection test per candidate (`_st_intersects`).
* **ShaktiGIS `ST_DWithin` (W3b): no index at all.** The plan is a sequential scan of all 1,310 places (14.9 ms) where PostGIS uses a bitmap index scan (0.5 ms). `ST_DWithin` is the standard "near me" query; until it uses the index every "nearest" screen scales with the table size.
* **DuckDB spatial join (W5c): rebuilt every time.** The plan is a `SPATIAL_JOIN` operator that builds a temporary R-tree over the 113,581 polygons for each query (about 0.7 s) instead of using the stored index, so selective joins ("polygons in these 5 places") are much slower than in PostgreSQL's nested-loop-over-index (2.5-14 ms). Joins over many places at once would favour DuckDB.
* **DuckDB R-tree on tile footprints (W4): the index does not pay.** Counting the 686 tiles in a window took 93-170 ms with `ST_Intersects` and the R-tree, but **14.7-17.9 ms with plain bounding-box columns and no spatial function**, and 4.1 ms with the as-is arithmetic on z/x/y. For small tables of simple rectangles a numeric range test beats the R-tree; use the R-tree for the polygons, not for these (probe output in `results/ingest/duck_probe.txt`).
* **Today's DuckDB window query (A0): a full parse.** Every window parses the text of 113,581 polygons (about 1.5 s on 8 threads for the 4 km and 40 km windows; the 400 km window was faster, 340 ms, for a reason that was not investigated).

### 6.9 Many real users: the map screen

Each cell: **completed requests per second / median ms / p95 ms / pass or fail** (pass = p95 at or below 500 ms, no errors). Single client process (about GeoInt's own shape). The offered load is N/3 requests per second; a stack that completes far less than that is saturated.

| Users (offered req/s) | A0 DuckDB as today | A1 DuckDB + spatial | B ShaktiGIS | Ref PostGIS | C GeoServer on ShaktiGIS | GeoServer on PostGIS (ref) |
|---|---|---|---|---|---|---|
| 50 (17) | 5.6 / 199 / 19,813 / fail | not run | 11.9 / 3 / 595 / fail | 12.2 / 3 / 165 / **pass** | 10.6 / 47 / 1,515 / fail | 11.1 / 35 / 1,122 / fail |
| 100 (33) | 5.8 / 1,904 / 42,486 / fail | not run | 25.1 / 2 / 659 / fail | 25.8 / 2 / 163 / **pass** | 18.0 / 604 / 6,847 / fail | 18.5 / 432 / 6,650 / fail |
| 200 (67) | 4.5 / 14,596 / 79,106 / fail | 50.1 / 19 / 316 / **pass** | 33.5 / 1,190 / 6,555 / fail | 51.0 / 3 / 186 / **pass** | 14.0 / 5,385 / 12,916 / fail | 12.7 / 6,438 / 13,507 / fail |
| 400 (133) | 5.0 / 40,506 / 127,228 / fail | 91.7 / 151 / 1,674 / fail | 43.7 / 3,348 / 9,201 / fail | 47.8 / 23 / 914 / fail | 16.2 / 15,579 / 26,507 / fail | 15.8 / 18,320 / 25,489 / fail |
| 800 (267) | not run | 87.6 / 2,363 / 6,944 / fail | 31.4 / 16,811 / 24,743 / fail | 96.9 / 2,708 / 7,723 / fail | not run | not run |

* **A1 (DuckDB + spatial) and Ref (PostGIS) are the only stacks that pass at 200 users**, both at about 50 requests/s completed and p95 below 240 ms. At 400 users both leave the pass zone with one client process (A1 p95 1,674 ms; Ref 914 ms, limited by the client, section 6.10).
* **B (ShaktiGIS) fails from 50 users on the tail** (p95 595 ms at 50, 659 ms at 100) and collapses at 200 (p50 1.2 s): a user who pans to a big window waits behind other users' window queries.
* **C (GeoServer) fails at 50 users** and completes only about 11-18 requests/s whatever the database behind it. **A0 (today) is already at p95 19.8 s with 50 users**: one window query uses all 8 CPUs for 1.5 s.
* The 800-user rows for A1 and Ref are client-bound (one process), not server limits; see below.

**"Whole application" mix** (adds scan history and rankings; GeoServer cannot serve these):

| Users (offered req/s) | A0 DuckDB as today | A1 DuckDB + spatial | B ShaktiGIS | Ref PostGIS |
|---|---|---|---|---|
| 100 (33) | 10.1 / 305 / 28,002 / fail | 26.1 / 8 / 115 / **pass** | 25.8 / 7 / 396 / **pass** | 26.2 / 7 / 131 / **pass** |
| 200 (67) | 9.1 / 5,504 / 52,858 / fail | 52.1 / 8 / 132 / **pass** | 51.2 / 6 / 389 / **pass** | 51.8 / 8 / 139 / **pass** |
| 400 (133) | 7.9 / 19,993 / 85,776 / fail | 92.8 / 21 / 199 / **pass** | 45.7 / 2,913 / 8,016 / fail | 93.3 / 10 / 167 / **pass** |

### 6.10 What the server alone can do: several client processes

With the load spread over **4 client processes and a pool of 64 connections**, the networked databases show their own capacity (completed req/s / median ms / p95 ms / verdict):

| Users | Ref PostGIS (4 processes) | B ShaktiGIS (4 processes) |
|---|---|---|
| 200 | 69.2 / 2 / 176 / **pass** | 49.0 / 73 / 8,625 / fail |
| 400 | 136.0 / 2 / 175 / **pass** | 56.5 / 3,790 / 12,531 / fail |
| 800 | 255.1 / 3 / 264 / **pass** | 62.3 / 12,898 / 22,698 / fail |

* **PostGIS serves 800 users (offered 267 req/s) at 255 req/s with p95 264 ms.** Its CPU peaked at 366-478% of the 800% available at 400 users: it has room left. (One p99 value in that run, 92 s, is a handful of requests that waited while a client process was starting; p50 is 3.4 ms.)
* **ShaktiGIS is server-bound:** its CPU sat at **834% (all 8 CPUs)** at 200 users and its completed rate stayed near 50-60 req/s at every level. More client processes do not help; a window query simply costs 5-6x PostGIS's CPU time (6.8).
* **DuckDB cannot be spread over processes** (one process opens the file). That is its ceiling: about 250-300 users at p95 below 500 ms on this mix (A1 at 400 users: p95 1,674 ms).

### 6.11 GeoInt's own code under load: the wiring is the limit

What the backend actually does (`platform/database.py`, `fortress/schema.py`, `gunicorn.conf.py`): **one process** (`workers = 1`); FastAPI runs a synchronous route in a **thread pool of 40**; and **every read or write of the master database goes through one process-wide lock** (`shared_duckdb_lock`) plus a file lock (254 call sites use `with_ops_read` / `with_ops_write`; the trend code takes the same lock). DuckDB's own parallelism therefore does not limit GeoInt: the lock does.

The real functions were run from N users (think 3 s, 45 s per level) through a 40-thread pool on a copy of the real database. "Stress mix" below is deliberately heavy on the trend page (25-30% of requests) because trend is the slowest call:

| Mix | Users | Offered req/s | Completed req/s | Median ms | p95 ms | Chat-poll p95 ms |
|---|---:|---:|---:|---:|---:|---:|
| stress, 10% writes | 10 | 3.3 | 2.1 | 184 | 3,161 | 814 |
| stress, 10% writes | 25 | 8.3 | 4.3 | 1,041 | 4,770 | 4,579 |
| stress, 10% writes | 50 | 16.7 | 4.2 | 4,344 | 14,326 | 12,222 |
| stress, 10% writes | 100 | 33.3 | 4.6 | 9,980 | 23,338 | 16,255 |
| stress, no writes (trend 30%) | 25 | 8.3 | 2.9 | 2,126 | 14,154 | 14,083 |
| stress, no writes (trend 30%) | 100 | 33.3 | 4.0 | 19,507 | 24,683 | 24,924 |
| stress, no writes (trend 30%) | 200 | 66.7 | 4.0 | 33,440 | 46,805 | 47,645 |
| **no trend page** | 100 | 33.3 | **25.3** | **67** | **586** | 563 |
| no trend page | 200 | 66.7 | 31.5 | 1,808 | 2,870 | 2,851 |
| no trend page | 400 | 133.3 | 35.3 | 6,039 | 7,667 | 7,662 |

**What this shows (measured, not assumed):**

1. **The backend completes about 4 requests/s whenever a quarter of the requests are trend pages, and about 35 requests/s without them, whatever the number of users.** Everything queues behind one lane. That is roughly **10-15 users** with trend in the mix and **100 users** without it, before any engine matters.
2. **A cheap request waits behind an expensive one** (head-of-line blocking): a chat poll takes 1-11 ms alone, but its p95 is 0.8 s with 10 users and 4.6 s with 25, because it queues behind a trend page recomputing polygon unions under the lock (about 250 ms uncached, 1.5-2 s the first time for a place).
3. **The trend cache cannot help at this scale:** it holds **8 places** (`_SERIES_CACHE_MAX`), is keyed on the database file's modification time so **any write anywhere throws it away**, and 60 different places were asked for. With 200 analysts looking at different places, most trend requests are uncached.
4. **The same wiring caps A0 and A1 identically**, so moving to another engine without changing it would not remove this limit (PostGIS and ShaktiDB would remove the global lock by their nature, but the application code around them would also have to stop serialising).

**Fix list (smallest first):** let read-only calls use their own DuckDB cursor without the global lock (the benchmark's A1 rows did exactly that and served 200 users at p95 237 ms); size the trend cache to the number of active places and key it on the data it reads (the latest change run of the place) instead of the file's modification time; precompute or persist the trend series when a scan finishes; raise the thread pool and use more than one worker once the database is a networked one.

### 6.12 Ten times more data (1,135,810 polygons)

Loading and index (same CSV, every engine):

| | A1 DuckDB + spatial | B ShaktiGIS | Ref PostGIS |
|---|---:|---:|---:|
| Load 1.14 M polygons from text | not timed | 39.6 s copy + 45.6 s convert | 38.7 s copy + 44.8 s convert |
| Build the spatial index | not timed | **57.8 s** | **2.4 s** |
| Spatial index size | (in the file) | **352 MB** | **46 MB** |
| Database size | 1,180 MB | 1,382 MB | 942 MB |
| `ST_IsValid` over all polygons | 8.4 s | not run (194 s at 113 k) | not run (1.3 s at 113 k) |

Single-user latency, median / p95 in ms, today's data (1x) then 10x:

| Workload | A1 1x | A1 10x | B 1x | B 10x | Ref 1x | Ref 10x |
|---|---:|---:|---:|---:|---:|---:|
| Review layer, large run | 4.1 / 21.6 | 7.5 / 26.9 | 4.7 / 17.0 | 2.0 / 9.1 | 1.7 / 6.7 | 1.2 / 6.0 |
| Map window ~4 km | 6.0 / 87 | 8.8 / 118 | 32.2 / 733 | 33.9 / 724 | 6.8 / 125 | 7.6 / 130 |
| Map window ~40 km | 29.7 / 148 | 42.3 / 138 | 179.5 / 1,088 | 223.2 / 1,183 | 31.5 / 217 | 36.6 / 208 |
| Map window ~400 km | 43.9 / 55 | 270.5 / 407 | 342.4 / 888 | 403.7 / 707 | 87.4 / 223 | 74.2 / 83 |
| Click: which place | 0.5 / 0.7 | 0.5 / 0.7 | 0.2 / 0.3 | 0.5 / 1.4 | 0.2 / 0.2 | 0.2 / 0.3 |
| Whole-table aggregate | 4.0 / 8.3 | 7.9 / 12.4 | 51.5 / 58.7 | 209.4 / 232.6 | 36.1 / 38.7 | 188.5 / 214.2 |
| Spatial join, 5 places | 831 / 899 | 801 / 875 | 15.3 / 358 | 59.2 / 1,037 | 2.8 / 20.5 | 3.5 / 32.9 |

200 users at 10x data (map mix): **A1 p95 316 ms (pass, 50.1 req/s)**, **Ref p95 183 ms (pass, 69.2 req/s, 4 processes)**, **B p95 12,573 ms (fail)**.

* **Spatial indexes scale well in all three** (window latency barely moves with 10x rows), and **DuckDB's columnar scans stay the fastest for aggregates** (7.9 ms against 189-209 ms: row stores pay to read wide geometry rows).
* **ShaktiGIS's index is 7.6x the size of PostGIS's at 10x and takes 24x longer to build** (57.8 s vs 2.4 s); at 1x it was 16x larger. Its window queries stay 4-5x slower than PostGIS at every size.
* A1's 400 km window got slower (44 -> 271 ms) as the result set reached the 5,000-row cap; a map screen does not need that view.
* **Not measured:** a denser map (more polygons inside the same window), which would raise every window cost in proportion to the polygons returned.

### 6.13 NAS reads, measured

Read-only reads of real mosaic files from the mounted NAS (`//<nas-ip>/Nets`, CIFS 3.0), a different never-read file per reader:

| Readers | File size | Total read | Wall time | Aggregate | Per file (median / max) |
|---:|---|---:|---:|---:|---|
| 1 | 58.8 MB | 58.8 MB | 0.54 s | 109 MB/s | 0.54 s |
| 4 | 47 MB each | 187 MB | 2.19 s | 85 MB/s | 2.13 / 2.19 s |
| 1 | 4.7 MB | 4.7 MB | 0.06 s | 85 MB/s | 0.05 s |
| 8 | 3 MB each | 24 MB | 0.29 s | 84 MB/s | 0.18 / 0.28 s |
| 32 | 3.4 MB each | 107 MB | 1.03 s | 104 MB/s | 0.54 / 1.02 s |
| 64 | 3.6 MB each | 232 MB | 2.44 s | 95 MB/s | 1.36 / 2.41 s |

The link saturates at **about 85-110 MB/s however many readers there are, and every reader's wait grows with the number of readers**: this confirms the mechanism Part II describes. The size is different from what Part II assumes: the **real mosaics are small** (600 sampled: mean 3.1 MB, median 2.5, p90 5.4, p99 31.9, max 58.8 MB; none above 100 MB). So today 64 people opening a typical picture at the same instant wait about 1.4 s, and 4 people opening the largest wait about 2 s each; the 15-45 s waits described in Part II appear only with files of 100 MB and more (a 20 km area is already 59 MB).

---

### 6.14 Why ShaktiGIS is slower than PostGIS (measured, not assumed)

The question: ShaktiDB is PostgreSQL and ShaktiGIS is written in Rust, so why are its map queries 5-6x slower and why does its server saturate at 200 users? Everything else was held equal (same data, same server settings, same host). `pg_cost_probe.sql` runs **one full scan of the 113,581 polygons on one core, with no index and no parallel workers**, so only the work per polygon is compared. Two repetitions; the second (warm) is shown, the first agreed within the noise except where stated.

| Test (one full scan, one core) | PostGIS | ShaktiGIS | Ratio | CPU per polygon (PostGIS / ShaktiGIS) |
|---|---:|---:|---:|---|
| 1 Read the rows (`count(*)`) | 65 ms | 64 ms | **1.0x** | - |
| 2 Read the geometry column (`count(geom)`) | 85 ms | 79 ms | **1.0x** | - |
| 9 Stored size of a polygon | 547 bytes | 599 bytes | 1.1x | - |
| 3 Area of every polygon (`ST_Area`) | 191 ms | 1,252 ms | 6.6x | 1.7 / 11.0 us |
| 4 **Bounding-box test only** (`geom && window`) | **82 ms** | **1,355 ms** | **16.5x** | **0.7 / 11.9 us** |
| 5 Exact test (`ST_Intersects`), a 40 km window | 229 ms (138 first run) | 1,345 ms (1,419) | 6-10x | - |
| 6 Exact test, a 400 km window | 177 ms | 1,796 ms | 10x | - |
| 7 Build GeoJSON text for 20,000 polygons | 318 ms | 609 ms | 1.9x | - |
| 8 **`ST_IsValid` on 20,000 polygons** | **1,134 ms** | **79,080 ms** | **70x** | **57 / 3,954 us** |

**What this proves**

1. **It is not the database, the disk or the storage.** Reading rows and the geometry column cost the same, and a polygon takes about the same space (547 vs 599 bytes). ShaktiDB really is PostgreSQL underneath.
2. **The cost is CPU time inside the spatial extension, paid once per polygon it touches.** About **12 microseconds per polygon for any operator**, against 1.7 for an area and **0.7 for a bounding-box test** in PostGIS.
3. **For ShaktiGIS the bounding-box test (1,355 ms) costs as much as the exact intersection test (1,345 ms).** So the time is not the intersection mathematics; it is something done to every polygon before any operator runs (reading the geometry into the extension's own structures). In PostGIS a bounding-box test does not decode the polygon at all: the box is stored in the geometry's header.
4. **Output and validity code differ in quality, not in language.** Writing GeoJSON is only 1.4-1.9x slower, but `ST_IsValid` takes about 4 ms per polygon (70x slower): that algorithm has not been optimised yet.
5. **This explains the earlier results.** A map window asks an index for 300-5,000 candidate polygons and then tests each: at about 12 us each plus GeoJSON that is the 33-224 ms seen for ShaktiGIS against 7-37 ms for PostGIS. A click or a keyed lookup touches one or two geometries, so ShaktiGIS is as fast or faster there (0.2 ms; its spatial join of 14 ms touches few polygons because its index narrows first). Under 200 users the heavy requests are 5-6x as costly in CPU, so the server's 8 CPUs saturate (834% against 366-478% for PostGIS) and requests queue: p95 rises to seconds. At 10x data its index is also 7.6x the size and 24x slower to build (6.12).

**What is inferred, not proven.** The mechanism in point 3 (no stored bounding box in the geometry header, full decoding on every call) is *inferred from the timings*; the Rust source and a profiler were not used. The measurements themselves (the table) are direct.

**How this could change the verdict.** A ShaktiGIS release that (a) stores or caches the bounding box so that `&&` does not decode, (b) decodes a geometry once per query instead of once per operator, (c) uses an optimised validity test, and (d) makes `ST_DWithin` use the index would remove most of the gap. **Acceptance test for a new release (about 10 minutes):** run `pg_cost_probe.sql` on ShaktiGIS and PostGIS; adopt ShaktiGIS for the map store only if tests 3-6 are within **2x** of PostGIS, test 8 within **5x**, and then it passes the 200-user test (section 6.9). Until then ShaktiDB stays for users and access data, where keyed queries are its strength.

---

## 7. Strengths and weaknesses of each stack

**A0: DuckDB as GeoInt is today.** *At 200 users: fails (p95 79 s; already 19.8 s at 50 users).* Very good at what GeoInt does now: key lookups (3-13 ms), history and ranking (3-4 ms), aggregates (4 ms), no service to run, one file. Poor at anything that needs a spatial test over many polygons (1.5 s window, 1.2 s join, 17 ms click) because polygons are text with no spatial index. Writes serialised (about 12 ms each, about 110 commits/s). Only one process can open the file, so a second backend, a reporting job or a GeoServer cannot share it.

**A1: DuckDB + spatial index.** *At 200 users: passes (p95 237 ms; 316 ms with 10x data); ceiling about 250-300 users because it is one process.* Gets nearly all of the spatial benefit (window 7-45 ms, click 0.6 ms) while keeping DuckDB's strengths; highest throughput of the three candidates on the map mix (198 requests/s) and the **best p95 and p99** under load. Weaknesses: slow selective spatial joins, same single-writer/single-process limits as today, an extension that must be installable, and its index needs to be maintained when the geometry changes.

**B: ShaktiDB + ShaktiGIS 0.2.0.** *At 200 users: fails (p95 6.6 s; 8.6 s with 4 client processes; server CPU 100%).* A real multi-user, networked database: many writers, many readers, separate server, backups and replication from the PostgreSQL world, and it is the same database family GeoInt already uses for users (Sakthi). Excellent on keyed and point queries and spatial joins (0.2-14 ms), best median latency under load. Held back by the spatial engine: window queries 5.6x slower than PostGIS, a 16x larger index, no index for `ST_DWithin`, very slow `ST_IsValid`, 46% of the commonly used functions, no geography type, no vector tiles, and weaker scaling with concurrent writers.

**C: + GeoServer.** *At 200 users: fails (p95 12.9 s; fails already at 50 users).* Adds standard OGC services (WMS, WFS, tiles), styling and server-side rendering. Costs: 3.8x (map windows) to about 91x (single lookups and clicks) more latency than the database alone, a ceiling of about 21.2 requests/s, a JVM of 2+ GB, a compatibility shim for ShaktiGIS, loose-bbox results by default, and one more thing to operate and secure. It does not make anything faster for GeoInt, whose browser map already draws GeoJSON itself.

**Ref: PostgreSQL + PostGIS.** *At 200 users: passes (p95 176-187 ms); at 800 users with several client processes: p95 264 ms at 255 req/s; with 10x data: p95 183 ms.* Best all-round: many processes and writers (2,276 commits/s at 16 writers), replication and backups from the PostgreSQL world, the fastest and smallest spatial index (46 MB at 1.1 M polygons), full function set. Weaknesses: one more server to run and back up, a migration of the data and of the application's DuckDB-specific SQL, and slower than DuckDB on whole-table aggregates (189 ms against 8 ms at 10x data). The benchmark used a PostGIS **3.7.0dev** build: deploy a release.

## 8. Recommendation

**Goal: GeoInt must serve 200+ users now and more later.** See section 0 for the verdict and the decision table; the same, as a plan:

1. **Fix the wiring first** (section 6.11). Today's backend completes about 4 requests/s with trend pages in the mix and about 35 without, whichever engine is underneath. Read-only calls must not queue behind one global lock; the trend cache must be sized for the active places and keyed on the data it reads; the trend series should be stored when a scan finishes, not rebuilt under the lock on every view.
2. **Then store polygons as `GEOMETRY` in DuckDB with an R-tree (A1).** Expected from this benchmark: map window 1,642 -> 7.0 ms, click 16.9 -> 0.6 ms, 200 users at p95 237 ms, no new service. Keep the WKT column during the change and compare. Use plain bounding-box columns, not the R-tree, for the picture-tile footprints (6.8). Add an index on the run id of `monitoring_change_features`.
3. **Remove the duplicated polygons** (3,406 scan results were stored twice with different polygon counts; the canonical change store introduced on 2026-11-21 is the place to finish this).
4. **Plan the move to PostgreSQL + PostGIS (a release build) for the shared store**, to be triggered by any of: sustained more than about 250 concurrent users; a second backend process or high availability; more than about 100 writes per second; reports that must read while the application writes. It is the only stack that held 800 users and 10x data in this benchmark.
5. **Treat ShaktiDB + ShaktiGIS as the home for users and access data (as today), not yet for the map read path.** Re-run this benchmark (one command) after each release; it becomes a candidate when window queries are within 2x of PostGIS, `ST_DWithin` uses the index, the GiST index is not several times larger, and it passes the 200-user test. Gaps to close are listed in 5.1 and 6.8.
6. **Do not put GeoServer in the interactive path** (11-21 requests/s ceiling, fails at 50 users). Use it only for outside consumers of WMS/WFS, with its tile cache, in front of a PostGIS-complete database.

## 9. Limits of this benchmark (what it does not tell you)

* **Two data sizes.** 113,581 polygons and 10x that (1,135,810, shifted copies, so the polygons inside one map window stay about the same). A denser map, and 100x, were not measured.
* **High availability, backup and restore of PostgreSQL were not tested**; they are reasons to choose PostgreSQL that this benchmark does not measure. The 800-user PostGIS result has a p99 of 92 s caused by a few requests that waited while client processes started.
* **A shared, busy host** (load average 8-17): absolute milliseconds carry noise; relative differences between engines are large compared with the run-to-run spread (section 4.6), but small differences (a few milliseconds, or 10-20%) should not be over-read.
* **The 200-user tests drove the data layer, not the browser**, with think time 3 s and a fixed request mix; real people differ (a different mix, bursts at the start of a shift). The wiring test (6.11) used a deliberately trend-heavy mix; the 4 requests/s and 35 requests/s figures are for those mixes and move with the mix. Writes during the 200-user runs were not part of the map mix (writes were measured separately in 6.5 and, for GeoInt's code, in 6.11).
* **The application was not driven through a browser.** The data layer was measured directly; network latency to a user's browser and map drawing time are on top of every number here, the same for every stack.
* **GeoServer's tile cache (GeoWebCache) was not exercised.** Repeated tile requests served from cache would be much faster than the uncached WFS/WMS measured; the benchmark measures cold, uncached service.
* **Reads were measured with the data cached in memory** (the data set fits in RAM for every engine; warm-up requests precede timing). A cold-cache first request is slower in all of them.
* **Raster operations in Part I** were out of scope for the vector SQL query benchmarks. **Part II (Sections 11–16) directly addresses raster imagery serving, the 100MB+ NAS loading bottleneck, and high-concurrency multi-user delivery.**
* The reference **PostGIS is a 3.7.0dev build**, not a release.
* DuckDB statements were run through cursors of one process **without** GeoInt's global lock (section 6.9); with the lock, as GeoInt is wired today, the numbers are those of 6.11. A different threading design would change the DuckDB concurrency numbers.

## 10. How to repeat it

Everything is in `tools/db_latency_bench/`:

```bash
# data: export the benchmark tables to CSV (the 2026-11-21 run exported them from the PostGIS "bench" database with psql \copy ... csv header, geometry as WKT), then:
# stack: ShaktiDB+ShaktiGIS (shaktigis-runtime:eval, mask its initdb folder), PostGIS, GeoServer, one pinned Docker network (docs: how this run was built)
tools/db_latency_bench/pg_settings.sh on                 # identical PostgreSQL-family settings
tools/db_latency_bench/make_samples.py   <host> <user> samples.json
tools/db_latency_bench/build_duck_spatial.py export/ duck_spatial.duckdb
psql -f load_pg.sql                                      # load both PostgreSQL engines
psql -f shakti_geoserver_shim.sql  &&  tools/db_latency_bench/setup_geoserver.sh
tools/db_latency_bench/run_all.sh  <work folder>          # check, single, concurrency, writes, plans (about 1.5 hours)
python3 tools/db_latency_bench/report.py <work folder>/results   # the tables of this document
```

| File | Purpose |
|---|---|
| `bench.py`, `common.py` | the harness: engines, workloads, phases |
| `make_samples.py` | draws the fixed request sets |
| `build_duck_spatial.py` | builds the DuckDB + spatial copy and times each step |
| `pg_settings.sh` | identical server settings for ShaktiDB and PostGIS |
| `shakti_geoserver_shim.sql`, `setup_geoserver.sh` | GeoServer compatibility shim and layer publication |
| `run_all.sh`, `report.py` | orchestration and tables |
| `duck_probe.py` | the DuckDB R-tree / spatial-join probe of 6.8 |
| `build_duck_asis.py` | rebuilds A0 (polygons as WKT text, GeoInt's table names) from the same export |
| `run_users.sh`, `run_users2.sh`, `users_multi.py` | the 200 / 400 / 800-user tests (virtual users with think time, connection pool, several client processes) |
| `bench_app.py` | GeoInt's own functions under N users through the 40-thread pool and the real locks (6.11) |
| `make_scaled.py`, `load_scaled.sh`, `run_scale.sh` | the 10x data set and its tests (6.12) |
| `pg_cost_probe.sql` | one-core per-polygon cost probe that explains ShaktiGIS vs PostGIS (6.14) |
| `results/run3_200users_scale/` | raw results of the 2026-11-21 run (JSON, `docker stats` CSV, logs) |
| `results/run2_final/` | final raw results (JSON per engine and phase, `docker stats` CSV); `results/run1_first_pass/` is the first pass with the unfair settings |
| `results/ingest/` | load and build logs, function lists, probe output, the generated tables |

The benchmark containers (`geoint-bench-shakti`, `-postgis`, `-geoserver`, network `geoint-bench-net`, three data volumes) were stopped, not deleted, when the run ended. They hold no GeoInt secrets and nothing of production; remove them with `docker rm` and `docker volume rm` when they are no longer wanted.

---

# Part II: NAS Image Loading & Multi-User Concurrency for 100MB+ Rasters

> **What is measured and what is an estimate in Part II (added 2026-11-21).**
> *Measured* (section 6.13): the size of the stored mosaics (mean 3.1 MB, maximum 58.8 MB, none at 100 MB or more in a 600-file sample) and the NAS read throughput under concurrent readers (about 85-110 MB/s in total, however many readers). *Everything else in sections 11-15* (15-45 s loads, 120 ms cold tiles, 1-2 ms warm hits, GPU memory sizes, the comparison matrix) is **a design estimate from the architecture and from typical figures, not a measurement on this system.** It tells you which design to prefer, not what you will see in milliseconds. "100 MB+" is the size a larger monitored area *will* produce (a 20 km area is already 59 MB), not what the NAS holds today. Measure the first tile endpoint with the same method as Part I (virtual users, think time, p95) before quoting its numbers.

## 11. The Problem: Large Image Loading from NAS Under Multi-User Concurrency

### 11.1 Problem Statement & Real-World Symptoms
In satellite intelligence operations, imagery files are substantial: high-resolution orthomosaics, pan-sharpened visual passes, and change-detection difference rasters can reach **100 MB or more** for large areas (**measured today: mean 3.1 MB, maximum 59 MB**, section 6.13). In GeoInt, these rasters reside on a central Network Attached Storage (NAS) appliance mounted into the host system via CIFS/SMB or NFS (under paths like `\\nas\imagery\...` or `/mnt/nas/...`).

When multiple analysts (e.g., 5 to 30 concurrent users) open review dashboards, examine change alerts, or scrub through the historical timeline:
- **Load latency explodes**: Single image load times jump from ~2 seconds (idle) to **15–45+ seconds** under concurrent access.
- **Frontend interface freezes**: Browsers experience severe UI stutter, dropped frames (<10 FPS), unresponsive pan/zoom controls, and frequent WebGL context crashes ("Out of Memory" or "WebProcess crashed").
- **Backend API starvation**: Unrelated API calls (such as spatial polygon queries, alert listings, and health probes) queue behind slow image streaming transfers, degrading the entire application.

### 11.2 Root Cause Analysis Across the 4 System Layers

```
[NAS Storage] ===(CIFS/NFS 1Gbps)===> [FastAPI Backend] ===(HTTP Wire)===> [Reverse Proxy / CDN] ===> [Browser / MapLibre]
   Layer 1                               Layer 2                                Layer 3                     Layer 4
 Disk & Network                      ASGI Thread Pool                       Network Wire & Cache          WebGL / GPU Texture
 IOPS Thrashing                     Streaming Saturation                    Revalidation (max-age=0)      Decompression Bloat
```

#### Layer 1: NAS Storage Link & Network Protocol Overhead
1. **Bandwidth Saturation on the Storage Link**:
   - Standard departmental NAS links operate at 1 Gbps (theoretical maximum throughput $\approx 125\text{ MB/s}$, real-world payload $\approx 100-110\text{ MB/s}$).
   - If 12 analysts open a 100 MB image at the same time:
     $$\text{Total Data} = 12 \times 100\text{ MB} = 1.2\text{ GB} = 9.6\text{ Gbits}$$
   - On a 1 Gbps link, raw wire transfer alone requires:
     $$\frac{9.6\text{ Gbits}}{1\text{ Gbps}} \approx 9.6\text{ to }12\text{ seconds}$$
     This assumes zero protocol overhead and perfectly fair queueing. Under SMB/CIFS, packet framing and window acknowledgement inflate this to 15–20+ seconds.
2. **Rotational / Array Disk IOPS Thrashing**:
   - When 15 clients issue parallel sequential reads against different large files, the NAS disk array heads thrash across physical disk platters (or flash cache pages), converting sequential throughput (150 MB/s) into random seek operations (dropping sustained read rate to 10–25 MB/s).
3. **CIFS/SMB File Handle & Locking Overhead**:
   - CIFS/SMB mounts are notorious for lease negotiation latency, opportunistic locking (oplocks), and `Stale file handle` disconnects under high concurrency. Every access involves roundtrip negotiation before data bytes begin streaming.

#### Layer 2: Backend ASGI / FastAPI Server Starvation
1. **Monolithic `FileResponse` Streaming**:
   - The current GeoInt endpoint (`/mosaics/image/{mosaic_id}`) reads the full file from NAS and streams it via Starlette's `FileResponse`.
   - Streaming a 100 MB file over an analyst's network connection at, say, 20 Mbps takes 40 seconds. During those 40 seconds, an ASGI/FastAPI worker thread or socket buffer remains tied up handling this single response.
2. **Cache Headers Defeating Browser Reuse**:
   - `modules/mosaics/api.py` emits:
     `headers={"Cache-Control": "public, max-age=0, must-revalidate"}`
   - This explicitly instructs client browsers **never** to serve the image from local disk cache without a round-trip revalidation (`304 Not Modified`). When 20 users pan, zoom, or toggle layers, their browsers flood the backend with re-requests.

#### Layer 3: Viewport Scale Mismatch (98% Wasted Bandwidth)
- A standard workstation monitor displays $1920 \times 1080$ pixels (approx. 2.07 megapixels).
- A 100 MB GeoTIFF or PNG commonly measures $10,000 \times 10,000$ pixels = **100 megapixels**.
- When an analyst zooms out to inspect a 40 km AOI, the server sends all 100,000,000 pixels across the network. The browser downsamples that data onto 2,000,000 screen pixels.
- **Result: Over 98% of the data transferred across the NAS, backend, and client network is instantly discarded without ever being seen by the user.**

#### Layer 4: Client-Side Browser & WebGL GPU Texture Exhaustion
- GeoInt currently renders mosaics in MapLibre GL as a monolithic **Image Source** (`type: 'image'`).
- Browsers do not render compressed PNGs directly on the GPU. The browser must decompress the image into an uncompressed RGBA bitmap:
  $$\text{Uncompressed Memory} = 10,000 \times 10,000 \times 4\text{ bytes (RGBA)} = 400\text{ MB RAM}$$
- When comparing two mosaics ("before" and "after" for change detection), the browser allocates **800 MB of GPU texture memory**.
- On analyst machines with integrated graphics or multiple tabs open, this triggers WebGL context loss, browser freeze, and memory crashes.

### 11.3 The "NAS is Fast" Paradox: Why Does Everyone Say NAS is Fast, but GeoInt Suffers High Latency?

A common question is: *"People say NAS is as fast as local storage. Am I doing something wrong, or why does GeoInt experience 15–45 second delays fetching images from NAS?"*

You are not doing anything wrong in terms of mounting the NAS, but **the way GeoInt is asking the NAS for data triggers every worst-case operational characteristic of network-attached storage**:

| What People Mean by "NAS is Fast" | What GeoInt Actually Does During Multi-User Browsing | Result in Production |
|---|---|---|
| **Single-user sequential copy**: 1 user copies 1 large movie or backup file over Gigabit Ethernet. | **Multi-user concurrent streaming**: 10–20 analysts concurrently request different 100 MB image files. | **Bandwidth Collapse**: 1 Gbps link = 125 MB/s maximum theoretical bandwidth. $15 \times 100\text{ MB} = 1.5\text{ GB}$. Wire transfer alone requires 12–15 seconds minimum. |
| **Sequential disk reads**: Disk heads read adjacent sectors consecutively at 150+ MB/s. | **Concurrent random seeks**: Multiple users read different files at different offsets. | **IOPS Thrashing**: Rotational disk arrays drop from 150 MB/s sequential down to 10–25 MB/s random seek throughput. |
| **Local disk bus latency**: NVMe PCI-e bus latency is 0.02–0.05 ms; SATA SSD is 0.1 ms. | **Network SMB/CIFS roundtrips**: Every 64 KB block requires SMB protocol packets, lease locks, and ACKs over network. | **Protocol Latency Multiplication**: A 100 MB file requires ~1,600 SMB read chunks. At 0.5–2 ms latency per roundtrip under network contention, transport time climbs into seconds. |
| **Transferring data that is actually needed**. | **Transferring 100 Megapixels to display 2 Megapixels**. | **98% Wasted Work**: The NAS, server NIC, backend ASGI processes, and browser GPU are pushed to exhaustion to transfer 98 MB of pixel data that gets immediately discarded. |

The conclusion: **NAS is fast for sequential operations on a shared network, but it cannot act as a high-concurrency real-time rendering engine if you treat it as a dumb file server pushing 100 MB monolithic files to web clients.**

---

## 12. Architectural Solutions & Technical Methods

To eliminate this bottleneck, we analyze five architectural methods used in modern geospatial platforms.

### Method 1: Cloud-Optimized GeoTIFF (COG) + HTTP Range Requests (Direct Client Read)
- **Concept**:
  A Cloud-Optimized GeoTIFF (COG) is a standard GeoTIFF file structured specifically for HTTP streaming. It features:
  1. **Internal Tiling**: Pixels are arranged in rectangular tiles ($256 \times 256$ or $512 \times 512$ pixels) rather than traditional horizontal scanlines.
  2. **Internal Overviews (Pyramids)**: Pre-downsampled levels ($1:2, 1:4, 1:8, 1:16, 1:32$) embedded within the file.
  3. **Structured Header (Ghost / IFD)**: File metadata and byte-offset pointers for every internal tile and overview are positioned at the very beginning of the file.
- **Operation**:
  Using `geotiff.js` or OpenLayers/MapLibre COG plugins, the client issues HTTP GET requests with the `Range: bytes=start-end` header. To display a map viewport, the client:
  1. Requests the first 16 KB of the COG to read the IFD headers (cached forever).
  2. Identifies the required overview level based on screen zoom.
  3. Requests *only* the specific 8–15 internal tiles visible in the viewport ($8 \times 40\text{ KB} \approx 320\text{ KB}$).
- **Latency**: Initial view in ~400 ms; subsequent pans in ~80 ms.
- **Bandwidth Reduction**: >98% reduction on the wire.
- **Trade-off**: Requires client-side WebAssembly / JS decoding of raw TIFF tiles in the browser, which increases client CPU consumption.

### Method 2: Dynamic Raster Tile Server (TiTiler / Rio-Tiler / Custom FastAPI) with WebP
- **Concept**:
  A lightweight server-side tiling engine sits between the NAS storage and the web frontend. The web frontend speaks standard slippy-map raster tile protocol (`/tiles/{z}/{x}/{y}.webp`).
- **Operation**:
  1. The client browser makes standard XYZ tile requests: `GET /api/v1/mosaics/{id}/tiles/15/2345/1678.webp`.
  2. The tile server (built with `rio-tiler` or TiTiler) opens the COG located on the NAS. Because GDAL/rio-tiler supports range-reads (via `/vsicurl/` or directly over local file seek), it reads *only* the few kilobytes corresponding to tile `(z, x, y)`.
  3. The server resamples the pixel matrix, applies dynamic contrast/gamma or color palettes if needed, compresses the slice to **WebP**, and returns it in ~15–30 ms.
- **Advantages**:
  - The browser receives small ($256 \times 256$), lightweight WebP tiles (~20–45 KB each).
  - MapLibre GL natively supports raster tile sources (`type: 'raster'`) with hardware-accelerated tile swapping and smooth zoom transitions.
  - Zero heavy TIFF decoding in JavaScript.
  - Dynamic analytical capabilities: Analysts can adjust contrast, stretch histograms, or toggle false-color composites dynamically on the server without downloading the raw file.

### Method 3: Static Pre-Tiled Pyramids (XYZ / MBTiles)
- **Concept**:
  Instead of rendering tiles on demand, the entire pyramid of tiles is generated upfront at ingestion time using tools like `gdal2tiles.py` or `rasterio` into an SQLite-based `.mbtiles` container or directory tree (`/{z}/{x}/{y}.webp`).
- **Operation**:
  When a user requests a tile, Nginx or a lightweight Go tile server (such as Martin) reads the static file or SQLite blob and streams it.
- **Latency**: **0.5 to 2.0 ms** per tile (pure static file transfer).
- **Trade-offs**:
  - **Storage Amplification**: Pre-generating all zoom levels (e.g. zoom 12 to 18) adds 33% to 45% storage overhead per mosaic on the NAS.
  - **Ingest Latency**: Generating static tiles for a 100 MB+ mosaic takes 30 to 120 seconds of CPU processing before the image becomes viewable in GeoInt.
  - **Zero Dynamic Adjustments**: Contrast stretching, band mixing, and threshold masking cannot be adjusted without re-rendering the entire pyramid.

### Method 4: Multi-Tiered Intelligent Caching Architecture (The Scalable Standard)
To achieve sub-5ms performance for hundreds of concurrent analysts while keeping the NAS completely insulated from traffic spikes, production geospatial systems employ a 4-tier caching hierarchy:

```
[User Browser]
      │ (Tier 1: Browser Cache - 0 ms, 0 bytes wire transfer)
      ▼
[Nginx Reverse Proxy on Backend Host]
      │ (Tier 2: Local NVMe SSD Tile Cache - 1 ms, absorbs 90%+ of requests)
      ▼
[Dynamic Tile Worker (TiTiler / Rio-Tiler)]
      │ (Tier 3: Local NVMe COG Read-Through Scratch Cache - 5 ms)
      ▼
[NAS Storage Appliance (CIFS/NFS Master)]
        (Tier 4: Durable Golden Store - Accessed once per mosaic or sparse byte-range)
```

1. **Tier 1 (Browser Cache)**:
   - Mosaic tiles for historical and approved scan runs are immutable.
   - Response header: `Cache-Control: public, max-age=2592000, immutable` with strong ETags.
   - Any pan back to a previously viewed area costs **0 ms** and **0 bytes**.
2. **Tier 2 (Nginx Local NVMe Proxy Cache)**:
   - Nginx maintains an on-disk cache on the backend server's local NVMe SSD (`/data/cache/tiles/`).
   - Cache key: `$mosaic_id/$z/$x/$y`.
   - When Analyst A opens a mosaic, cold tiles are rendered and stored to local NVMe.
   - When Analysts B, C, D, ... Z view the same region or scan result, Nginx serves the tile directly from NVMe in **0.8 to 1.5 ms**. The Python backend and NAS are bypassed entirely.
3. **Tier 3 (Local NVMe Read-Through Scratch Cache for COGs)**:
   - When a mosaic is accessed, the COG file is lazily copied or sparse-cached to the local NVMe drive (`/data/cache/cogs/`).
   - Local NVMe delivers **3,500 MB/s sustained bandwidth and 500,000 IOPS**, compared to NAS CIFS/NFS delivering 100 MB/s and 500 IOPS. Subsequent tile operations seek locally at microsecond speeds.
4. **Tier 4 (NAS Golden Master)**:
   - The NAS remains the authoritative long-term repository, protected from concurrent I/O storms.

### 12.4 How Caching Works When You Cannot Cache Everything (Finite Cache Budget)

A primary operational concern is: *"Our total imagery library on the NAS is several terabytes. Our application server only has 30–100 GB of NVMe SSD space. We cannot cache everything. How will caching work in reality?"*

You **never need to cache the entire imagery catalog**. Caching in high-performance geospatial platforms works because of two fundamental principles: **Tile-Level Granularity** and **Locality of Reference**.

#### 1. Tile-Level Caching vs. File-Level Caching (The Mathematical Difference)
* **Whole-File Caching (Flawed Approach):**
  - If you cache entire 100 MB+ images, a 30 GB local cache holds only **300 images**. Once analysts look at 301 images, the cache fills up and starts evicting or thrashing.
* **Tile-Level Caching (The Geospatial Standard):**
  - Analysts rarely look at an entire 100 MB raster at 1:1 pixel resolution all at once; they look at a specific viewport (a military post, a border crossing, a runway).
  - A viewport at zoom 15 requires only **12 to 20 tiles**.
  - Encoded in WebP, each tile is only **~20 to 25 KB**.
  - Total data for that entire screen: $16 \text{ tiles} \times 25\text{ KB} = \mathbf{400\text{ KB}}$ (not 100 MB!).
  - In a **30 GB local NVMe cache**, you can store:
    $$\frac{30\text{ GB}}{25\text{ KB/tile}} = \mathbf{1,200,000\text{ active tiles!}}$$
  - 1.2 million tiles covers tens of thousands of active analyst viewing sessions across hundreds of AOIs simultaneously.

#### 2. Automatic LRU (Least Recently Used) Eviction
The cache maintains a strict upper size limit (e.g. `max_size=30g` in Nginx). You never have to manually clean or manage it:
* When the cache reaches capacity (e.g. 29.5 GB), the Nginx cache manager automatically purges the **Least Recently Used (LRU)** tiles.
* Cold tiles that haven't been viewed in 7 or 14 days are silently dropped to make room for new tiles.
* The local NVMe SSD never runs out of disk space.

#### 3. Geospatial Access Patterns (The 80/20 Rule)
Analyst viewing behavior naturally concentrates on a tiny fraction of data:
* **The 80/20 Rule:** 85% to 90% of daily user traffic accesses imagery from the **last 24 to 72 hours** (new scan passes and active change detection alerts) and a handful of high-priority border sectors.
* **Zoom-Level Invariance:** Low-zoom overview tiles (zoom levels 10–13, showing general topography and country-wide framing) are viewed by every analyst. Because there are very few overview tiles, they occupy **under 150 MB** of cache total and stay permanently cached in RAM/NVMe.
* Deep zoom tiles (zoom 17–19) are only pulled on demand for the exact 25 KB coordinates the analyst inspects.

#### 4. The Lifecycle of a Request: What Happens on a Cache Miss?
When an analyst opens an old historical image from 6 months ago that is NOT in the local cache:
1. **Request arrives:** Browser requests `GET /tiles/historical_9421/15/2345/1678.webp`.
2. **Nginx Cache Check (1 ms):** Cache MISS (tile not on local NVMe).
3. **Dynamic Tile Server:** Worker issues a fast byte-range read to the NAS (reading only ~40 KB from the COG overview on NAS, NOT the 100 MB file).
4. **Tile Rendered & Cached (Cold Latency: 120–180 ms):** The 256x256 WebP tile is generated in ~15 ms, sent to the browser, and written to Nginx's NVMe cache directory.
5. **Subsequent Accesses (Warm Latency: 1 ms):** If that analyst pans back, zooms out and in, or another analyst opens the same alert 10 seconds later, Nginx serves it from local NVMe in **0.8–1.5 ms**. The NAS receives 0 additional requests.

---

### Method 5: Modern Web Delivery Formats (WebP / AVIF) & HTTP/2 Multiplexing
- **Compression Efficiency**:
  - Legacy PNG (lossless 24-bit): ~120 KB per $256 \times 256$ tile.
  - JPEG (quality 85): ~35 KB per tile (no alpha/transparency support; poor for boundary masks).
  - **WebP (quality 85, lossy with alpha)**: **~18–24 KB per tile** (5x smaller than PNG, preserves alpha masks for irregular scan boundaries).
  - **AVIF**: ~12–16 KB per tile (slightly higher encoding CPU overhead).
- **HTTP/2 & HTTP/3 Transport**:
  - In HTTP/1.1, browsers limit concurrent connections to 6 per domain, causing head-of-line blocking when a map requests 30 tiles at once.
  - Enabling HTTP/2 on the Nginx front-end enables **request multiplexing** over a single TCP connection, allowing 30+ tiles to stream in parallel with zero connection setup overhead.

---

## 13. Detailed Multi-Dimensional Comparison Matrix (design estimates, not measured)

| Evaluation Dimension | Current GeoInt Architecture (Monolithic PNG from NAS) | Method 1: COG + Client HTTP Range Requests | Method 2: Dynamic Tile Server (TiTiler/rio-tiler) + NVMe Cache | Method 3: Static Pre-Tiled Pyramids (XYZ / MBTiles) | Method 4: Multi-Tiered Architecture (COG + TiTiler + Nginx NVMe Cache) |
|---|---|---|---|---|---|
| **Initial Viewport Load Latency (100MB image)** | **12,000 – 35,000 ms** (12–35 s) | 400 – 900 ms | 150 – 300 ms (cold) / 15 ms (warm) | **10 – 30 ms** | **120 ms (cold) / <2 ms (warm)** |
| **Pan / Zoom Response Latency** | Full re-download or severe UI stutter | 70 – 180 ms | 20 – 40 ms | **1 – 3 ms** | **1 – 3 ms (Nginx NVMe hit)** |
| **Network Data Transferred per Viewport** | **100 MB+** | ~600 KB – 1.2 MB | ~300 KB – 700 KB (WebP) | ~300 KB – 700 KB | **~300 KB – 700 KB** |
| **NAS Bandwidth at 20 Concurrent Users** | **2,000 MB (100% saturates 1 Gbps link)** | ~15 – 25 MB | ~8 – 15 MB | **0 MB (Zero NAS traffic)** | **<2 MB (Cold misses only; 99.9% shielded)** |
| **NAS Disk IOPS Thrashing** | **Extreme** (Random head thrashing) | Moderate (Multiple byte-range seeks) | Very Low (Sequential window reads) | **None** (Static tiles on local/web disk) | **Negligible** |
| **Backend Server CPU Load** | High (Streaming open sockets) | Zero (Static file server handles ranges) | Moderate (~8 ms C-lib per tile) | Zero (Pure static file serving) | **Ultra Low** (95% hits served by Nginx) |
| **Client Workstation RAM / GPU Memory** | **400 – 800 MB** (High crash risk) | 60 – 120 MB | **25 – 45 MB** | **25 – 45 MB** | **25 – 45 MB** |
| **Storage Amplification on NAS** | **1.0x** (Baseline) | 1.08x – 1.12x (+8–12% for overviews) | 1.08x – 1.12x | **1.35x – 1.45x (+35–45%)** | 1.08x – 1.12x on NAS (+ local cache pool) |
| **Ingestion Pipeline Delay** | 0s (Raw write) | 2 – 5 seconds (`rio-cogeo`) | 2 – 5 seconds (`rio-cogeo`) | **45 – 180 seconds** (Full pyramid generation) | 2 – 5 seconds (`rio-cogeo`) |
| **Dynamic Visual Adjustments (Stretch/Bands)** | Impossible (Baked in PNG) | Yes (Client-side WebGL shaders) | **Yes (Server-side dynamic on-the-fly)** | Impossible (Static pixels pre-rendered) | **Yes (Server-side dynamic on-the-fly)** |
| **MapLibre Frontend Implementation** | Simple Image Source (Laggy) | Complex (`geotiff.js` custom layer) | **Standard Slippy Map Raster Source** | **Standard Slippy Map Raster Source** | **Standard Slippy Map Raster Source** |
| **Operational Complexity** | Low (Existing, but broken under load) | Medium (CORS, Range headers required) | Medium (FastAPI / TiTiler container) | High (Batch tile generation jobs) | Medium-High (Nginx cache + TiTiler) |

---

## 14. Step-by-Step Implementation Blueprint for GeoInt

Here is the exact engineering plan to eliminate the 100MB+ image loading bottleneck in GeoInt.

### Step 1: Standardize Pipeline Ingestion on Cloud-Optimized GeoTIFF (COG)
In GeoInt's change detection postprocessing (`capabilities/change_detection/postprocessing.py`) and COG generator (`infrastructure/raster/cog.py`), ensure all mosaics and scan outputs are written directly as valid COGs:

```python
# infrastructure/raster/cog.py enhancement
from rio_cogeo.cogeo import cog_translate
from rio_cogeo.profiles import cog_profiles

def convert_to_optimized_cog(src_path: Path, dest_cog_path: Path) -> Path:
    """Convert raw GeoTIFF or PNG to COG with internal tiling and overviews."""
    profile = cog_profiles.get("deflate")  # or "webp" for RGB visual rasters
    profile.update({
        "blockxsize": 256,
        "blockysize": 256,
        "predictor": 2,          # Horizontal differencing for higher compression
        "zlevel": 6,
    })
    
    config = {
        "GDAL_NUM_THREADS": "ALL_CPUS",
        "GDAL_TIFF_INTERNAL_MASK": "TRUE",
        "GDAL_TIFF_OVR_BLOCKSIZE": "256",
    }
    
    atomic_write(dest_cog_path, lambda tmp: cog_translate(
        src_path,
        str(tmp),
        profile,
        config=config,
        overview_resampling="bilinear",
        overview_level=5,        # Pyramids: 1:2, 1:4, 1:8, 1:16, 1:32
        in_memory=False,
        quiet=True
    ))
    return dest_cog_path
```

### Step 2: Implement Dynamic Raster XYZ Tiling Endpoint
Add an asynchronous tile endpoint in `services/satellite_imagery_service/geoint/src/geoint/modules/imagery/mosaics/api.py` utilizing `rio-tiler`:

```python
# modules/mosaics/api.py
from fastapi import APIRouter, Response, HTTPException
from rio_tiler.io import Reader
from rio_tiler.profiles import img_profiles

@router.get("/tiles/{mosaic_id}/{z}/{x}/{y}.webp")
async def get_mosaic_tile(mosaic_id: int, z: int, x: int, y: int) -> Response:
    """Serve dynamic 256x256 WebP map tile directly from COG via byte-range reads."""
    cog_path = resolve_cog_path(mosaic_id)
    if not cog_path or not cog_path.is_file():
        raise HTTPException(status_code=404, detail="Mosaic COG not found")
        
    try:
        # rio-tiler reads only the specific overview and byte-range needed
        with Reader(str(cog_path)) as cog:
            img = cog.tile(x, y, z, tilesize=256)
            # Render tile to WebP format (lossy quality 85 with alpha mask)
            content = img.render(img_format="WEBP", **img_profiles.get("webp", quality=85))
            
        return Response(
            content=content,
            media_type="image/webp",
            headers={
                "Cache-Control": "public, max-age=2592000, immutable",
                "X-Tile-Coord": f"{z}/{x}/{y}"
            }
        )
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Tile out of bounds or unreadable")
```

### Step 3: Configure Nginx NVMe Reverse-Proxy Tile Cache
Add an Nginx caching rule on the host/gateway to intercept tile requests before they reach Python/FastAPI:

```nginx
# /etc/nginx/conf.d/geoint_tile_cache.conf

# Local NVMe SSD directory for cached map tiles
proxy_cache_path /data/cache/nginx_tiles 
    levels=1:2 
    keys_zone=geoint_tiles:100m 
    max_size=30g 
    inactive=14d 
    use_temp_path=off;

server {
    listen 8096;
    server_name _;

    # Intercept raster tile requests
    location ~* ^/api/v1/mosaics/tiles/([0-9-]+)/([0-9]+)/([0-9]+)/([0-9]+)\.webp$ {
        proxy_pass http://127.0.0.1:8000;  # Backend ASGI
        proxy_cache geoint_tiles;
        proxy_cache_key "$1/$2/$3/$4";
        
        # Cache successful tiles for 14 days
        proxy_cache_valid 200 14d;
        proxy_cache_valid 404 1m;
        
        # Cache lock prevents thundering herd against NAS when 20 users request same tile
        proxy_cache_lock on;
        proxy_cache_lock_timeout 5s;
        
        # Serve stale tile if backend is briefly restarting
        proxy_cache_use_stale error timeout updating http_500 http_502 http_503;
        
        add_header X-Cache-Status $upstream_cache_status;
        add_header Cache-Control "public, max-age=1209600, immutable";
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
    }
}
```

### Step 4: Update MapLibre GL Frontend
Replace the slow monolithic `image` source in the frontend with a standard hardware-accelerated `raster` tile source:

```typescript
// frontend/geoint/src/components/MapViewer.tsx

// Remove old monolithic image source:
// map.addSource('mosaic-image', { type: 'image', url: `/api/v1/mosaics/image/${id}`, coordinates: ... });

// Add performant, smooth tiled raster source:
map.addSource(`mosaic-raster-${mosaicId}`, {
  type: 'raster',
  tiles: [
    `/api/v1/mosaics/tiles/${mosaicId}/{z}/{x}/{y}.webp`
  ],
  tileSize: 256,
  bounds: [west, south, east, north],
  minzoom: 10,
  maxzoom: 19
});

map.addLayer({
  id: `layer-mosaic-${mosaicId}`,
  type: 'raster',
  source: `mosaic-raster-${mosaicId}`,
  paint: {
    'raster-opacity': 1.0,
    'raster-fade-duration': 150   // Smooth fade between tile pyramid levels
  }
});
```

---

## 15. The Unified Final Recommendation for GeoInt

Combining the results of **Part I (Vector Database Layer)** and **Part II (Raster NAS Serving)** yields a clear, highly coherent architecture:

| System Layer | Current State | Immediate Best Approach (Low Effort, High Impact) | Long-Term Target (Full Scale) |
|---|---|---|---|
| **Vector Geometry Database** | DuckDB (polygons stored as WKT text, no spatial index) behind one global lock | **Fix the lock / cache wiring (section 6.11), then DuckDB + Spatial (`GEOMETRY` + R-tree): 200 users at p95 237 ms, measured** | **PostgreSQL + PostGIS (release build)** once sustained users exceed about 250, a second backend process or HA is needed, or writes exceed about 100/s: 800 users at p95 264 ms, measured |
| **Vector Map Window Query** | 1,642 ms | **7.0 ms (234x faster)** | **7.0 ms** |
| **Vector Click Lookup** | 16.9 ms | **0.6 ms (29x faster)** | **0.2 – 0.6 ms** |
| **Raster Storage Format** | Monolithic flat PNG / unindexed GeoTIFF on NAS | **Cloud-Optimized GeoTIFF (COG) with Deflate/WebP & internal overviews** | **COG on MinIO / S3 Object Store gateway** |
| **Raster Serving Protocol** | Monolithic `FileResponse(png)` (100MB+ per request) | **Dynamic XYZ Raster Tile Server (`rio-tiler`) serving 256x256 WebP** | **TiTiler microservice + HTTP/2 streaming** |
| **Image Loading Latency** | **12,000 – 35,000 ms for 100 MB+ files (estimate); measured today: 3 MB mosaic about 0.05 s alone, 1.4 s median with 64 concurrent readers** | **120 ms (cold) / <2 ms (warm NVMe cache)** | **<1 ms (Edge / Nginx cached)** |
| **Data Transferred per Map View** | **100 MB+** | **300 – 700 KB (99.5% reduction)** | **300 – 700 KB** |
| **NAS Bandwidth Saturation (20 users)** | **Saturates 1 Gbps link (2.0 GB transferred)** | **<2 MB transferred (99.9% shielded)** | **0 MB (Absorbed by NVMe Cache Tier)** |
| **Frontend Map Rendering** | Monolithic MapLibre Image Source (400MB GPU RAM, freezes) | **MapLibre Raster Tile Layer (`type: 'raster'`, `tileSize: 256`)** | **MapLibre Raster Tile Layer** |
| **OGC / GeoServer** | Not recommended for internal interactive UI | **Do not use GeoServer** (adds 3.8x–91x latency overhead) | Use only if external GIS third parties require WMS/WFS |

### Rollout Timeline:
1. **Week 1 (Day 1–3)**:
   - **Fix the wiring first (section 6.11):** read-only calls without the global lock, a trend cache sized for the active places and keyed on the data it reads.
   - Add `GEOMETRY` column and R-tree index in DuckDB (`INSTALL spatial; LOAD spatial;`).
   - Fix HTTP cache headers for static mosaics (`max-age=2592000, immutable`).
   - Clean up the 3,406 duplicated scan polygons.
2. **Week 2 (Day 4–7)**:
   - Implement `convert_to_optimized_cog` in ingestion pipeline using `rio-cogeo`.
   - Add dynamic `/tiles/{id}/{z}/{x}/{y}.webp` endpoint via `rio-tiler`.
   - Update MapLibre GL frontend to consume `/tiles/...` instead of `/image/...`.
3. **Week 3 (Day 8–10)**:
   - Configure Nginx local NVMe reverse-proxy caching with `proxy_cache_lock`.
   - Set up local scratch read-through cache for hot COGs.
   - Run multi-user concurrency stress tests with Locust / k6.
