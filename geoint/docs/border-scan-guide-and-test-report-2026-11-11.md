# Border scan — guide and full test report

Sikkim · Bhutan corridor, test run of **11 Nov 2026** on the production stack (port 8096). Compared **9 Nov (before)** with **10 Nov (after)**. Alert e-mails were off for the run. Times are IST (UTC+5:30).

**Contents:** 1 Overall numbers · 2 Tiles · 3 Time · 4 Each block · 5 Results · 6 Pause and resume · 7 Storage checks · 8 Findings · 9 Problems fixed · 10 How to run a border scan (guide)

## 1. Overall numbers (the whole region together)

| | |
|---|---|
| Region | Sikkim × Bhutan, 3 tiles on each side of the border |
| Scan targets | 16 blocks of 6 × 6 tiles (zoom 15), 679.6 km² of ground |
| Whole scan, start → end | **14:53:47 → 14:56:55 IST = 188 s (3 min 8 s)**, four blocks at a time |
| Tiles wanted | 1152 (16 blocks × 36 tiles × 2 dates) |
| Tiles downloaded | **764** (316 before + 448 after) = 66.3 % of what was wanted |
| Tiles Planet did not have | 388 |
| Data downloaded | 64.2 MB of tiles |
| Download time (both dates) | **514.0 s** added up over all blocks (254.7 before + 259.3 after) = 32.1 s per block, about 0.67 s per tile |
| Change-detection time | **174.2 s** added up over 15 blocks = 11.6 s per block |
| Total work of all stages | 700.6 s (more than 188 s because four blocks ran at once; ≈ 128 s of real time for downloads and ≈ 44 s for change detection, an estimate) |
| Blocks | 15 completed, 0 failed, 1 without a before picture (04076-02301: no Planet scene for 9 Nov) |
| Change found | 329 415 m² in 205 shapes |
| Alerts | 13 (in the bell, marked *Border scan*; none e-mailed) |

## 2. Tiles: wanted, downloaded, missing

A block is 36 tiles. Planet does not cover every tile on every day, so edge blocks have fewer; missing tiles stay transparent in the mosaic.

| Block | Before (9 Nov) | After (10 Nov) | Missing | Tile data |
|---|---:|---:|---:|---:|
| 04076-02301 | 0 / 36 | 32 / 36 | 40 | 2.9 MB |
| 04076-02302 | 2 / 36 | 36 / 36 | 34 | 2.6 MB |
| 04076-02303 | 10 / 36 | 36 / 36 | 26 | 3.5 MB |
| 04077-02300 | 16 / 36 | 26 / 36 | 30 | 3.5 MB |
| 04077-02301 | 31 / 36 | 36 / 36 | 5 | 4.4 MB |
| 04077-02302 | 36 / 36 | 36 / 36 | 0 | 6.7 MB |
| 04077-02303 | 36 / 36 | 36 / 36 | 0 | 6.3 MB |
| 04078-02299 | 36 / 36 | 36 / 36 | 0 | 6.3 MB |
| 04078-02300 | 17 / 36 | 18 / 36 | 37 | 3.0 MB |
| 04078-02301 | 36 / 36 | 36 / 36 | 0 | 7.4 MB |
| 04079-02298 | 36 / 36 | 32 / 36 | 4 | 5.7 MB |
| 04079-02299 | 2 / 36 | 36 / 36 | 34 | 3.3 MB |
| 04079-02300 | 10 / 36 | 10 / 36 | 52 | 1.3 MB |
| 04079-02301 | 36 / 36 | 36 / 36 | 0 | 6.3 MB |
| 04080-02299 | 9 / 36 | 3 / 36 | 60 | 0.6 MB |
| 04080-02300 | 3 / 36 | 3 / 36 | 66 | 0.1 MB |
| **Total** | **316 / 576** | **448 / 576** | **388** | **64.2 MB** |

* Complete blocks (36 / 36 on both days): 5 of 16.
* Weakest blocks: 04080-02300 (3 + 3 tiles), 04080-02299 (9 + 3) and 04079-02300 (10 + 10), at the edge of Planet's coverage.
* Stitched mosaics: 31 PNGs (15 blocks × 2 dates + the 10 Nov picture of the block with no before picture), all 1536 × 1536 px, each with a `.pgw`.

## 3. Time, stage by stage (added up over all 16 blocks)

| Stage | Total (s) | Blocks | Average per block (s) | Longest (s) |
|---|---:|---:|---:|---:|
| Planet scene search | 1.1 | 16 | 0.1 | 0.1 |
| **Download, after picture (10 Nov)** | 259.3 | 16 | 16.2 | 26.5 |
| Register after mosaic | 1.5 | 16 | 0.1 | 0.7 |
| Find the before picture | 1 | 16 | 0.1 | 0.2 |
| **Download, before picture (9 Nov)** | 254.7 | 16 | 15.9 | 51.7 |
| Quality metadata | 2.2 | 15 | 0.1 | 1.2 |
| **Change detection (incl. cloud model)** | 174.2 | 15 | 11.6 | 31.2 |
| Save change + alert | 5.8 | 15 | 0.4 | 1.5 |
| Prepare | 0.8 | 16 | 0 | 0.1 |

Downloads were 73 % of the work, change detection 25 %, everything else 2 %.

### Timeline

| Time (IST) | Event |
|---|---|
| 14:53:46 | operation created (16 targets) |
| 14:53:47 | scan queued, before 2026-11-09, after 2026-11-10, e-mails off |
| 14:53:51 | run started |
| 14:54:21 | pause requested |
| 14:54:24 | paused (3 s later) |
| 14:54:49 | resume requested after a 25 s pause |
| 14:54:52 | running again (3 s later) |
| 14:56:55 | last block finished; run completed |

## 4. Each block: time, tiles and result

| Block | Result | Start | End | Total s | Tiles before / after | Download before s | Download after s | Change detection s |
|---|---|---|---|---:|---:|---:|---:|---:|
| 04076-02301 | baseline_missing | 14:54:49 | 14:55:08 | 18.6 | 0 / 32 | 0.7 | 16 | 0 |
| 04076-02302 | completed | 14:55:44 | 14:56:21 | 37.1 | 2 / 36 | 9.9 | 17.5 | 9.5 |
| 04076-02303 | completed | 14:56:21 | 14:56:49 | 27.6 | 10 / 36 | 5.9 | 15.5 | 5.9 |
| 04077-02300 | completed | 14:56:37 | 14:56:55 | 18 | 16 / 26 | 5.1 | 7.6 | 5.1 |
| 04077-02301 | completed | 14:55:45 | 14:56:29 | 44.6 | 31 / 36 | 19.5 | 17.1 | 7.8 |
| 04077-02302 | completed | 14:55:44 | 14:56:37 | 53.1 | 36 / 36 | 20 | 16.8 | 16 |
| 04077-02303 | completed | 14:54:53 | 14:55:44 | 51.3 | 36 / 36 | 23.5 | 15.3 | 12 |
| 04078-02299 | completed | 14:53:47 | 14:55:21 | 93.5 | 36 / 36 | 48.5 | 26.5 | 16.8 |
| 04078-02300 | completed | 14:55:08 | 14:55:43 | 35.3 | 17 / 18 | 12 | 11.7 | 11.3 |
| 04078-02301 | completed | 14:56:12 | 14:56:54 | 41.8 | 36 / 36 | 14.8 | 16.5 | 10.3 |
| 04079-02298 | completed | 14:53:47 | 14:55:19 | 91.9 | 36 / 32 | 51.7 | 24 | 15.2 |
| 04079-02299 | completed | 14:53:47 | 14:54:53 | 65.2 | 2 / 36 | 9.1 | 23.7 | 31.2 |
| 04079-02300 | completed | 14:55:21 | 14:55:43 | 21.9 | 10 / 10 | 3.7 | 10.7 | 7.3 |
| 04079-02301 | completed | 14:55:21 | 14:56:12 | 51.1 | 36 / 36 | 21.8 | 14.9 | 14 |
| 04080-02299 | completed | 14:53:47 | 14:54:22 | 34.3 | 9 / 3 | 7.1 | 18.8 | 7.2 |
| 04080-02300 | completed | 14:56:29 | 14:56:43 | 13.8 | 3 / 3 | 1.4 | 6.7 | 4.7 |

## 5. Change-detection results

| Block | Changed m² | Shapes | Changed % of valid area | Valid km² of 42.4 | Cloud before / after | Alert |
|---|---:|---:|---:|---:|---:|---|
| 04076-02301 | - | - | - | - | - | none (no before picture) |
| 04076-02302 | 0 | 0 | 0 % | 0.439 | 0 % / 0.18 % | none |
| 04076-02303 | 5 982 | 3 | 0.11 % | 5.69 | 0.27 % / 1.49 % | minor |
| 04077-02300 | 37 582 | 23 | 0.45 % | 8.352 | 6.7 % / 11.52 % | minor |
| 04077-02301 | 1 744 | 4 | 0.01 % | 27.492 | 0.15 % / 3.42 % | minor |
| 04077-02302 | 75 551 | 33 | 0.21 % | 35.899 | 0.15 % / 3.29 % | minor |
| 04077-02303 | 14 379 | 16 | 0.04 % | 34.932 | 0.59 % / 4.99 % | minor |
| 04078-02299 | 50 021 | 22 | 0.37 % | 13.367 | 47.5 % / 42.42 % | minor |
| 04078-02300 | 4 168 | 7 | 0.03 % | 14.743 | 4.25 % / 1.95 % | minor |
| 04078-02301 | 21 707 | 17 | 0.06 % | 38.872 | 1.52 % / 1.71 % | minor |
| 04079-02298 | 90 338 | 47 | 0.41 % | 21.813 | 11.19 % / 19.52 % | minor |
| 04079-02299 | 1 561 | 2 | 2.52 % | 0.062 | 1.16 % / 0.45 % | notable |
| 04079-02300 | 8 571 | 10 | 0.15 % | 5.866 | 4.19 % / 6.13 % | minor |
| 04079-02301 | 12 858 | 19 | 0.04 % | 36.497 | 7.71 % / 6.13 % | minor |
| 04080-02299 | 4 952 | 2 | 0.47 % | 1.054 | 0.01 % / 0 % | minor |
| 04080-02300 | 0 | 0 | 0 % | 0.076 | 1.79 % / 1.81 % | none |

Change polygons never cover cloud (0 overlap in all 15 results). Blocks with a small valid area (04079-02299: 0.06 km²) are measured against very little ground, so their percentage is high.

## 6. Pause and resume
* Pause requested while blocks were in change detection → **paused 3 s later** ("Paused at a safe point"). During the 25-second pause **one block that was already past its last checkpoint finished (0 → 1) and no new block started**.
* Resume requested → **running again after 3 s**; the rest of the run completed normally. A pause never loses finished work.

## 7. Is everything stored correctly?
| Check | Result |
|---|---|
| Pictures on disk (`data/border-images/zoom_15/<block>/<date>`) | 16 blocks × 2 dates. 15 after-folders hold all 36 tiles; blocks at the edge of Planet's coverage hold fewer (2–32) and keep transparent gaps |
| Stitched mosaics | 31 PNGs, all 1536 × 1536 px, each with a `.pgw` |
| **PGW registration** | PGW bounds equal the corridor block's own tile bounds with **0.0° error**, no rotation terms, pixel size positive/negative as required; two dates of one block share the identical grid |
| Change results in the database | 15 change runs (model, thresholds, total/valid/changed area, cloud %, shapes) read back through the API |
| Change outputs on disk | GeoJSON, shapefile (`.shp/.shx/.dbf/.prj/.cpg`), mask, overlay, heatmap, cloud masks, PGW/TIF for every run |
| **Polygons vs cloud** | change polygons ∩ union of the before and after cloud = **0** for all 15 runs |
| Alerts | 13 in the bell and in the operations database (none e-mailed) |
| Timings | recorded per place and per stage (`GET /fortress/scan/runs/{run_id}/timings`) |

## 8. Findings
* **Partial Planet coverage.** Several blocks had only 2–10 of 36 tiles for one of the days, so their *valid area* was small (0.06–1 km² of 42 km²) and some still raised an alert because the change was measured against that small area. Recommendation: require a minimum valid area before alerting.
* **High cloud** on some blocks (up to 47 %); the cloud-union area is excluded from detection and never overlaps a change polygon.
* One block had no Planet scene for 9 Nov (`baseline_missing`); an operation run is not retried automatically, run it again later for that block.

## 9. Problems found while testing, and fixed
1. Downloads were written to the read-only NAS share and failed (`[Errno 30] Read-only file system`) — for the daily scan too. Pictures now go to a writable folder (`data/border-images`); border blocks download **exactly their own 6 × 6 tiles**.
2. A run on a date that already had a daily run would have replaced that run's items, and a second batch the same day replaced the first. Every operation run now has its own run record.
3. A scan that was running when the server restarted stayed "running" forever. It is now re-queued once at start-up (and places that failed only because of the read-only storage are retried).
4. The timing log could stop workers if its table did not exist yet at start-up; it can no longer affect a scan.
5. **Border alerts never reached the bell** (foreign key to the core places table) and the canonical copy failed the same way. Fixed; the 13 missing alerts were added. Border alerts are named *Border scan · operation · block* (not "Region") and have their own filter.
6. The operation now has a **Results** view (one row per block: change, area, cloud, alert, Open review).

## 10. How to run a border scan (step by step)

For administrators. Nothing is scanned until you press **Queue scan** (step 5). Steps 1–4 only plan: no pictures are downloaded and nothing is
written beyond the operation itself.

### 10.1 Choose what to scan (Places → Border corridor explorer)

Pick **one** of the three tabs under *Part of the border*:

| Tab | What you do | Result |
|---|---|---|
| **Whole border** | Tick one or more countries (nothing ticked shows every border) | The whole land border with those countries |
| **By state** | Tick a state for all of its borders, or only the country chips under it (e.g. *Sikkim – Bhutan*) | Only that state's part of the border |
| **Two points** | Click point A, then point B near the border (a third click starts again) | The stretch of border between the two points |

Then set **India-side tiles** and **Other-country tiles** (each tile is about 1 km). The strip is exactly *n* tiles from the border tiles on
each side, measured in a straight line. The map shows the strip; from zoom level 11 every tile is drawn as its own box.

Example used in testing: **Sikkim – Bhutan, 3 tiles on each side** = 45 border + 103 India-side + 91 other-side tiles (282 km²) =
**16 scan targets** (a target is a 6 × 6-tile square, 679.6 km² of ground in all).

### 10.2 Create the operation

Click **Set up a scan for this corridor**, give it a name, check the numbers (tiles, km², scan targets, ground covered) and **Create operation**.
This stores the plan only. You can edit or delete it later; blocks that stay keep their scan history.

### 10.3 Check the pictures exist (optional)

In *Scans & data → Data → Border*, an operation's row has a check for the Data Store (it looks for pictures, for the day before today by
default). Pictures that are missing are downloaded from Planet when the scan runs (this uses imagery credits).

### 10.4 Dry run

Open **Run** on the operation, set **Targets in this run** (1–500) and press **Dry run**. It lists the targets it would scan and queues nothing.

### 10.5 Choose the dates and queue the scan

In the Run dialog:

* **Default:** today's pictures are compared with yesterday's.
* **Manual dates:** tick **Choose the two dates to compare** and pick *Before* and *After*. The before day must be earlier than the after day
  and neither may be in the future. For the standard test use **Before 2026-11-09, After 2026-11-10**.

Untick **E-mail the alerts of this run** to keep the alerts in the app only (nothing is e-mailed), for example while testing.

Press **Queue scan**. Every run has its own run record, so it never replaces the daily scan of the same date or an earlier batch.
Only one scan can run at a time: if another scan is queued or running you are asked to wait.

### 10.6 Watch it, pause it, resume it

Follow progress on the scan progress panel (Settings → Scan). An administrator can use **Pause scan** / **Resume scan** or **Cancel** on that panel; a paused or
cancelled run can be resumed and keeps the places it already finished.

### 10.7 Read the times

After (or during) a run: `GET /fortress/scan/runs/{run_id}/timings` (administrators) returns the start and end time of the run and of each place,
and the seconds spent in every stage: searching, **downloading the before picture**, **downloading the after picture**, finding the baseline,
quality check, **change detection**, saving and alerting.

### 10.8 What you get

* **Results:** on the operation click **Results** (the clipboard icon). One row per block: the dates compared, the changed area and shapes, the percentage of the valid area, cloud before / after, the alert level and an **Open** button that opens the before / after review. It works even if no alert was raised.
* **Alerts:** one per block whose change reaches the thresholds in Settings (at least 500 m² and the percent or area rule). They appear in the bell and in *All alerts* as **Border scan · operation · block**, and have their own filter (*Scan type → Border scans*), so they never mix with the alerts of monitored places. They are e-mailed to the configured recipients unless the run was queued with e-mails off.
* **Change polygons never cover cloud:** the change mask is cleared under the union of the before and after clouds, and every polygon is then cut by the cloud-union polygons as a second guarantee (the test run found 0 overlap in all 15 results).
* **Times:** `GET /fortress/scan/runs/{run_id}/timings` (see sections 3 and 4 above for a real example).

### 10.9 Where things are stored

* Pictures for border targets: the writable folder `FORTRESS_BORDER_IMAGE_ROOT` (`/mnt/fortress-border-images`, host `data/border-images`),
  in the same `zoom_15/<place>/<date>` layout as the NAS. The NAS live-image share stays read-only.
* Change results: `FORTRESS_CHANGE_OUTPUT_ROOT`, temporary (removed after 48 h once the database holds the full run).
* Everything else (operations, runs, stage times, change polygons, alerts): the operations database.

### 10.10 Safety rules

* Do not switch an operation's automatic scan on while testing (it starts a scan at the next due time).
* A large corridor means thousands of targets and a lot of imagery credit: dry-run first.
* Local disk is limited; border pictures stay on disk until you remove them.
