# ADS-B module: UX audit (2026-10-09)

**Scope:** the ADS-B module at `/adsb-data/*` on the live deployment (`:8301`, frontend `:20261010g`).

**Method:**
- A headless Chrome walkthrough as `admin`, at 1600×1000, 1280×720 and 390×844.
- Every route and every detail-panel tab, plus the notification panel.
- The code behind each finding, under `src/pages/AdsBData/app/`.

Screenshots are in the session scratchpad (`tour/01..15`); they are not committed.

Severity:
- **P1** means analysts get a wrong or missing answer, or lose their place.
- **P2** means it is confusing or slow, but the work still gets done.
- **P3** is polish.

## P1: wrong place, wrong count, or lost context

| # | Where | What happens | Evidence | Suggested fix |
|---|---|---|---|---|
| 1 | Dashboard → select a flight | The map flies to the **first point of today's track**, not to the aircraft. TOY618 was over Bosnia, but the map landed on Bucharest (its origin), with the aircraft off-screen. | `context/FlightContext.jsx`, in the path-load effect: `setMapFocusTarget({lat: pathLatLon[0]…, zoom: 8.5})` runs after `selectFlight` has already flown to the live position, and overrides it. Screenshot `03`. | Focus on the live position, or on the last track point. Use the track only to fit bounds when there is no live position. |
| 2 | Flight list / map | **85% of aircraft are hidden by default.** Other and Unknown are unchecked, so the list shows 1,897 of 12,566. The only hint is a small `1897 / 12566 VISIBLE`. The Chat page meanwhile says "12,565 aircraft live". | `Sidebar/index.jsx` category toggles. Screenshot `02`. | Add a visible "Showing Military + UAV only · show all" chip on the map, and use the same count wording everywhere. |
| 3 | Detail panel: History vs Anomalies | For the same flight and day, History shows "Minor anomaly ×60, Rapid alt. change ×32", while the Anomalies tab says "No anomalies on 09/10/2026". | Screenshots `05` and the History tab. The two tabs read different sources: per-row flags in history versus the anomaly table. | Use one definition, or label them ("telemetry flags" vs "rule alerts") and link from one to the other. |
| 4 | Flight list (live) | **Cards reorder on every poll.** KAC301 was first at 15:48:08 and PSATN was first at 15:48:15, so analysts lose the card they were about to click. | Live mode returns `visibleFlights` in server order. Only Border mode sorts (`Sidebar/index.jsx` ~l.230). | Use a stable sort, for example alerts → watchlist → callsign, and keep the scroll anchored. |
| 5 | Notifications and toasts | **All 36 notifications are CRITICAL.** Toasts stack over the right-hand detail panel and covered the History rows during testing. Every alert has the same weight, so none of them stands out. | Bell panel, screenshot `07`. The toasts are in `Navbar.jsx`. | Use severity tiers, group alerts per aircraft, raise toasts only for genuine critical alerts, and place them clear of the detail panel. |

## P2: confusing or slow

| # | Where | Issue | Suggested fix |
|---|---|---|---|
| 6 | Everywhere | **Raw values are shown as labels:** `unknown`, `military_helicopter`, Model = `military`, ICAO type = `military`, and `462.1000061035156 kts` (watchlist). Rule metrics are shown as `heli_max_alt_ft`, `other_max_speed_kts`. | Add one display formatter for types and numbers, show "—" for placeholder values, and use readable names for rule metrics. |
| 7 | Detail → Overview | **"Military" appears 4 times** (badge, subtitle, Category, Aircraft type), and "Romania" twice. Identity rows are mostly "—". | Collapse the duplicates and hide empty rows behind "show all fields". |
| 8 | Layout | **Two icon-only rails** (the platform's and ADS-B's), 120 px with no labels. Two adjacent `»` buttons mean different things: the inner-rail toggle and "Filter options". | Label the inner rail (or show tooltips on hover), and use a different icon for filters. |
| 9 | Map, top right | **"↗ OVERVIEW" is clipped** behind Draw Geofence / Airports. It is visible in the user's own screenshot. | Put all map buttons in one toolbar that wraps. |
| 10 | Time bar at 1280×720 | **The LIVE button overlaps the speed buttons** and `300x` is cut off. Speed shows "1X" twice. | Make the time bar responsive: put the speed buttons in a dropdown below 1440 px. |
| 11 | Flight list | Cards are about 130 px tall, so only 4 of 1,897 fit on screen. | Add a compact row mode with one line per aircraft. |
| 12 | Selection | **Selection is not in the URL.** `?hex=` is read once and then deleted, so a selected aircraft can't be reloaded, bookmarked or shared. | Keep `?hex=` (and the tab) in the URL while a flight is selected. |
| 13 | Keyboard | There are no shortcuts: Esc does not deselect or close panels, and arrow keys do not step through the History rows. | Esc closes the top panel. ↑/↓ steps through History rows (focusing the map, as a click does). |
| 14 | Statistics | In Live mode, "Total telemetry observations 12,565" is the same number as unique flights, so it adds nothing. "3 Active Feeds" is shown while OpenSky is 0. "117 live anomalies" here vs 36 in the bell is not explained. The table is page 1 / 1,257 at 10 rows. | Hide observations in Live mode, mark a source with 0 as stale, give each anomaly number a definition tooltip, and default to 50 rows. |
| 15 | Prediction tab | "Awaiting trajectory checks" is a placeholder that never resolves when there are no records. | Show a single empty state that gives the reason (no forecast for this aircraft). |
| 16 | POL tab | "Current cruising level N/A" while the aircraft is at 41,000 ft. It says "corridors shown as green dashed zones" but none were drawn. | Fill the level from the live altitude, and draw the corridors or remove the sentence. |
| 17 | Naming | The page called "User Preferences Window" is actually the **watchlist** ("Flights of Interest"). | Rename it to "Watchlist" in the title and the nav. |

## P3: polish

| # | Where | Issue |
|---|---|---|
| 18 | Case Studies | Four disabled "NOT PLOTTED ON LIVE MAP" buttons. Dates are written as "7 July 2026", which breaks the dd/mm/yyyy rule. It is demo content in the production nav; consider moving it behind a "Demo" toggle. |
| 19 | Logo | The OSINT logo in the ADS-B header goes to the platform root (`navigate('/')` → S2 Grid), not to the ADS-B dashboard. |
| 20 | Chat | The "Summarise the selected aircraft" suggestion shows even when nothing is selected. Show it only when there is a selection, and name the aircraft. |
| 21 | Data Health | The freshness badge is hardcoded (CLAUDE.md quirk 15). |
| 22 | Time travel | Already known (CLAUDE.md quirk 14): the window is built in local time against a UTC timeline (−5 h 30 for IST users), and date pickers default to "yesterday" between 00:00 and 05:30 IST. |
| 23 | Phone width (390 px) | The header wraps to three lines and map buttons overlap the filter card. It is a desktop tool, so this is low priority unless it will be used on tablets. |

## Fixed this session (for reference)

- Clicking a History, Anomaly or Prediction row zooms to that position, closes the flight list and the nav, and keeps the flight panel open.
- Re-clicking the selected aircraft no longer resets the track, date and picked point or flies off to the track's origin.
- A panel collapsed by hand keeps its History state, and the collapsed strip has a visible "DETAILS" label.

## Suggested order

1. #1 (focus on the aircraft) and #4 (stable list order): small code changes with the biggest daily effect.
2. #2 (hidden-category chip) and #3 (one anomaly definition): the counts have to agree, or analysts stop trusting them.
3. #5 (alert tiers and toast placement).
4. #6/#7 (one display formatter), #9/#10 (map toolbar and time-bar layout), #12/#13 (URL and keyboard).
5. Everything else as polish.

## Status after the audit (end of 09/10/2026)

**Done and deployed** (frontend `:20261010m`, backend `:20261010f`):
- **Audit fixes:** batches 1 and 2 cover #1–#4 and #6–#20. #5 is only partly done: the toasts were
  moved, but the severity values are still open (see B3 below).
- **Pattern of Life v2:** see `docs/ADSB_POL_DEFINITION.md`.
- **Server-clock reference:** `/api/time` returns the server time, the database time and the newest
  position. The dashboard corrects for a wrong browser clock and warns when it is off, when the
  data is stale, and when the server and database clocks disagree.
- **Smaller fixes:**
  - 999 km is shown as "distance unknown".
  - The time zone picker lists all 420 zones.
  - The selected aircraft is no longer duplicated in the list.
- **Ingestor fixes, committed but not deployed:**
  - The FR24 scraper now stores the real ICAO hex.
  - Severity now comes from `rules_config`.
  - Emergency squawks are checked before the exclusion.
  - Deploying them is a step on the DB server: see `docs/ADSB_INGESTOR_SERVER_RUNBOOK.md`.
- **History backfill:** FR24 flight-id rows are being mapped to their real hex by registration
  (container `adsb-backfill-fr24`, newest days first, stops if the table grows more than 5 GB). It
  is reversible through `fr24_id`.

## Findings pending a decision (not changed)

### B1. Alert emails go to one hardcoded address; the Rule Builder toggle is ignored

- **How alerts are sent today:**
  - `main_v3.anomaly_alert_notifier_loop` runs every 10 s and sends every new `flight_anomalies`
    row (less than 2 h old) through `email_alert.send_critical_alert()`.
  - Recipients:
    - the `alert_recipients` table, which is **empty**;
    - ADS-B `users` that are approved or whose email contains "shreya", only if their
      email-alert preference is on. **All 8 have it off**;
    - **`shreyadevadiga2410@gmail.com`**, hardcoded (`email_alert.py:393`), which gets **every**
      alert;
    - `shreyapaniyoor@gmail.com`, hardcoded, used only if nobody else received it;
    - SMS to **`+917411129938`**, hardcoded.
- **Last 7 days:** 414 emails sent, all to `shreyadevadiga2410@gmail.com`; 414 SMS, all
  **failed**.
- **What's wrong with that:**
  - **The toggle has no effect.** The Rule Builder's "Send Email Alert" (`rules_config.send_email`)
    is never read by `email_alert.py`. Only `notifications.dispatch_critical_alert` honours it, and
    that path has no SMTP settings here, so it only logs a "simulated" email.
  - **Severity has no effect** on who is emailed.
  - **Platform logins can never receive these emails.** The User Profile "ADS-B Flight Alerts" tab
    works against ADS-B's own `users` table, where they have no row.
- **Proposed fix:**
  - Remove the hardcoded addresses and phone number.
  - Send only when the rule's `send_email` / `send_notification` is on.
  - Make `alert_recipients` the recipient list, with an admin editor (`/api/alert-recipients`
    exists).
  - **Decision needed first: who should receive these alerts.**

### B2. Both rule-exclusion functions end in `return True`

- **Where:** `rules.should_exclude_flight_from_rules` and the ingestor's own copy
  (`ingest_shakti.py`).
- **Origin:** upstream commit 9301541 (01/10/2026, shreyapaniyoor).
- **What it does:** every check above that line becomes moot, and every non-exempt rule is switched
  off for every aircraft. On the live DB, over 30 days:
  - 8 rules produced **0** rows: border recon, uncorrelated target, IFF loss, repeat incursion,
    strategic transit, proxy corridor, and others.
  - Emergency squawk rows stopped after **30/09**. The repo now exempts emergency squawks, but this
    is not deployed yet.
- **Why it isn't simply flipped:** making these functions end in `return False` (which matches
  their docstrings) would switch alerting back on for foreign aircraft outside India. Do it only
  after B1 and B3. **Decision needed: ask the author whether it was intentional.**

### B3. Alert severity values

- **Before today:** most rules hardcoded `critical` and ignored `rules_config`.
- **Example:** MIL-003 is configured `high`, but all 297 of its rows in 30 days were written as
  `critical`, so all 36 bell notifications were CRITICAL.
- **Now:** the repo reads the severity from `rules_config`. It takes effect for alerts once the
  ingestor is redeployed (runbook step 0).
- **Still to decide:** whether to lower MIL-001 / MIL-003, which fire about 170 times a day.

### B4. The DB server runs different code from this repo

Three pieces of evidence:
- MIL-003 fires about 91 times a day, which the repo's `rules.py` cannot produce.
- Severities are written as `critical` where the repo code says `high`.
- A `BREACH` zone appears together with the 999 km "not computed" placeholder, for an aircraft over
  central India.

**Before deploying any ingestor change, run the version check in step 0 of
`docs/ADSB_INGESTOR_SERVER_RUNBOOK.md`.**

### B5. The registry is polluted by the FR24 bug

- Every registration checked has an 8-character FR24 flight id stored as an `icao24` row in
  `classification_master_aircraft_registry`.
- The backfill counts only 6-character entries.
- Cleaning the registry is a separate, approved write.

### B6. The database password is committed in the repo

- **Where:** `ingestor/start_ingestor.sh` and `ingest_shakti.py:65` carry the live `adsb_admin`
  password as default values.
- **Why it matters:** `adsb_admin` is a **superuser**, and the password is in git history on
  `origin/Dev` and `upstream/Dev` (both repos are private).
- **Fix:**
  - Remove the defaults.
  - Rotate the password on the DB server.
  - Update the ingestor environment and `ADSB_DATABASE_URL` on IS4T-X6-G at the same time.
  - Better still, run the app on a role that is not a superuser.

### B7. FR24 rows without a registration cannot be backfilled

- About 40 % of 8-character rows have no registration, and they keep their FR24 flight id.
- With the scraper fix deployed, new rows are correct.
- Re-run the backfill for the days between 09/10/2026 and the deployment.
