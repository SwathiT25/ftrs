# ADIZ / EEZ zone data: provenance and verification (2026-10-13)

Layers shipped in `backend/adsb_backend/geo/zones/`. This note says what was checked and, just as important, what was **not**.

## ADIZ (`adiz.geojson`, 28 zones, 16 countries)

**Source.** Compiled from the project's reference pack (`backend/adsb_backend/other/adiz-measure-map (1)/…/web/data/`), which cites each country's AIP / regulation per zone (India: AAI AIP ENR 5.2; US: 14 CFR 99.43-99.49; Pakistan, Thailand, Korea, Bangladesh, Myanmar, Indonesia, Taiwan, Philippines, Finland, China ECS, Canada, Sri Lanka, Iran, Brazil: sections cited in each feature's `source`). Every feature carries `source`, `basis`, `derived`, `vertex_check`.

**What was verified (by script, tolerance 3 km).** The polygon built into the map was compared with the vertex coordinates *as published in the same reference's text for that zone*:

| Result | Zones |
|---|---|
| All published vertices reproduced exactly | India (6/6 zones), Thailand 27/27, China ECS 6/6, Bangladesh 6/6, Korea 13/13, Myanmar 5/5, Indonesia 5/5, Taiwan 6/6, Philippines 7/7, Finland 40/40, Pakistan North 11/11, South 13/13, West 15/15 |
| One vertex off | Pakistan East: 13 of 14 match; 1 vertex is 7.2 km from the published one (likely a transcription/rounding issue in the source text; zone kept, flagged here) |
| No vertex list to compare | US (4 zones, defined by regulation text / charts), Canada (2) |
| **Derived, no published coordinates** | Sri Lanka (Colombo ADIZ), Iran, Brazil (ZIDA 001). Shapes are approximations from charts/descriptions; `derived: true` is shown in the map popup |

**What was NOT verified.** The comparison above proves the drawn polygons match the reference pack's own published numbers; it is **not** an independent cross-check against the current official AIP documents (AIP pages could not be fetched/compared from this environment, and AIPs are amended every AIRAC cycle). Before operational use, each country's coordinates should be compared with its current AIP/NOTAM by someone with AIP access. Known gaps: Nepal, Bhutan, Turkey, Afghanistan are not in the reference pack (not confirmed whether they publish an ADIZ), so no zone exists for them.

## EEZ (`eez.geojson`, 285 features)

**Source.** Marine Regions "World EEZ" (Flanders Marine Institute, VLIZ), WFS layer `MarineRegions:eez`, downloaded 2026-10-13, all 285 features, no failures. Licence CC BY (attribution carried in each feature's `source`). The provider states the boundaries are compiled from national claims, are indicative and have **no legal value**.

**Processing.** Simplified to ~0.1° (about 11 km) and rounded to 0.01° so the layer loads quickly (14 MB, 0.95 M vertices). Edges are therefore only accurate to about that distance, which is fine for "is the aircraft in this country's EEZ" at ADS-B resolution, but not for legal boundary work. Disputed/overlapping claims are shown as the provider models them.

**Spot checks.** Position off Chennai → Indian EEZ; off Karachi → Pakistani EEZ; Delhi → none; mid-Atlantic equator → Brazilian EEZ (St Peter and St Paul archipelago).

## ASR (air safety / ATS routes, `asr.geojson`, 2,785 routes)

Route centrelines built from the **official AIPs** by `geo/zones/asr_build/` (fetch scripts + `build_asr.py`), one feature per route with `source`, `basis` and the published route width.

| Country | Source (fetched 2026-10-13) | Routes |
|---|---|---|
| India | AAI eAIP, AIRAC 10/2026, ENR 3.1/3.2 route pages (`aim-india.aai.aero/eaip/eaip-v2-10-2026`) | 525 (width from the AIP "lateral limits" column) |
| United States | FAA Aeronautical Information Services, `ATS_Route` feature service (public domain; NASR), merged per route and simplified to ~2 km | 1,743 |
| Türkiye | DHMI AIP Türkiye ENR 3.1/3.2 PDFs (27 Nov 2025 edition) | 450 |
| Thailand | CAAT AIP Thailand ENR 3.1 PDF (AIRAC 01 Oct 2026) | 67 |

Checks done: no duplicate ids; every route has at least 2 points; points more than 1,500 km from the previous point are dropped (1 point in India); Türkiye and Thailand routes fall inside their region; India A201 first point matches the AIP (ANSOS 23°27'03"N 093°27'48"E). Not done: a route-by-route comparison with an independent source. India's AIP is HTML tables parsed by script, the PDFs are parsed from `pdftotext` layout, so a few multi-branch routes may be joined in one line. The FAA service metadata still prints a 2021 effective date although its data was edited in Sept 2026; check the AIRAC cycle before relying on US routes.

Not available from here: Nepal (e-aip.caanepal.gov.np serves an incomplete certificate chain, so it was not downloaded), Sri Lanka, Bangladesh, Pakistan, Myanmar (sites unreachable from this server), China and Iran (no open AIP), Bhutan, Afghanistan. These need the AIP to be supplied or fetched from a network that can reach it. The ASR layer is **display only**; the civil ASR-deviation alert still needs civil traffic tracking.
