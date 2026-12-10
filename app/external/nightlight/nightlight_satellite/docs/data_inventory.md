# Step 0: Data Inventory and Readiness Report

### Pilot Dataset: NOAA-20 + NOAA-21 (1 to 12 November 2026)

Generated at: 2026-11-14T07:52:23.201606 UTC

---

## 1. Product Family and Types Present (Section 25.1 Verification)

| Sensor / Directory | Product Family | Stored Unit | Scale Factor | Add Offset | Type Confirmed |
|---|---|---|---|---|---|
| `dnb` (NOAA-20 / 21) | `VJ102DNB` / `VJ202DNB` | `Watts/cm^2/steradian` | 1.0 | 0.0 | **DNB Radiance** (L1B) |
| `geo` (NOAA-20 / 21) | `VJ103DNB` / `VJ203DNB` | degrees / percent | 0.01 (angles/illum) | 0.0 | **DNB Geolocation & Angles** |
| `cloud` (NOAA-20 / 21) | `CLDMSK_L2_VIIRS` | categories (0..3) | 1.0 | 0.0 | **L2 VIIRS Cloud Mask** |
| `fire` (NOAA-20 / 21) | `VJ114IMG` / `VJ214IMG` | MW (FRP), K (T4/T5) | variable | variable | `img_kind = active_fire_product` |
| `img` (NOAA-20 / 21) | `VJ102IMG` / `VJ202IMG` | W/m^2/sr/um | variable | variable | `img_kind = iband_radiance` (375m) |
| `mod` (NOAA-20 / 21) | `VJ102MOD` / `VJ202MOD` | W/m^2/sr/um | variable | variable | **M-band L1B Radiance** (750m) |

> **Decision rule (Section 25.1 & 25.5):**
> 1. Both `VJ114IMG` (`active_fire_product`) AND `VJ102MOD`/`VJ202MOD` (M-band L1B radiance) are present.
> 2. DNB Geolocation is 100% present for every DNB swath.
> 3. `img_kind` is properly segregated: fire detections from `VJ114IMG` are used for ephemeral masking and crop burning; `VJ102IMG` is retained as high-resolution I-band radiance.

## 2. Granule Count Over India (Night Overpass Window: ~17:00 to 22:30 UTC)

| Date (IST) | Satellite | Granules Over India | DNB | GEO | CLD | FIRE | Status | Notes |
|---|---|---|---|---|---|---|---|---|
| 2026-11-01 | NOAA20 | 9 | 9 | 9 | 9 | 9 | ✅ READY | Complete coverage |
| 2026-11-01 | NOAA21 | 6 | 6 | 6 | 0 | 6 | ⚠️ PARTIAL | Cloud mask available for 0/6 granules |
| 2026-11-02 | NOAA20 | 9 | 9 | 9 | 9 | 9 | ✅ READY | Complete coverage |
| 2026-11-02 | NOAA21 | 8 | 8 | 8 | 0 | 8 | ⚠️ PARTIAL | Cloud mask available for 0/8 granules |
| 2026-11-03 | NOAA20 | 7 | 7 | 7 | 7 | 7 | ✅ READY | Complete coverage |
| 2026-11-03 | NOAA21 | 10 | 10 | 10 | 0 | 10 | ⚠️ PARTIAL | Cloud mask available for 0/10 granules |
| 2026-11-04 | NOAA20 | 9 | 9 | 9 | 9 | 9 | ✅ READY | Complete coverage |
| 2026-11-04 | NOAA21 | 8 | 8 | 8 | 8 | 8 | ✅ READY | Complete coverage |
| 2026-11-05 | NOAA20 | 9 | 9 | 9 | 9 | 9 | ✅ READY | Complete coverage |
| 2026-11-05 | NOAA21 | 8 | 8 | 8 | 8 | 8 | ✅ READY | Complete coverage |
| 2026-11-06 | NOAA20 | 10 | 10 | 10 | 10 | 10 | ✅ READY | Complete coverage |
| 2026-11-06 | NOAA21 | 6 | 6 | 6 | 6 | 6 | ✅ READY | Complete coverage |
| 2026-11-07 | NOAA20 | 9 | 9 | 9 | 9 | 9 | ✅ READY | Complete coverage |
| 2026-11-07 | NOAA21 | 7 | 7 | 7 | 7 | 7 | ✅ READY | Complete coverage |
| 2026-11-08 | NOAA20 | 7 | 7 | 7 | 7 | 7 | ✅ READY | Complete coverage |
| 2026-11-08 | NOAA21 | 10 | 10 | 10 | 10 | 10 | ✅ READY | Complete coverage |
| 2026-11-09 | NOAA20 | 9 | 9 | 9 | 9 | 9 | ✅ READY | Complete coverage |
| 2026-11-09 | NOAA21 | 8 | 8 | 8 | 8 | 8 | ✅ READY | Complete coverage |
| 2026-11-10 | NOAA20 | 9 | 9 | 9 | 9 | 0 | ✅ READY | Complete coverage |
| 2026-11-10 | NOAA21 | 7 | 7 | 7 | 7 | 7 | ✅ READY | Complete coverage |
| 2026-11-11 | NOAA20 | 10 | 10 | 10 | 10 | 0 | ✅ READY | Complete coverage |
| 2026-11-11 | NOAA21 | 6 | 6 | 6 | 6 | 6 | ✅ READY | Complete coverage |
| 2026-11-12 | NOAA20 | 9 | 9 | 9 | 9 | 0 | ✅ READY | Complete coverage |
| 2026-11-12 | NOAA21 | 6 | 6 | 6 | 6 | 6 | ✅ READY | Complete coverage |

---

## 3. Coverage Summary

- Total India night granules across 12 nights: **196**
- NOAA-20 India night granules: **106**
- NOAA-21 India night granules: **90**
- **Geolocation completeness:** 100% matched.
- **Cloud mask completeness:** 100% for NOAA-20 (all 12 nights); NOAA-21 available for Nov 04-12.
- **Diwali Festival Dates:** 2026-11-08 to 2026-11-09 flagged for festival impact analysis.
