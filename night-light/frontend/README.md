For the complete current UI and technical workflow, see the
[processing and Economic Boom guide](../docs/NightLight_UI_and_Processing_Guide.md)
([PDF](../docs/NightLight_UI_and_Processing_Guide.pdf), [Word](../docs/NightLight_UI_and_Processing_Guide.docx)).

The UI is served by the project FastAPI app:

```bash
PYTHONPATH=src ../common_venv/bin/uvicorn jpss_live.api:app --host 0.0.0.0 --port 8099
```

The map, DNB image, Economic Boom points and graphs read one corrected
quality release under `NAS_OUTPUT_ROOT/data/quality_v2/`. Original source
files and the older raw overlays are preserved. There is no fallback to an
unfiltered raster when corrected products are missing or incomplete.

Preprocessing converts the unpacked moon-illumination percent to a fraction,
applies the configured moon/solar/view/DNB-quality checks, matches cloud masks
by their latitude/longitude within 2 km, and requires confidently clear cloud
pixels. Unmatched scan geometry, missing QA and unknown cloud matches are
excluded. Only accepted observations are aggregated and classified.

Blue/Low is 0.5–<5, Yellow/Average is 5–<30, and Red/High is ≥30 nW/cm²/sr.
These thresholds stay fixed across dates and regions. Rejected or unobserved
cells remain transparent; they are never assigned a brightness class. The
clean PNG is not Gaussian-filled across missing observations. Markers show
measured peaks in the displayed cluster summaries.

Economic Boom clips these same accepted observations to one of the three
locations. Its independent All/Low/Average/High filter and graph use the same
cells and classes. Dates without accepted observations inside the selected
bbox are omitted. Playback preloads upcoming frames and keeps the map fixed.
Click a graph bar to select its date.

Rebuild the corrected products using the configured local source files:

```bash
../common_venv/bin/python tools/build_quality_display.py
```

The build resumes completed nights when the pairing manifest, code and
configuration signatures match. `quality_report.json` is published after all tables and images finish.

The **Visible-light candidates** layer screens each native observation by its
geolocated cloud confidence. By default it permits **confident clear (3)** and
**probably clear (2)** only; cloudy (0), probably cloudy (1), and unknown cloud
matches are excluded from both map and native-observation API results. The Cloud
screening selector can further restrict results to clear only or probably-clear
only. These confidence classes do not measure cloud optical thickness or height;
the local cloud files contain no optical-thickness retrieval. Probably clear
must not be labeled as measured thin cloud.

The underlying inspection archive retains valid native nighttime DNB readings
above 0.5 nW/cm²/sr before atmospheric exclusions, including excluded cloudy
observations. A source-archive download is explicitly labeled as inspection data.
Screened candidates remain unverified: reflected moonlight, stray light and
other effects can affect observed radiance. Invalid radiance, saturation, missing
or failed sensor data, and daylight remain excluded from the archive. Each record
retains native coordinates, sensor, source granule, cloud confidence, radiance and
QA reasons. Candidate data never enter accepted intensity tables, Economic Boom
graphs, or growth calculations.

Build candidates independently (or as the final stage of the quality build):

```bash
../common_venv/bin/python tools/build_light_candidates.py
# Optional: --night 2025-05-27
```

Native observations are retained as Parquet partitions under
`data/quality_v2/data/light_candidates/YYYY-MM-DD/observations/`. Click a candidate
marker to download its source partition. The map displays a balanced selection of
up to 6,000 summaries, grouped by 0.05° cell, cloud confidence, status and observed
brightness class; each marker is an actual peak observation with its own flags.
Displayed counts distinguish native observations from map summaries. Bbox map
counts use summary peaks; `/analysis/light-candidates/{date}/observations` supports
exact native-pixel bbox filtering, pagination and the same status/brightness
filters. Both candidate endpoints enforce `cloud_policy=clear_or_probably_clear`
by default; `clear_only` and `probably_clear_only` are the additional supported
policies. Use `range` for all published candidate dates. Each date becomes available
only after its complete candidate build is published; unavailable does not mean dark.

**Cloud confidence classes** renders the independent nighttime cloud product,
with separate colors for cloudy, probably cloudy, probably clear, confident clear,
unknown, and mixed display cells. Mixed classes/passes are preserved as a bitmask
in the downloadable GeoTIFF; missing coverage stays transparent. This is a 0.01°
display grid, while detection uses each native observation's own cloud match.
The range combines all dates; select a single date for that night's cloud context.
The Original DNB layer is off by default because its bright clouds and reflected
light must not be mistaken for classified ground-light detections.

```bash
../common_venv/bin/python tools/build_cloud_classes.py
# Optional: --night 2025-05-27
```

Cloud-class products are published separately under
`data/quality_v2/data/cloud_confidence/`; this build never modifies native
candidate archives or accepted intensity products.

**Observation quality · affected fraction** replaces the combined "Noise / other
QA flags" display. Select one category: instrument QA/invalid radiance, bright
moon, daylight/viewing angle, below brightness threshold, or missing moon
metadata. Each 0.02° cell uses affected source observations divided by **all**
geolocated source observations, including observations that passed QA. Shade
opacity is proportional to that fraction (0–100%); there is no colour priority
between reasons. Zero affected and missing coverage are transparent. Categories
can overlap. Moon/angle/threshold exclusions do not establish sensor noise.

Select one date with the nightly selector, or use the range view, which sums
numerators and denominators across dates before dividing. It is weighted by
source observations, not dates, and never uses "flagged on any date" colouring.
The panel reports whole-footprint counts and percentages; it does not claim
they describe a clipped project bbox. The on-map legend identifies the category
and date scope. Toggling QA layers does not change accepted products or trends.
While QA is enabled, click an unobstructed map location to inspect that cell's
affected and total counts. No coverage is reported separately from zero affected.

```bash
../common_venv/bin/python tools/build_qa_fractions.py
```

Products are stored under `data/quality_v2/data/qa_fractions/`. The inspection
metadata endpoint exposes categories, counts and image URLs in `qa`;
`/analysis/qa-fractions/{date}/cell?lon=77.2&lat=28.6` reports per-cell fractions;
`/exports/inspection/{date}/qa_counts.tif` contains the total-observation band,
then affected counts for instrument, moon, geometry, threshold and metadata.
Old OR-mask exports remain available for compatibility but are not used by the UI.

Rejection flags and per-source masks are retained in
`data/quality_v2/data/processed/quality_rejections/`; aggregate QA counts are
available from `/analysis/quality-report?night_id=YYYY-MM-DD`. Cloud/uncertain,
bright moon, bad DNB quality, missing metadata and below-noise radiance have
separate flags. Counts can overlap; cloud evaluation is unnecessary for a
pixel already rejected by preceding checks.

Refresh the browser after a completed rebuild. A different date's image is
never substituted for missing valid observations.

In the Download window, enable **Download all supporting products** before
planning to add NASA Black Marble (`VJ146A1`–`VJ146A4`), NASA VIIRS active-fire
granules, and the configured public ground-reference bundle. These files are
saved below `supporting/` inside the selected destination, including the
configured NAS path. VNF and VBD are listed honestly as EOG-access sources and
are not authenticated with the NASA Earthdata token.

The analysis workflow supports both local sensor families:

- NOAA-20: `VJ102DNB`, `VJ103DNB`, and the NOAA-20 cloud mask.
- NOAA-21: `VJ202DNB`, `VJ203DNB`, and the NOAA-21 cloud mask.

Run **preprocessing** to create separate sensor grids, then **Build Growth
Trend** to create calibrated monthly/yearly products and enable the cached
Growth Trend overlay in the Leaflet layer control. This workflow reads local
NAS files only; it does not download or delete raw files.
