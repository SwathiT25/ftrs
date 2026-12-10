# Economic Boom: Asia night-light growth 2019-2025 (VJ146A4)

Input: `…/Night_Light_data/raw/blackmarble/VJ146A4` (mounted at `/mnt/satellite_nets_2/...`), 160 tiles x 7 years, layer `NearNadir_Composite_Snow_Free`.
Output: statistics, figures and map tiles for the **ECONOMIC BOOM** tab of the UI.

## Run it (terminal)

```bash
cd /home/keerthana/thrisha/NightLight_JPSS_Live/tools/economic_boom

# 1) quick check on 2 tiles (Delhi + Pearl River Delta), writes to /tmp/eb_test, does not touch the UI
./run_all.sh test

# 2) the real run: all tiles, all years (reads ~107 GB from the NAS, resumable: finished tiles are skipped)
EB_WORKERS=12 nohup ./run_all.sh > run_all.log 2>&1 &
tail -f run_all.log
```

Then restart/refresh the UI and open **ECONOMIC BOOM** in the left rail (or `…/#economic`). The page reads `outputs/economic_boom/`, which the existing server already serves at `/outputs/...`. Before processing the tab shows the command above.

Run a single step again (all take `--workers N`, and `--tiles h25v06,h29v06` / `--years 2019,2025` for tests):

| Step | Script | Result |
|---|---|---|
| 0 | `00_boundaries.py` | Natural Earth ADM0/ADM1 for Asia, per-tile zone rasters |
| 1 | `01_preprocess.py` | cleaned tile-year GeoTIFFs, one VRT per year, coverage report |
| 2 | `02_trend.py` | per-tile Mann-Kendall + Sen's slope COGs, `trend_mosaic.vrt` |
| 3 | `03_classify_aggregate.py` | Jenks breaks, country/state stats, top 20, `summary.json` |
| 4 | `04_figures.py` | `fig_asia_overview.png` (panels 1-3), `fig_hotspots.png` |
| 5 | `05_web_tiles.py` | XYZ tiles + `layers.json` |

Folders: heavy data in `data/economic_boom/` (`EB_WORK_DIR`), web results in `outputs/economic_boom/` (`EB_WEB_DIR`). Raw path: `EB_RAW_DIR`. All parameters are in `config.py`.

## Method

1. **Cleaning (per tile-year):** the radiance fill is **-999.9** in this product (65535 only occurs in the `_Num` layer), both are rejected. Quality flag must be 0 (good; 1 poor, 2 gap-filled and 255 fill are dropped). Land/water mask keeps land, desert and coastal; inland water and sea are dropped. Pixels outside Asian country polygons are dropped, which removes ocean, ship and offshore-platform lights. Radiance < 0.5 nW/cm2/sr is "not lit" (NaN). Band 2 of each cleaned file records trustworthy observations so a dark year is 0, not missing.
2. **Coverage check:** printed by step 1 and saved in `coverage_report.json` (all 7 years currently have the same 160 tiles, none missing).
3. **Gas flares:** no flare catalogue was supplied, so inside oil/gas province boxes (Gulf, N Iraq, Caspian/Turkmenistan/Kazakhstan, Volga-Urals, West and East Siberia, Sakhalin) an isolated pixel >= 15 nW and >= 6x its 7x7 neighbourhood mean is removed. This is a heuristic: check `flare_px` in `tile_stats.csv`, or pass a real list with `01_preprocess.py --flare-points flares.csv` (lon,lat).
4. **Trend:** Mann-Kendall (two-sided, tie-corrected, normal approximation) and Sen's slope per pixel, vectorised numpy, only for pixels lit in at least one year, >= 5 valid years. Relative slope = slope / mean radiance (% per year), only where mean >= 0.5. Maps show pixels with p < 0.05.
5. **Classes:** exact Fisher-Jenks (3 classes) on log10 radiance from a ~1 M pixel random sample per year, pooled over the 7 years, so breaks are identical for every year. The project's fixed 5/30 nW thresholds are stored in `summary.json` for comparison.
6. **Regions:** per country (ADM0) and state/province (ADM1): class shares, sum of light, lit area, % change first to last year, mean relative Sen slope, share of significantly rising/falling pixels. Top 20 = largest % change in sum of light among regions with >= 500 lit pixels in 2019.
7. **Maps:** figures use ~2.8 km overviews (6x6 block mean); full-resolution rasters are never altered. The UI uses XYZ tiles (zoom 2-8), not an embedded raster.

## Differences from the original brief

- The data are **VJ146A4 (NOAA-20)**, not VNP46A4 (Suomi NPP). Same product family, different fill value, so the rules above follow the actual files.
- Boundaries are Natural Earth 10m (downloaded on first run). Russia is restricted to east of 60 E (approximate Urals), so its figures are "Asian Russia".
- Land/water and quality layers come from the HDF5 files themselves.
- Ranking uses % change of sum of light; mean relative Sen slope is shown next to it.

## Caveats

- Annual composites from one sensor; a step in the series can also come from calibration or algorithm updates, not only from growth. In the 2-tile test almost all of Delhi-NCR showed a rising trend, so compare against a second source before reporting.
- Normal-approximation Mann-Kendall with only 7 years has low power; "significant" pixels are the strong, consistent trends.
