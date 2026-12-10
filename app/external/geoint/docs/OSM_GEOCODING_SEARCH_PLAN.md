# OSM Monitor Geocoding & Reverse Geocoding Plan (`gazatteer.duckdb` Integration)

**Scope:** Strictly for **OSM Monitor** inside [`fortress/modules/osm/`](file:///C:/pravartak/Fotress_SICD/services/satellite_imagery_service/fortress/src/fortress/modules/osm/__init__.py) and [`frontend/fortress/src/osm/`](file:///C:/pravartak/Fotress_SICD/frontend/fortress/src/osm/OsmRailPanel.tsx)  
**Architectural Reference:**
- [`docs/RESTRUCTURE_PLAN.md`](file:///C:/pravartak/Fotress_SICD/docs/RESTRUCTURE_PLAN.md) (module layer split: `domain/`, `infrastructure/`, `application/`, `api/`)
- [`geoint/modules/osm/geocoding/`](file:///C:/pravartak/Fotress_SICD/services/satellite_imagery_service/geoint/src/geoint/modules/osm/geocoding/__init__.py) (customer-neutral geocoder concept — used as design reference only; implementation stays self-contained in `fortress/modules/osm/` so [`test_import_boundaries.py`](file:///C:/pravartak/Fotress_SICD/services/satellite_imagery_service/geoint/tests/unit/test_import_boundaries.py) passes without altering `geoint/sdk`)
- [`frontend/geoint/packages/core/src/geocoding.ts`](file:///C:/pravartak/Fotress_SICD/frontend/geoint/packages/core/src/geocoding.ts) & [`coordinates.ts`](file:///C:/pravartak/Fotress_SICD/frontend/geoint/packages/core/src/coordinates.ts) (`GeocodeMatch`, `ReverseGeocodeDisplay`, `parseLatLon()`)

---

## 1. Objective

Enhance **`2 · Time range & search`** in OSM Monitor so an operator can:
1. Filter edits by text (`name`, `editor`, `tag_changes`, `comment`) as today (`?q=...`),
2. Search **~13 lakh (1.3M) locations** in offline `gazatteer.duckdb` (e.g., *Tawang*, *Demchok*, *Bum La*) to **fly the map** and **filter OSM edits within a configurable radius (`2–50 km`)**—even when nearby OSM features have `name = ''`, and
3. Paste geographic coordinates (`DD`, `DMS`, `DDM`) or inspect an unnamed OSM feature in [`ObjectDetail.tsx`](file:///C:/pravartak/Fotress_SICD/frontend/fortress/src/osm/monitor/ObjectDetail.tsx) to see **reverse-geocoded landmark context** (e.g., `"2.4 km NE of Kibithu, Arunachal Pradesh"`).

```mermaid
flowchart LR
    subgraph UI["frontend/fortress/src/osm/ (OSM Monitor UI)"]
        OMNI["2 · Time range & search\nPlaceSearchInput.tsx"]
        MAP["MapLibre Canvas\nTarget Pin + Search Radius Ring"]
        DET["ObjectDetail.tsx / OsmDrawer.tsx\nNearest Landmark Summary"]
    end

    subgraph OSM_MOD["fortress/modules/osm/ (OSM Backend)"]
        RT["api/routes.py + api/policy.py\nGET /fortress/osm/geocode\nGET /fortress/osm/reverse"]
        MON["api/monitor.py (23 routes kept)\nnear_lat, near_lon, radius_km params"]
        APP["application/geocode.py\nBorder/Viewport Bias + Formatting"]
        DOM["domain/geodesy.py\nBBox Envelope, Haversine, Bearing"]
        ST["infrastructure/store.py\nSpatial Radius Filter Pushdown"]
        GAZ["infrastructure/gazetteer.py\nRead-Only DuckDB + Schema Auto-Detect"]
    end

    DB[("gazatteer.duckdb\n~13L Locations (External Mount, Read-Only)")]

    OMNI -->|text q| MON
    OMNI -->|place search| RT
    OMNI -->|parseLatLon reverse| RT
    OMNI -->|select place/coord| MAP
    DET -->|reverse centroid| RT
    MAP -->|near_lat, near_lon, radius_km| MON

    RT --> APP
    APP --> GAZ
    APP --> DOM
    MON --> ST
    ST --> DOM
    GAZ -->|READ_ONLY| DB
```

---

## 2. File-by-File Module Plan (Only OSM Monitor Folders)

### 2.1 Backend — `services/satellite_imagery_service/fortress/src/fortress/modules/osm/`

```text
fortress/modules/osm/
├── __init__.py                        # [UPDATED] References docs/OSM_GEOCODING_SEARCH_PLAN.md
├── domain/
│   ├── geodesy.py                     # [CREATE] Pure bbox_envelope(), haversine_km(), bearing_deg(), cardinal_dir()
│   └── borders.py                     # [KEEP] Provides active border/region codes for search biasing
├── infrastructure/
│   ├── gazetteer.py                   # [CREATE] Path resolution, read-only DuckDB pool, schema introspection, 2-stage search/reverse
│   └── store.py                       # [UPDATE] Optional near_lat/near_lon/radius_km spatial filter in _changes_where() & _scope_sql()
├── application/
│   └── geocode.py                     # [CREATE] Coordinates forward/reverse requests, region bbox bias, LRU cache, formatting
└── api/
    ├── routes.py                      # [UPDATE] Add GET /fortress/osm/geocode & GET /fortress/osm/reverse
    ├── policy.py                      # [UPDATE] Add policy entries for /fortress/osm/geocode & /fortress/osm/reverse ("fortress_sicd.osm.view")
    └── monitor.py                     # [UPDATE] Keep exact 23 routes; add optional near_lat/near_lon/radius_km params on read/export endpoints
```

### 2.2 Frontend — `frontend/fortress/src/osm/`

```text
frontend/fortress/src/osm/
├── osm.ts                             # [UPDATE] GazetteerPlace, ReversePlace types + geocodePlaces(), reversePlace() callers
├── osm.test.ts                        # [UPDATE] Tests for coordinate paste vs place text, radius options, filter query serialization
├── OsmRailPanel.tsx                   # [UPDATE] Wire PlaceSearchInput under "2 · Time range & search", spatial filter chip, map ring layer
├── OsmDrawer.tsx                      # [UPDATE] Show active spatial location/radius in header filter summary
└── monitor/
    ├── api.ts                         # [UPDATE] Extend Filter (nearLat, nearLon, nearLabel, radiusKm) + qs() query serialization
    ├── PlaceSearchInput.tsx           # [CREATE] Accessible combobox: text filter + DD/DMS/DDM coord detection + gazetteer suggestions
    └── ObjectDetail.tsx               # [UPDATE] Lazy reverse-geocode "Nearest landmark: ~X.X km DIR of <Place>" in header
```

> **Boundary Note:** No files in `geoint/modules/osm/` or `geoint/sdk/` need edits right now. Reference patterns are taken from [`geoint/modules/osm/geocoding/__init__.py`](file:///C:/pravartak/Fotress_SICD/services/satellite_imagery_service/geoint/src/geoint/modules/osm/geocoding/__init__.py) and [`geocoding.ts`](file:///C:/pravartak/Fotress_SICD/frontend/geoint/packages/core/src/geocoding.ts) so extracting `geodesy.py` + `gazetteer.py` into `geoint/modules/osm/geocoding/` later (when multi-customer sharing is needed) is a drop-in move.

---

## 3. Handling Unknown `gazatteer.duckdb` Location & Schema Safely

Because the exact deployment path and table schema of `gazatteer.duckdb` vary across environments, `infrastructure/gazetteer.py` avoids hardcoded paths or column assumptions:

1. **Zero-Config Path Resolution (in priority order):**
   1. Explicit env var: `FORTRESS_GAZETTEER_DB_PATH`
   2. Shared GeoInt env var: `GEOINT_GAZETTEER_DB_PATH`
   3. Auto-probe common sibling/default filenames if present on disk:
      - `<dirname(FORTRESS_OPS_DB_PATH)>/gazatteer.duckdb` and `gazetteer.duckdb`
      - `/app/db/gazatteer.duckdb` and `/app/db/gazetteer.duckdb`
   - If no file exists on disk, return `{ "configured": false, "results": [] }` cleanly with zero startup failure (OSM Monitor falls back seamlessly to text + coordinate search).

2. **Schema Auto-Discovery (`_discover_schema(conn)`):**
   - Reads `SHOW TABLES` (or uses `FORTRESS_GAZETTEER_TABLE` if set) and inspects `DESCRIBE <table>` once on first connect.
   - Maps column aliases automatically (overridable via JSON/env if needed):
     - **Name:** `name`, `place_name`, `location_name`, `asciiname`, `toponym`, `label`
     - **Latitude:** `lat`, `latitude`, `y`, `center_lat`
     - **Longitude:** `lon`, `lng`, `long`, `longitude`, `x`, `center_lon`
     - **Admin/Context (optional):** `state`/`admin1`, `district`/`admin2`, `country`/`iso`, `feature_class`/`fclass`/`type`/`category`, `population`/`importance`/`rank`

3. **Strict Read-Only Isolation:**
   - Opens with `duckdb.connect(str(path), read_only=True)` completely isolated from `host.ops_read()` / `geoint_master.duckdb` so 1.3M-row queries never contend with ingest or alert writes.
   - Serializes/pools reads safely with a lightweight read lock and short bounded LRU caches on normalized queries and 4-decimal quantized coordinates (`~11 m` grid).

---

## 4. High-Speed Query Design for 13 Lakh (1.3M) Rows

1. **Reverse Geocode (Two-Stage Expanding Envelope → Refine):**
   - Step through widening bounding boxes (`r ∈ [2, 10, 30, 75] km`) using `domain/geodesy.bbox_envelope(lat, lon, r)`.
   - DuckDB column min/max zone maps skip almost all row groups immediately.
   - Compute exact Haversine distance (`km`) and compass direction (`N`, `NNE`, `NE`, ...) **only** on candidates inside the first non-empty envelope.
   - Return top `limit` hits + human summary (e.g., `"~2.1 km NE of Bum La Pass (Tawang)"`).

2. **Forward Geocode (Tiered Ranking + Viewport/Border Bias):**
   - Require `len(q.strip()) >= 2`.
   - Rank exact match (`LOWER(name) = LOWER(?)`) > prefix match (`LOWER(name) LIKE LOWER(?) || '%'`) > substring match (`ILIKE`), weighted with optional `south,west,north,east` viewport or active `region` / `border:<CODE>` bounding-box bias and feature priority/population.

3. **Spatial Radius Pushdown on OSM Monitor (`store.py`):**
   - Extend `_changes_where()` and `_scope_sql()` with optional `near_lat`, `near_lon`, `radius_km`:
     - Bounding-box pre-filter on `e.lat`, `e.lon`, refined by exact Haversine distance `<= radius_km`.
     - Works uniformly across `/changes`, `/changes/count`, `/changes.geojson`, `/export/csv`, `/changesets`, `/editors`, and `/summary`, respecting `border:<CODE>`, `area:<ID>`, and `_limited()` user scopes.

---

## 5. UI Flow in `2 · Time range & search`

- **Single Omnibox (`PlaceSearchInput.tsx`):**
  - **Normal text:** Debounces `q` for text filtering AND queries `/fortress/osm/geocode?q=...&region=...`.
  - **Coordinates (`parseLatLon()`):** Automatically detects `DD`, `DMS`, or `DDM` coordinates (e.g., `27°35'10"N, 91°51'32"E`), calls `/fortress/osm/reverse`, and offers `"Near <Place> (<km> <dir>) · Filter within 10 km"`.
- **Selected Place/Coordinate State:**
  - Displays chip `Near <Place> · [10 km ▾] ×` (`2 / 5 / 10 / 25 / 50 km` dropdown).
  - Flies the MapLibre map to `(lat, lon)` and draws a temporary dashed search-radius circle layer (`osm-mon-search-ring`).
- **Reverse-Geocoded Context in [`ObjectDetail.tsx`](file:///C:/pravartak/Fotress_SICD/frontend/fortress/src/osm/monitor/ObjectDetail.tsx):**
  - Lazily resolves nearest landmark for the opened OSM change's `(lat, lon)` so unnamed border tracks/bunkers immediately carry geographic context.
