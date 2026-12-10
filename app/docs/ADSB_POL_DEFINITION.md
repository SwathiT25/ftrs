# ADS-B Pattern of Life (PoL): definition v2

**Status:** proposed and being implemented, 09/10/2026. It replaces the v1 logic in
`backend/adsb_backend/pol_engine.py`. Why v1 is replaced: [Appendix: v1 findings](#appendix-v1-findings).

## 1. What a PoL profile is

A PoL profile describes how one aircraft normally behaves:
- the days it flies,
- the hours it is airborne,
- the altitude it cruises at,
- the cells of airspace it keeps returning to.

Every element is learned from **repetition across distinct days**, not from the number of position
reports. One long flight must never be enough to define "normal".

All times are **UTC**. A *day* is a UTC calendar date.

## 2. Inputs

- Source: `tactical_flight_history` (`hex`, `timestamp`, `lat`, `lon`, `alt_geom`/`alt_baro`,
  `ground_speed`, `vertical_rate`).
- Window: the **last 30 days** (`PROFILE_WINDOW_DAYS = 30`).
- Key: the aircraft's 24-bit ICAO address, which is **6 hex characters** and is matched exactly (no
  truncation).
  - 8-character ids such as `420AE555` are not ICAO addresses. They are not profiled.
    - They turned out to be FR24 flight ids that the FR24 scraper stored as `hex` (fixed in
      `ingestor/scrapers/fr24_scraper.py`; see `docs/ADSB_INGESTOR_SERVER_RUNBOOK.md`).
    - Each one covers one flight: in a sample of 200, the median was 1 active day. So widening the
      column would not have helped.
  - Profiling them would also need `pol_aircraft_profiles.hex` widened from `varchar(6)`, which is
    a schema migration that has not been approved.

## 3. Eligibility

An aircraft is profiled only if, within the window, it has:
- at least **3 distinct active days** (`MIN_ACTIVE_DAYS`), and
- at least **50 position reports** (`MIN_POINTS`).

Below that there is no profile, and the UI says "not enough history". It does not say "normal".

## 4. Baseline elements

D below is the number of distinct active days in the window.

| Element | Stored in | Definition |
|---|---|---|
| Standard weekdays | `standard_weekdays` (0 = Mon … 6 = Sun) | A weekday counts if the aircraft was active on **≥ 2 distinct dates** that fell on that weekday, **or** if those dates are **≥ 15 % of D**. |
| Typical active hours | `typical_departure_hours` (0–23; the column name is historical, and it now holds *active* hours) | An hour counts if the aircraft reported a position in it on **≥ max(2, 20 % of D)** distinct days. |
| Cruise band | `min_cruise_altitude`, `max_cruise_altitude` (ft) | Computed over **level-flight** reports only: \|vertical rate\| ≤ 300 ft/min, ground speed > 120 kts, altitude > 2,000 ft. Band = 5th–95th percentile, widened by 1,000 ft each side. It needs **≥ 20 level-flight reports**; otherwise both are NULL and no altitude check is made. |
| Corridors | `spatial_corridors` (JSON list of `[lat, lon]` cell centres) | A 0.05° cell (≈ 5.5 km) counts if the aircraft was in it on **≥ 2 distinct days**. Cells are kept most-visited first, up to **500**. |
| Freshness | `last_profiled_at` | The time the profile was built. |

`frequent_routes` is left untouched.

## 5. Deviation checks (one position report against the profile)

A check runs only if the profile is **fresh**: built ≤ **14 days** ago (`MAX_PROFILE_AGE_DAYS`).
A stale profile is reported as "not evaluated: profile N days old". It is never reported as normal.

| Check | Runs when | Deviation if |
|---|---|---|
| Atypical day | D ≥ 7 and the profile has weekdays | the report's UTC weekday is not a standard weekday |
| Atypical hour | D ≥ 5 and the profile has hours | the **circular** distance to the nearest typical hour is > **2 h** (23:00 and 00:00 are 1 h apart) |
| Atypical altitude | a band exists, and the report is in level flight (same filter as above) | the altitude is outside the band |
| Off corridor | the profile has ≥ 5 corridor cells | the **great-circle** distance to the nearest cell centre is > **15 km** |

Each deviation carries the measured value and the baseline it was compared with, so the analyst
can judge it.

## 6. Exclusions

PoL keeps the customer policy that the exclusion function lists:
- Indian-registered aircraft (VT- registration, Indian callsign or country, hex `80`–`83`).
- Flights whose origin or destination is in India.
- Positions over Indian territory.

Other aircraft **are evaluated**. v1's `_should_exclude` ended in an unconditional `return True`,
which excluded everything; v2 ends in `return False`.

This changes only PoL. The general rule-engine exclusion in `rules.py`
(`should_exclude_flight_from_rules`) also ends in `return True` and is **left unchanged** until the
team decides on it.

The India-entry border event (RULE-005) is evaluated as before.

## 7. Compiler schedule

Every 10 minutes (the existing loop):

1. **Pick candidates.** Take aircraft with a 6-character hex seen in the **last 60 minutes** (on the
   `timestamp` index), skipping any profiled in the last **24 h**. Process up to **1,000** per run,
   longest-unprofiled first.
   - Aircraft found ineligible are not re-checked for **24 h**. This is held in memory per process.
     Without it, never-profiled aircraft with little history would sort first and fill every run.
   - In a read-only dry run on 09/10/2026, a run took 59–72 s on one connection, and the slowest
     single aircraft took 0.02 s. 534 of 1,000 candidates were eligible, then 855 of 1,000 once the
     first run's ineligible aircraft were left out.
2. **Aggregate per aircraft in SQL** over the 30-day window, using the `(hex, timestamp)` index:
   distinct days, weekday/day counts, hour/day counts, level-flight percentiles, and cell/day counts.
   Rows are never pulled into Python. Each statement has a 20 s timeout and the run uses one pool
   connection, so the live map is not starved.
3. **Save.** Upsert the profile if the aircraft is eligible. Otherwise leave any old profile in place:
   it will show as stale.

Old v1 profiles are not deleted. As aircraft are seen again they are rebuilt, and until then the
14-day freshness rule keeps them out of the checks.

## 8. API and UI

`GET /api/pol/profile?hex=` adds:
- `last_profiled_at`
- `age_days`
- `stale` (true when older than 14 days)
- `evaluated` with a `reason`: false when the profile is stale or the aircraft falls under the
  exclusions in §6.

The POL tab shows:
- "Profile matching" only when `evaluated` is true and there are no deviations.
- Otherwise the reason, such as "Not evaluated: profile 23 days old", "Not evaluated: India-related
  flight (excluded by policy)" or "Not enough history".
- The profile's age.

## Appendix: v1 findings

Found on 09/10/2026; the live numbers come from `shaktidb_flight`.

1. **No profile has been built since 17/09/2026.** Candidates came from the newest 5,000 history
   rows, which is about 2 minutes of data, and needed ≥ 10 rows per aircraft. No aircraft qualifies,
   and the log says "Compiled … for 0 aircraft" on every run. There are 22,228 stale profiles.
2. **Ids were truncated** with `hex[:6]`, while 1,431 of the last 2,000 history rows have 8-character
   ids.
3. **Both exclusion functions** end in `return True`, so no PoL deviation could ever fire, and the
   POL tab always showed "Profile matching ✅".
4. **Weekdays** were every weekday ever seen: 141 of 400 recent profiles had all 7.
5. **Hours** were every hour ever seen (median 11), not departures, with a ±3 h tolerance.
6. **The hour check didn't wrap round midnight**: 23 vs 0 counted as 23 h apart.
7. **Corridor cells needed 2 position reports**, not 2 days, so one trip became a corridor (median 20
   cells, maximum 272).
8. **The cruise band was mean ± 2σ** including climbs and descents. 99 of 400 profiles had the
   1,000–45,000 ft fallback.
9. **Distances were in raw degrees** (0.15°, labelled "~15 km"), with no longitude scaling.
