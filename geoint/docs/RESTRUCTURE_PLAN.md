# GeoInt & Fortress SNSF Architecture Master Plan: Target Structure & Engineering Blueprint

**Document Version:** 3.0 (Masterclass Architecture Specification)  
**Status:** APPROVED ARCHITECTURAL BLUEPRINT. **Phases 1-4 executed 2026-11-24 (see section 9).**  
**System:** SNSF Geospatial Intelligence System (`satellite_imagery_service` + `ingestion_service`)  
**Scope:** Structural architecture, module decomposition, file-by-file organization, database schemas, and interface boundaries.

---

## 1. Executive Architecture Summary & Core Vision

The SNSF Geospatial Intelligence platform is structured around a domain-driven, modular architecture designed for high scalability, fault isolation, and clear boundaries of ownership:

1. **`imagery/` is the Shared Geospatial Processing Foundation:**  
   `imagery/` owns all reusable, domain-agnostic GIS operations, raster manipulations, vector algorithms, clipping, reprojection, stitching, mosaic generation, tiling, spatial indexing, coordinate systems, and cloud storage abstractions. It provides an optimized, mathematically sound spatial engine that powers the entire system.
2. **`medium_resolution/`, `nightlight/`, and `osm/` are Dedicated Domain Modules:**  
   Placed beside `imagery/`, each domain module owns its complete domain workflow: scheduled scans, algorithmic analysis, results persistence, temporal trend evaluation, alerting, and reporting.
   - `medium_resolution/` owns optical satellite intelligence (Sentinel-2, PlanetScope), encapsulating `change_detection` (MCCA-Net, BiT, TinyCD) and `flight_detection` (airfield aircraft detection).
   - `nightlight/` owns nighttime light radiometry (VIIRS DNB, NASA Black Marble), anomaly detection, and blackout tracking.
   - `osm/` owns OpenStreetMap differential synchronization, vector change detection, and tactical buffer analysis.
3. **Domain Modules Call Shared `imagery` Capabilities:**  
   Whenever a domain module requires raster operations, vector geometry, clipping, or mosaic stitching, it invokes `imagery/` through stable internal interfaces. No domain module duplicates GIS algorithms.
4. **`assistant/` provides Conversational Geospatial AI:**  
   Encapsulates chat storage, LLM orchestration (Yukta/Gemma), vector embeddings, geospatial tool execution, and the headless capability endpoint (`satellite_query`) for SNSF's unified assistant.
5. **`ingestion_service` is an Independent, Decoupled Container:**  
   Fetches raw data from external providers (Planet, Sentinel, NASA LAADS, Geofabrik/OSM) with autonomous schedules, rate limiters, retries, and dead-letter queues. It stages files on shared NAS storage and delivers validated payloads to GeoInt via typed HTTP endpoints—with zero direct database coupling.
6. **`fortress` Mirrors Domain Modules for Customer Workflows:**  
   Customer-specific rules, watched places, human-in-the-loop analyst review, operational screens, and customized reports live in `fortress/`. Fortress never runs heavy GIS or GPU engines directly; it delegates heavy compute to GeoInt exclusively via the `geoint.sdk` facade.

```mermaid
graph TD
    subgraph INGESTION_TIER [Ingestion Service Container: ingest]
        EXT[External Providers<br/>Planet / Sentinel / NASA / OSM] -->|Raw Streams| INGEST[ingestion_service<br/>Runner, Schedulers, Dead-Letter]
        INGEST -->|Staged Blobs| NAS_STAGE[(NAS Staging Area)]
    end

    INGEST -->|POST /internal/v1/ingest/*| WEB_API[satellite_imagery_service / web API]

    subgraph GEOINT_CORE [geoint: Heavy Geospatial Platform & Engines]
        direction TB
        IMG[modules/imagery<br/>SHARED GIS FOUNDATION<br/>Raster, Vector, Stitching, Mosaics, Tiling]
        
        MR[modules/medium_resolution<br/>Change & Flight Detection<br/>Scans, Store, Trends, Alerts]
        NL[modules/nightlight<br/>VIIRS Radiance & Anomalies<br/>Scans, Store, Trends, Alerts]
        OSM[modules/osm<br/>Vector Diffs & Infrastructure<br/>Scans, Store, Trends, Alerts]
        AST[modules/assistant<br/>Geospatial Conversational AI<br/>LLM, Embeddings, Tools]

        MR -->|Calls GIS Processing| IMG
        NL -->|Calls GIS Processing| IMG
        OSM -->|Calls GIS Processing| IMG
        AST -->|Queries Engines via SDK| MR
        AST -->|Queries Engines via SDK| NL
        AST -->|Queries Engines via SDK| OSM
        AST -->|Queries Basemap / Metadata| IMG
    end

    subgraph FORTRESS_CUSTOMER [fortress: Customer Operations & Review Layer]
        F_IMG[modules/imagery<br/>Place Imagery, Mosaics, Bundles]
        F_MR[modules/medium_resolution<br/>Place Change & Flight Monitoring<br/>Rules, Review Cockpit, Alerts]
        F_NL[modules/nightlight<br/>Facility Radiance Monitoring<br/>Rules, Screens, Alerts]
        F_OSM[modules/osm<br/>Watched Infrastructure<br/>Events, Screens, Alerts]
        F_OPS[Customer Operations<br/>daily_scan, places, uploads,<br/>retention, maintenance, policy]
    end

    WEB_API --> GEOINT_CORE
    F_IMG -->|Calls via geoint.sdk| IMG
    F_MR -->|Calls via geoint.sdk| MR
    F_NL -->|Calls via geoint.sdk| NL
    F_OSM -->|Calls via geoint.sdk| OSM
    F_OPS -->|Calls via geoint.sdk| GEOINT_CORE

    subgraph WORKER_TIER [Worker Container: worker]
        WORKER[geoint / workers<br/>GPU Inference, Batch Tiling, Scans]
        WORKER --> GEOINT_CORE
    end

    subgraph PERSISTENCE_TIER [Database & Shared Storage]
        DB[(PostGIS / DuckDB Multi-Schema Store)]
        NAS_PROD[(NAS Products & Customer Runs)]
    end

    GEOINT_CORE --> DB
    FORTRESS_CUSTOMER --> DB
    GEOINT_CORE --> NAS_PROD
```

---

## 2. Complete Target Directory & File-by-File Blueprint

### 2.1 `satellite_imagery_service` — Detailed Structure

```text
services/satellite_imagery_service/
│
├── README.md
├── Dockerfile
├── docker-compose.yml
├── entrypoints/
│   ├── web.py                                        # FastAPI server (latency-first, CPU, auth, review)
│   └── worker.py                                     # Celery/Arq worker (heavy jobs, GPU inference, tile math)
│
├── geoint/                                           # Customer-neutral geospatial processing platform
│   ├── pyproject.toml
│   └── src/geoint/
│       ├── __init__.py
│       ├── main.py                                   # Application factory & route mounting
│       │
│       ├── platform/                                 # Platform infrastructure & cross-cutting concerns
│       │   ├── __init__.py
│       │   ├── config.py                             # Typed environment configuration (Pydantic Settings)
│       │   ├── database.py                           # DB pool, multi-schema routing, transaction managers
│       │   ├── logging.py                            # Structured JSON telemetry and tracing
│       │   ├── errors.py                             # Standard exception hierarchy and HTTP error mappers
│       │   ├── guard.py                              # Safe-guard checking & environment validation
│       │   └── access/                               # GeoInt Access Engine (customer-neutral auth base)
│       │       ├── __init__.py
│       │       ├── auth_core.py                      # Token verification, JWT handling
│       │       ├── sso.py                            # SNSF SSO client integration
│       │       ├── roles.py                          # Base RBAC role definitions
│       │       ├── scope.py                          # Spatial and location scope guards
│       │       └── audit.py                          # Immutable security audit log writer
│       │
│       ├── api/                                      # Root API gateway & health endpoints
│       │   ├── __init__.py
│       │   ├── routes.py                             # Base router combining all module APIs
│       │   ├── health.py                             # Liveness & readiness probes (/health/live, /health/ready)
│       │   └── internal_ingest.py                    # Internal ingestion dispatch (/internal/v1/ingest/*)
│       │
│       ├── capabilities/                             # Headless service integration endpoints
│       │   ├── __init__.py
│       │   └── satellite_query.py                    # Unified SNSF Assistant capability endpoint
│       │
│       ├── workers/                                  # Background job runners & scheduler engines
│       │   ├── __init__.py
│       │   ├── scheduler.py                          # Distributed cron / interval job dispatcher
│       │   ├── gpu_runner.py                         # GPU worker loop & batch queue manager
│       │   ├── answers.py                            # Asynchronous LLM answering worker
│       │   ├── sso_sync.py                           # Periodic user/role synchronization from SNSF SSO
│       │   └── repair.py                             # Data consistency and index repair worker
│       │
│       ├── infrastructure/                           # External service adapters & storage clients
│       │   ├── __init__.py
│       │   ├── nas.py                                # NAS filesystem client & marker guards
│       │   ├── database/                             # SQLAlchemy / asyncpg / DuckDB adapters
│       │   ├── ml/                                   # PyTorch runtime, CUDA device manager, ONNX loader
│       │   ├── llm/                                  # LLM client protocols & provider adapters
│       │   └── storage/                              # MinIO / S3 / Local blob storage driver
│       │
│       ├── models/                                   # Shared domain primitives & value objects
│       │   ├── __init__.py
│       │   ├── geometry.py                           # BoundingBox, Polygon, CoordinateReferenceSystem
│       │   ├── temporal.py                           # TimeRange, ObservationWindow
│       │   └── common.py                             # PagedResults, HealthStatus, JobDescriptor
│       │
│       ├── sdk/                                      # THE EXCLUSIVE CONTRACT EXPOSED TO FORTRESS
│       │   ├── __init__.py                           # Clean facade exports
│       │   ├── core.py                               # Stable interface to GeoInt engines
│       │   ├── monitoring.py                         # Customer monitoring port definitions
│       │   ├── types.py                              # Public data transfer objects (DTOs)
│       │   └── testing.py                            # Mock SDK providers for customer testing
│       │
│       └── modules/                                  # Domain & foundation modules
│           │
│           ├── imagery/                              # ============================================
│           │   │                                     # 1. SHARED GEOSPATIAL FOUNDATION
│           │   │                                     # ============================================
│           │   ├── __init__.py
│           │   ├── api/                              # REST API for geospatial utility operations
│           │   │   ├── __init__.py
│           │   │   ├── routes.py                     # /api/v1/imagery/* router
│           │   │   ├── raster.py                     # Raster processing endpoints
│           │   │   ├── vector.py                     # Vector conversion & validation endpoints
│           │   │   ├── mosaics.py                    # Mosaic generation & query endpoints
│           │   │   └── whitebox.py                   # Hydrology / terrain processing endpoints
│           │   ├── application/                      # Application use cases & workflow orchestration
│           │   │   ├── __init__.py
│           │   │   ├── service.py                    # Primary ImageryFoundationService facade
│           │   │   ├── clip.py                       # Clipping workflows & polygon masking
│           │   │   ├── bundle.py                     # Packaging scenes into GeoTIFF/SHP bundles
│           │   │   ├── conversion.py                 # Format translation (GeoTIFF, COG, PMTiles, SHP)
│           │   │   └── postgis_ops.py                # Heavy spatial database operations
│           │   ├── domain/                           # Pure spatial domain models & calculations
│           │   │   ├── __init__.py
│           │   │   ├── aoi_shapes.py                 # AOI geometry representations
│           │   │   ├── schemas.py                    # Mosaic and raster data contracts
│           │   │   └── vector_ops.py                 # Pure geometric calculation rules
│           │   ├── infrastructure/                   # GIS engine bindings & driver implementations
│           │   │   ├── __init__.py
│           │   │   ├── roots.py                      # Filesystem root resolution & NAS paths
│           │   │   ├── cloud_store.py                # Cloud/NAS object storage repository
│           │   │   ├── planet_adapter.py             # Planet tile parser & metadata extractor
│           │   │   ├── runtime.py                    # GDAL / PROJ environment runtime checks
│           │   │   ├── sedona_ops.py                 # Apache Sedona / Spark distributed spatial ops
│           │   │   └── whitebox_ops.py               # WhiteboxTools engine driver
│           │   │
│           │   ├── gis/                              # Fundamental GIS operations
│           │   │   ├── __init__.py
│           │   │   ├── distance.py                   # Great circle, Vincenty, planar distance math
│           │   │   ├── area.py                       # Geodesic polygon area calculations
│           │   │   └── bbox.py                       # Bounding box expansion, intersection, union
│           │   ├── geoprocessing/                    # Spatial algorithms & surface analysis
│           │   │   ├── __init__.py
│           │   │   ├── surface.py                    # Slope, aspect, hillshade, contours
│           │   │   ├── hydrology.py                  # Watershed delineation, flow accumulation
│           │   │   └── proximity.py                  # Euclidean distance grids, cost paths
│           │   ├── raster_processing/                # Low-level raster manipulation
│           │   │   ├── __init__.py
│           │   │   ├── bands.py                      # Band stacking, extraction, NDVI/NDWI math
│           │   │   ├── resample.py                   # Bilinear, cubic, lanczos, nearest resampling
│           │   │   ├── normalize.py                  # Min-max, z-score, percent-clip normalization
│           │   │   └── nodata.py                     # NoData mask generation and fill
│           │   ├── vector_processing/                # Low-level vector geometry
│           │   │   ├── __init__.py
│           │   │   ├── simplify.py                   # Douglas-Peucker & Visvalingam simplification
│           │   │   ├── buffer.py                     # Exact & geodesic polygon buffering
│           │   │   ├── clean.py                      # Self-intersection repair, sliver removal
│           │   │   └── topology.py                   # Snapping, planarization, topological checks
│           │   ├── clipping/                         # AOI mask cutting & extraction
│           │   │   ├── __init__.py
│           │   │   ├── raster_clip.py                # Mask raster array to polygon with alpha channel
│           │   │   └── vector_clip.py                # Clip feature collections to polygon boundary
│           │   ├── reprojection/                     # CRS transforms & warp operations
│           │   │   ├── __init__.py
│           │   │   ├── warp.py                       # GDAL warp / Rasterio warp wrapper
│           │   │   └── crs_transform.py              # PyProj point/vector coordinate transforms
│           │   ├── stitching/                        # Multi-tile blending & alignment
│           │   │   ├── __init__.py
│           │   │   ├── align.py                      # Sub-pixel image co-registration & alignment
│           │   │   ├── seamlines.py                  # Voronoi / graph-cut seamline optimization
│           │   │   └── blend.py                      # Multi-band feathering & spline blending
│           │   ├── mosaics/                          # Mosaic pyramid construction
│           │   │   ├── __init__.py
│           │   │   ├── builder.py                    # Assembles scene tiles into seamless mosaic
│           │   │   ├── catalog.py                    # Spatial index & footprint catalog of mosaics
│           │   │   └── pyramids.py                   # Overview generation (2x, 4x, 8x, 16x)
│           │   ├── tiling/                           # Map tile serving & cutting
│           │   │   ├── __init__.py
│           │   │   ├── slippy.py                     # Standard XYZ / Slippy map tile generator
│           │   │   ├── quadkey.py                    # Bing Maps quadkey conversion
│           │   │   └── pmtiles.py                    # Single-file PMTiles archive packager
│           │   ├── geometry/                         # Shapely wrappers & geometric primitives
│           │   │   ├── __init__.py
│           │   │   ├── convex_hull.py                # Convex hull and minimal bounding rectangle
│           │   │   └── centroid.py                   # Pole of inaccessibility & true centroids
│           │   ├── spatial_indexing/                 # Fast spatial querying structures
│           │   │   ├── __init__.py
│           │   │   ├── rtree.py                      # Libspatialindex R-tree index wrapper
│           │   │   ├── h3_grid.py                    # Uber H3 hexagonal discrete global grid index
│           │   │   └── s2_grid.py                    # Google S2 spherical geometry cell indexing
│           │   ├── coordinate_systems/               # CRS registry & UTM auto-detection
│           │   │   ├── __init__.py
│           │   │   ├── registry.py                   # EPSG database resolver and WKT parser
│           │   │   └── utm.py                        # Auto-determines optimal UTM zone for longitude
│           │   ├── validation/                       # Geometry & raster integrity validators
│           │   │   ├── __init__.py
│           │   │   ├── ogc.py                        # OGC simple feature standard validator
│           │   │   └── raster_check.py               # GeoTIFF tag, projection, and extent check
│           │   ├── cloud_store/                      # Storage driver abstraction
│           │   │   ├── __init__.py
│           │   │   ├── s3.py                         # S3 / MinIO client for raster COGs
│           │   │   └── nas.py                        # Direct NAS path resolver with flock
│           │   ├── bundles/                          # Export bundle builder
│           │   │   ├── __init__.py
│           │   │   └── packager.py                   # Packs GeoTIFF + GeoJSON + PDF into ZIP archive
│           │   └── tests/                            # Comprehensive GIS mathematical unit tests
│           │       ├── __init__.py
│           │       ├── test_clipping.py
│           │       ├── test_reprojection.py
│           │       ├── test_stitching.py
│           │       ├── test_vector_ops.py
│           │       └── fixtures/                     # Standard spatial test GeoTIFFs and GeoJSONs
│           │
│           ├── medium_resolution/                    # ============================================
│           │   │                                     # 2. MEDIUM RESOLUTION OPTICAL DOMAIN
│           │   │                                     # ============================================
│           │   ├── __init__.py
│           │   ├── api/                              # REST API for medium-resolution operations
│           │   │   ├── __init__.py
│           │   │   ├── routes.py                     # Mounts change detection, flights, and scans
│           │   │   ├── change_routes.py              # /api/v1/medium-res/changes/*
│           │   │   ├── flight_routes.py              # /api/v1/medium-res/flights/*
│           │   │   └── scan_routes.py                # /api/v1/medium-res/scans/*
│           │   ├── application/                      # Application orchestrators & use cases
│           │   │   ├── __init__.py
│           │   │   ├── scan_service.py               # Medium-res optical scan lifecycle manager
│           │   │   ├── change_service.py             # Change detection execution coordinator
│           │   │   └── flight_service.py             # Airfield flight detection coordinator
│           │   ├── domain/                           # Pure domain models
│           │   │   ├── __init__.py
│           │   │   ├── models.py                     # ChangeRun, ChangePolygon, AircraftDetection
│           │   │   ├── criteria.py                   # Minimum area, threshold score, cloud limit
│           │   │   └── exceptions.py                 # IncompatibleSceneError, CloudCoverExceededError
│           │   ├── infrastructure/                   # Persistence & external engine bridges
│           │   │   ├── __init__.py
│           │   │   ├── repository.py                 # Database persistence for medium-res runs
│           │   │   └── gpu_adapter.py                # Submits inference jobs to Celery/GPU queue
│           │   │
│           │   ├── scans/                            # Optical scan pipelines
│           │   │   ├── __init__.py
│           │   │   ├── orchestrator.py               # Manages multi-scene acquisition & alignment
│           │   │   └── preflight.py                  # Validates sensor pair availability & dates
│           │   ├── store/                            # Domain persistence schema & queries
│           │   │   ├── __init__.py
│           │   │   ├── schema.py                     # DDL for change runs, polygons, detections
│           │   │   └── queries.py                    # Optimized spatial queries for observation history
│           │   ├── trend_analysis/                   # Multi-temporal trend evaluation
│           │   │   ├── __init__.py
│           │   │   ├── series.py                     # Builds temporal observation curves across dates
│           │   │   └── velocity.py                   # Calculates rate of earthworks/construction change
│           │   ├── alerts/                           # Alert rule evaluation & event dispatch
│           │   │   ├── __init__.py
│           │   │   ├── evaluator.py                  # Evaluates threshold breaches (e.g. >5000m² change)
│           │   │   └── events.py                     # Dispatches AlertTriggeredEvent
│           │   ├── reports/                          # Report generation
│           │   │   ├── __init__.py
│           │   │   ├── pdf_generator.py              # Renders tactical PDF change analysis brief
│           │   │   └── geojson_export.py             # Generates compliant FeatureCollection exports
│           │   │
│           │   ├── change_detection/                 # Sub-engine: Surface Change Detection
│           │   │   ├── __init__.py
│           │   │   ├── engine/                       # Pipeline coordinator (pair in -> polygons out)
│           │   │   │   ├── __init__.py
│           │   │   │   ├── pipeline.py               # Step executor: align -> mask -> infer -> vector
│           │   │   │   └── alignment.py              # Sub-pixel co-registration between dates
│           │   │   ├── models/                       # Deep learning neural network architectures
│           │   │   │   ├── __init__.py
│           │   │   │   ├── mccanet.py                # MCCA-Net architecture (primary model)
│           │   │   │   ├── bit.py                    # Bitemporal Image Transformer
│           │   │   │   ├── changeformer.py           # ChangeFormer transformer architecture
│           │   │   │   ├── tinycd.py                 # TinyCD lightweight change model
│           │   │   │   ├── snunet.py                 # SNUNet multi-scale dense network
│           │   │   │   ├── stanet.py                 # Spatial-Temporal Attention Network
│           │   │   │   └── fc_ef_res.py              # Fully Convolutional Early Fusion ResNet
│           │   │   ├── preprocessing/                # Input preparation & normalization
│           │   │   │   ├── __init__.py
│           │   │   │   ├── cloud_mask.py             # Rule-based & ML cloud/shadow masking
│           │   │   │   └── hist_match.py             # Radiometric histogram matching across dates
│           │   │   ├── postprocessing/               # Raw inference tensor -> vector features
│           │   │   │   ├── __init__.py
│           │   │   │   ├── morphology.py             # Binary opening/closing, hole filling
│           │   │   │   ├── polygonize.py             # Raster to vector polygon extraction
│           │   │   │   └── filter.py                 # Area filter & confidence scoring
│           │   │   ├── gpu/                          # GPU execution & memory optimization
│           │   │   │   ├── __init__.py
│           │   │   │   ├── runner.py                 # CUDA FP16 batched inference runner
│           │   │   │   └── pool.py                   # Model weight cache & VRAM manager
│           │   │   └── tests/                        # Change detection unit & golden tests
│           │   │       ├── __init__.py
│           │   │       └── test_mccanet.py
│           │   │
│           │   ├── flight_detection/                 # Sub-engine: Airfield Aircraft Detection
│           │   │   ├── __init__.py
│           │   │   ├── engine/                       # Aircraft detection pipeline coordinator
│           │   │   │   ├── __init__.py
│           │   │   │   └── detector.py               # Coordinates tile slicing, inference, and merge
│           │   │   ├── models/                       # Object detection models
│           │   │   │   ├── __init__.py
│           │   │   │   ├── yolo_obb.py               # Oriented Bounding Box YOLO aircraft model
│           │   │   │   └── faster_rcnn.py            # Rotated Faster R-CNN backend
│           │   │   ├── preprocessing/                # Chip generation
│           │   │   │   ├── __init__.py
│           │   │   │   └── slicer.py                 # Slices large airfield rasters with 20% overlap
│           │   │   ├── postprocessing/               # Detection aggregation
│           │   │   │   ├── __init__.py
│           │   │   │   ├── rot_nms.py                # Rotated Non-Maximum Suppression (OBB NMS)
│           │   │   │   └── classify.py               # Classifies aircraft type (fighter, cargo, rotary)
│           │   │   ├── gpu/                          # GPU execution
│           │   │   │   ├── __init__.py
│           │   │   │   └── runner.py                 # Batched tensor inference runner
│           │   │   └── tests/                        # Aircraft detection unit tests
│           │   │       ├── __init__.py
│           │   │       └── test_detector.py
│           │   │
│           │   └── tests/                            # Medium-res module tests
│           │       ├── __init__.py
│           │       └── test_scans.py
│           │
│           ├── nightlight/                           # ============================================
│           │   │                                     # 3. NIGHTLIGHT (VIIRS/NTL) DOMAIN
│           │   │                                     # ============================================
│           │   ├── __init__.py
│           │   ├── api/                              # REST API for nightlight operations
│           │   │   ├── __init__.py
│           │   │   ├── routes.py                     # /api/v1/nightlight/* router
│           │   │   └── stats.py                      # Radiance stats & anomaly query endpoints
│           │   ├── application/                      # Use cases & workflows
│           │   │   ├── __init__.py
│           │   │   ├── service.py                    # NightlightDomainService coordinator
│           │   │   └── ingest_handler.py             # Receives raw NASA granules from ingestion service
│           │   ├── domain/                           # Pure domain models
│           │   │   ├── __init__.py
│           │   │   ├── models.py                     # RadianceRecord, BlackoutAnomaly, ZonalRadiance
│           │   │   └── thresholds.py                 # Outage criteria & statistical standard deviations
│           │   ├── infrastructure/                   # Persistence & external data drivers
│           │   │   ├── __init__.py
│           │   │   ├── repository.py                 # Radiance time-series database operations
│           │   │   └── viirs_reader.py               # HDF5 / NetCDF / GeoTIFF VIIRS granule reader
│           │   │
│           │   ├── scans/                            # Scan lifecycle
│           │   │   ├── __init__.py
│           │   │   └── pipeline.py                   # Automated daily/monthly nightlight processing
│           │   ├── store/                            # Nightlight persistence schema
│           │   │   ├── __init__.py
│           │   │   └── schema.py                     # DDL for radiance metrics and anomaly logs
│           │   ├── raster_analysis/                  # VIIRS DNB raster processing
│           │   │   ├── __init__.py
│           │   │   ├── calibration.py                # Radiance calibration & solar stray light filter
│           │   │   ├── lunar_correction.py           # Lunar phase and illumination angle adjustment
│           │   │   └── cloud_mask.py                 # VNP46A2 cloud and ephemeral light masking
│           │   ├── intensity_analysis/               # Radiometric analysis
│           │   │   ├── __init__.py
│           │   │   ├── zonal_stats.py                # Computes mean, median, sum radiance per polygon
│           │   │   └── delta.py                      # Baseline vs current radiance delta calculation
│           │   ├── anomaly_detection/                # Outage and surge detection
│           │   │   ├── __init__.py
│           │   │   ├── blackout.py                   # Identifies statistically significant power blackouts
│           │   │   └── activity_spike.py             # Identifies unauthorized illumination surges
│           │   ├── trend_analysis/                   # Long-term trends
│           │   │   ├── __init__.py
│           │   │   └── series.py                     # Monthly & yearly economic proxy trends
│           │   ├── alerts/                           # Nightlight alerting
│           │   │   ├── __init__.py
│           │   │   └── blackout_alerts.py            # Generates alerts for critical infrastructure outages
│           │   ├── reports/                          # Nightlight summaries
│           │   │   ├── __init__.py
│           │   │   └── brief.py                      # PDF/GeoJSON nightlight activity summaries
│           │   └── tests/                            # Nightlight unit tests
│           │       ├── __init__.py
│           │       └── test_radiance.py
│           │
│           ├── osm/                                  # ============================================
│           │   │                                     # 4. OPENSTREETMAP (VECTOR) DOMAIN
│           │   │                                     # ============================================
│           │   ├── __init__.py
│           │   ├── api/                              # REST API for OSM operations
│           │   │   ├── __init__.py
│           │   │   ├── routes.py                     # /api/v1/osm/* router
│           │   │   ├── tiles.py                      # Vector tile proxy endpoints
│           │   │   └── changes.py                    # OSM change log query endpoints
│           │   ├── application/                      # Use cases & workflows
│           │   │   ├── __init__.py
│           │   │   ├── service.py                    # OSMDomainService coordinator
│           │   │   └── diff_ingest.py                # Ingestion handler for OSC daily diffs
│           │   ├── domain/                           # Pure domain models
│           │   │   ├── __init__.py
│           │   │   ├── models.py                     # OSMFeatureChange, TacticalTag, DiffSummary
│           │   │   └── rules.py                      # Critical tags (highway, military, barrier, aeroway)
│           │   ├── infrastructure/                   # External bridges & database
│           │   │   ├── __init__.py
│           │   │   ├── repository.py                 # Persistence for OSM entity changes
│           │   │   ├── tileserver_client.py          # Proxy client to internal Planetiler/Martin
│           │   │   └── geocoder_client.py            # Proxy client to Nominatim/Photon geocoder
│           │   │
│           │   ├── scans/                            # Periodic diff checking scans
│           │   │   ├── __init__.py
│           │   │   └── diff_scan.py                  # Scans regions against latest published diffs
│           │   ├── store/                            # Persistence schema
│           │   │   ├── __init__.py
│           │   │   └── schema.py                     # DDL for OSM entities, versions, and events
│           │   ├── sync/                             # Tileserver & planet database sync
│           │   │   ├── __init__.py
│           │   │   ├── pyosmium_bridge.py            # Applies .osc diffs to local planet data
│           │   │   └── tile_rebuilder.py             # Invalidates and rebuilds changed vector tiles
│           │   ├── diff_processing/                  # OSC parser & feature extraction
│           │   │   ├── __init__.py
│           │   │   ├── osc_parser.py                 # Parses nodes, ways, relations from OSC stream
│           │   │   └── geometry_builder.py           # Reconstructs Linestrings and Polygons from ways
│           │   ├── change_detection/                 # Semantic infrastructure change extraction
│           │   │   ├── __init__.py
│           │   │   ├── road_changes.py               # Identifies new, modified, or severed road segments
│           │   │   ├── structure_changes.py          # Detects new construction, buildings, and barriers
│           │   │   └── tag_filter.py                 # Filters changes to high-value tactical tags
│           │   ├── spatial_analysis/                 # Spatial proximity & corridor analysis
│           │   │   ├── __init__.py
│           │   │   ├── corridor_buffer.py            # Evaluates changes within 1km/5km/10km of borders
│           │   │   └── intersection.py               # Spatial intersection with protected zones
│           │   ├── trend_analysis/                   # Infrastructure growth velocity
│           │   │   ├── __init__.py
│           │   │   └── growth.py                     # Measures road network expansion over time
│           │   ├── alerts/                           # OSM event alerts
│           │   │   ├── __init__.py
│           │   │   └── critical_alerts.py            # Generates alerts for military/border road creation
│           │   ├── reports/                          # Reporting
│           │   │   ├── __init__.py
│           │   │   └── diff_report.py                # Generates OSM change audit briefings
│           │   └── tests/                            # OSM unit tests
│           │       ├── __init__.py
│           │       └── test_diff_parser.py
│           │
│           └── assistant/                            # ============================================
│               │                                     # 5. GEOSPATIAL CONVERSATIONAL AI
│               │                                     # ============================================
│               ├── __init__.py
│               ├── api/                              # REST API for chat
│               │   ├── __init__.py
│               │   ├── routes.py                     # /api/v1/satellite/chat/*
│               │   └── sse.py                        # Server-Sent Events (SSE) streaming handler
│               ├── application/                      # Agent orchestration & prompt pipelines
│               │   ├── __init__.py
│               │   ├── agent.py                      # Main ReAct conversational agent loop
│               │   ├── dispatcher.py                 # Tool invocation dispatcher
│               │   ├── summarizer.py                 # Context window summarizer & compactor
│               │   └── live_pipeline.py              # Real-time change query resolver
│               ├── domain/                           # Conversational domain models & guardrails
│               │   ├── __init__.py
│               │   ├── models.py                     # ChatSession, Message, ToolCall, EvidenceCard
│               │   ├── guardrails.py                 # Prompt injection guards & classification filters
│               │   └── coords.py                     # Coordinate parsing & bounding box extraction
│               ├── infrastructure/                   # LLM & vector persistence adapters
│               │   ├── __init__.py
│               │   ├── llm_adapter.py                # Integration with Yukta, Gemma 2/3, Ollama
│               │   ├── vector_store.py               # Vector database client (pgvector/Chroma)
│               │   └── tracing.py                    # OpenTelemetry LLM tracing & token accounting
│               │
│               ├── chat_store/                       # Persistent session and message store
│               │   ├── __init__.py
│               │   ├── schema.py                     # DDL for sessions, messages, feedback
│               │   └── repository.py                 # Conversation CRUD operations
│               ├── llm/                              # Provider connectors
│               │   ├── __init__.py
│               │   ├── base.py                       # Abstract Base Class for LLM providers
│               │   ├── yukta.py                      # Private Yukta model connector
│               │   └── generic.py                    # OpenAI-compatible / local Ollama connector
│               ├── embeddings/                       # Embedding generation & spatial indexing
│               │   ├── __init__.py
│               │   ├── generator.py                  # Text embedding generator (e.g. BGE/Gemma)
│               │   └── spatial_index.py              # Semantic vector search for place descriptions
│               ├── tools/                            # Engine tool declarations (calls geoint.sdk)
│               │   ├── __init__.py
│               │   ├── query_change.py               # Tool: Ask change detection engine for an area
│               │   ├── query_flights.py              # Tool: Ask flight detector for airfield aircraft
│               │   ├── query_nightlight.py           # Tool: Ask nightlight engine for radiance delta
│               │   └── query_osm.py                  # Tool: Ask OSM engine for new roads/structures
│               └── conversations/                    # Memory & session state manager
│                   ├── __init__.py
│                   ├── memory.py                     # Short-term and working memory manager
│                   └── context.py                    # Context window compaction and token budgeting
```

---

### 2.2 `fortress` — Detailed Structure

```text
services/satellite_imagery_service/fortress/
│
├── pyproject.toml
├── module.json                                       # Fortress customer manifest (prefix: /fortress)
└── src/fortress/
    ├── __init__.py
    ├── module.py                                     # build_manifest(): declares routes, engines, ports
    ├── hooks.py                                      # Lifecycle hooks (startup, health, shutdown)
    ├── services.py                                   # Helper functions calling geoint.sdk
    │
    ├── platform/                                     # Customer policy hooks given to geoint access
    │   ├── __init__.py
    │   ├── policy.py                                 # Fortress customer RBAC & permissions
    │   └── regions.py                                # Customer geographic region resolvers
    │
    ├── api/                                          # Customer API router: /fortress/*
    │   ├── __init__.py
    │   └── routes.py                                 # Mounts all customer module routes
    │
    ├── capabilities/                                 # What Fortress adds to satellite-query
    │   ├── __init__.py
    │   └── place_query.py                            # Resolves place names and returns customer status
    │
    ├── workers/                                      # Customer scheduled jobs registered with worker
    │   ├── __init__.py
    │   └── daily_scan_job.py                         # Periodic scan job registered in geoint scheduler
    │
    ├── models/                                       # Customer business domain entities
    │   ├── __init__.py
    │   └── place.py                                  # Customer Place, MonitoredSector, ReviewTask
    │
    └── modules/                                      # Customer domain & operations modules
        │
        ├── imagery/                                  # ============================================
        │   │                                         # CUSTOMER IMAGERY WORKFLOWS
        │   │                                         # ============================================
        │   ├── __init__.py
        │   ├── api/                                  # /fortress/imagery/* routes
        │   │   ├── __init__.py
        │   │   └── routes.py
        │   ├── application/                          # Use cases
        │   │   ├── __init__.py
        │   │   └── service.py
        │   ├── domain/                               # Domain models
        │   ├── infrastructure/                       # Persistence
        │   ├── place_imagery/                        # Associates customer places with imagery scenes
        │   │   ├── __init__.py
        │   │   └── resolver.py                       # Resolves image scenes for a customer place
        │   ├── mosaics/                              # Customer mosaic catalog and selection
        │   │   ├── __init__.py
        │   │   ├── catalog.py                        # Customer-specific mosaic collection catalog
        │   │   └── backend.py                        # Implements geoint MosaicBackend port
        │   ├── clipping/                             # Place-scoped clipping
        │   │   ├── __init__.py
        │   │   └── place_clip.py                     # Clips satellite scene to customer place polygon
        │   └── bundles/                              # Customer export packages
        │       ├── __init__.py
        │       └── exporter.py                       # Packages place imagery into customer download ZIP
        │
        ├── medium_resolution/                        # ============================================
        │   │                                         # CUSTOMER CHANGE & FLIGHT MONITORING
        │   │                                         # ============================================
        │   ├── __init__.py
        │   ├── api/                                  # /fortress/medium-res/* routes
        │   │   ├── __init__.py
        │   │   ├── review_routes.py                  # Analyst review endpoints
        │   │   └── monitor_routes.py                 # Monitored places status endpoints
        │   ├── application/                          # Use cases
        │   │   ├── __init__.py
        │   │   ├── review_service.py                 # Handles analyst approve/reject/annotate
        │   │   └── monitor_service.py                # Tracks change status per monitored place
        │   ├── domain/                               # Customer change criteria
        │   │   ├── __init__.py
        │   │   └── rules.py                          # Priority scoring & alert rules per place
        │   ├── infrastructure/                       # Customer monitoring tables
        │   │   ├── __init__.py
        │   │   └── repository.py                     # fortress_monitoring table queries
        │   ├── scans/                                # Customer scan orchestration
        │   │   ├── __init__.py
        │   │   └── place_trigger.py                  # Dispatches scan for a specific place
        │   ├── change_detection/                     # Customer change monitoring
        │   │   ├── __init__.py
        │   │   ├── rules/                            # Per-place change thresholds & masks
        │   │   ├── place_monitoring/                 # Watched places list & change state
        │   │   ├── review/                           # Analyst review workflow (approve/reject)
        │   │   ├── results/                          # Customer-approved change polygons
        │   │   ├── alerts/                           # Alert dispatch to customer channels
        │   │   └── reports/                          # Customer change briefings (PDF)
        │   ├── flight_detection/                     # Customer airfield monitoring
        │   │   ├── __init__.py
        │   │   ├── rules/                            # Alert thresholds for aircraft count changes
        │   │   ├── airfields/                        # Monitored airfield registry
        │   │   ├── place_monitoring/                 # Aircraft presence on watched airbases
        │   │   ├── review/                           # Analyst validation of aircraft chips
        │   │   ├── results/                          # Confirmed aircraft detection logs
        │   │   └── alerts/                           # Strategic alert: new aircraft arrived
        │   ├── trend_analysis/                       # Place-level activity trends
        │   │   ├── __init__.py
        │   │   └── place_trends.py                   # Renders place observation curves in UI
        │   └── store/                                # Customer monitoring tables
        │       ├── __init__.py
        │       └── schema.py                         # DDL for customer review and alert tables
        │
        ├── nightlight/                               # ============================================
        │   │                                         # CUSTOMER NIGHTLIGHT MONITORING
        │   │                                         # ============================================
        │   ├── __init__.py
        │   ├── api/                                  # /fortress/nightlight/* routes
        │   │   ├── __init__.py
        │   │   └── routes.py
        │   ├── application/
        │   │   ├── __init__.py
        │   │   └── service.py
        │   ├── domain/
        │   ├── infrastructure/
        │   ├── scans/                                # Place nightlight scheduled extraction
        │   ├── place_statistics/                     # Radiance averages per place over time
        │   ├── monitoring/                           # Active facility monitoring
        │   ├── review/                               # Analyst verification of blackouts
        │   ├── alerts/                               # Customer blackout & surge notifications
        │   ├── trend_analysis/                       # Facility luminosity dashboards
        │   ├── screens/                              # UI cockpit views & widgets
        │   └── store/                                # Customer place nightlight store
        │
        ├── osm/                                      # ============================================
        │   │                                         # CUSTOMER OSM MONITORING
        │   │                                         # ============================================
        │   ├── __init__.py
        │   ├── api/                                  # /fortress/osm/* routes
        │   │   ├── __init__.py
        │   │   └── routes.py
        │   ├── application/
        │   ├── domain/
        │   ├── infrastructure/
        │   ├── scans/                                # Place-scoped OSM review cycles
        │   ├── place_monitoring/                     # Watched places & borders for OSM changes
        │   ├── change_events/                        # Tactical events (new road, altered structure)
        │   ├── review/                               # Analyst review of OSM changes
        │   ├── alerts/                               # Tactical infrastructure alerts
        │   ├── screens/                              # OSM change review dashboards
        │   └── store/                                # Customer OSM event history
        │
        ├── daily_scan/                               # ============================================
        │   │                                         # CUSTOMER OPERATIONS MODULES
        │   │                                         # ============================================
        │   ├── __init__.py
        │   ├── api/                                  # /fortress/scan/* routes
        │   ├── application/                          # pipeline.py, scan_history.py, ingest.py
        │   └── domain/                               # schedule.py
        │
        ├── places/                                   # Place management, Excel import, polygon overlap
        │   ├── __init__.py
        │   ├── api/                                  # areas.py (/fortress/places/*)
        │   ├── application/                          # places_sync.py
        │   └── domain/                               # overlap.py
        │
        ├── uploads/                                  # Ad-hoc analyst image uploads & pairwise compare
        │   ├── __init__.py
        │   ├── api/                                  # uploads.py (/fortress/uploads/*)
        │   └── application/                          # imagery_upload.py
        │
        ├── retention/                                # Temporary scan file retention & NAS purge
        │   ├── __init__.py
        │   └── application/                          # retention.py, purge.py, data_overview.py
        │
        ├── maintenance/                              # Regridding, reprocessing, restructuring
        │   ├── __init__.py
        │   └── application/                          # regrid.py, reprocess.py, restructure.py
        │
        ├── border_blocks/                            # Border surveillance grid scans
        │   ├── __init__.py
        │   ├── api/                                  # borders.py, policy.py
        │   ├── application/                          # areas.py, planner.py
        │   ├── domain/                               # tiles.py
        │   └── infrastructure/                       # reference.py, store.py
        │
        ├── policy/                                   # Customer RBAC, region ACL, classifications
        │   ├── __init__.py
        │   └── access.json
        │
        └── assistant_tools/                          # Customer domain vocabulary & prompt templates
            ├── __init__.py
            └── vocabulary.py
```

---

### 2.3 `ingestion_service` — Detailed Structure

```text
services/ingestion_service/
│
├── README.md
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── migrations/                                       # Ingestion run ledger tables (SQLite)
├── tests/                                            # Ingestion runner and worker tests
│
└── src/ingestion_service/
    ├── __init__.py
    ├── main.py                                       # Process supervisor & service entry point
    │
    ├── platform/                                     # Configuration & observability
    │   ├── __init__.py
    │   ├── config.py                                 # Environment settings (credentials, paths)
    │   ├── logging.py                                # Structured JSON logs
    │   └── metrics.py                                # Prometheus metrics (fetch_count, failures)
    │
    ├── api/                                          # Control API: /health, /runs, /trigger, /pause
    │   ├── __init__.py
    │   ├── routes.py                                 # API router
    │   └── control.py                                # Trigger runs, view run ledger, pause schedules
    │
    ├── runner/                                       # Scraper runner kit (from Auto_crawler/ucrawl)
    │   ├── __init__.py
    │   ├── scheduler.py                              # Cron and interval job runner
    │   ├── ledger.py                                 # Idempotent execution tracking & state ledger
    │   ├── retries.py                                # Exponential backoff with jitter
    │   ├── dead_letter.py                            # Failed job quarantine & diagnostic store
    │   └── rate_limiter.py                           # Per-source token-bucket rate limiter
    │
    ├── workers/                                      # Isolated scraper processes
    │   ├── __init__.py
    │   ├── planet_ingest.py                          # Planet API scene downloader
    │   ├── sentinel_ingest.py                        # Copernicus / Sentinel Hub downloader
    │   ├── nightlight_ingest.py                      # NASA LAADS DAAC VIIRS DNB granule fetcher
    │   └── osm_sync.py                               # OpenStreetMap diff fetcher & updater
    │
    └── infrastructure/
        ├── __init__.py
        ├── storage/                                  # Staging area writer on shared NAS
        │   ├── __init__.py
        │   └── staging_writer.py                     # Writes raw files with integrity SHA256
        └── delivery/                                 # Typed HTTP clients delivering to GeoInt
            ├── __init__.py
            ├── geoint_imagery_client.py              # Delivers to /internal/v1/ingest/planet
            ├── geoint_nightlight_client.py           # Delivers to /internal/v1/ingest/nightlight
            └── geoint_osm_client.py                  # Delivers to /internal/v1/ingest/osm
```

---

## 3. Detailed File-by-File Migration Mapping Table

Every existing file in the repository maps unambiguously to its target location:

### 3.1 Mapping Existing GeoInt Files

| Existing Path in Codebase | Target Path in New Architecture | Role & Implementation Responsibility |
|---|---|---|
| `geoint/.../modules/geoprocessing/domain/vector_ops.py` | `geoint/.../modules/imagery/domain/vector_ops.py` | Core vector geometry math and algorithms. |
| `geoint/.../modules/geoprocessing/application/conversion.py` | `geoint/.../modules/imagery/application/conversion.py` | Coordinate and format conversions (SHP, GeoJSON, COG). |
| `geoint/.../modules/geoprocessing/application/raster.py` | `geoint/.../modules/imagery/raster_processing/bands.py` | Raster band manipulation and filtering. |
| `geoint/.../modules/geoprocessing/application/vector.py` | `geoint/.../modules/imagery/vector_processing/buffer.py` | Polygon buffering, union, and cleaning. |
| `geoint/.../modules/geoprocessing/application/postgis.py` | `geoint/.../modules/imagery/application/postgis_ops.py` | PostGIS database spatial queries. |
| `geoint/.../modules/geoprocessing/application/whitebox.py` | `geoint/.../modules/imagery/geoprocessing/surface.py` | Surface analysis (slope, hillshade, terrain). |
| `geoint/.../modules/geoprocessing/infrastructure/runtime.py` | `geoint/.../modules/imagery/infrastructure/runtime.py` | GDAL and PROJ runtime environment verification. |
| `geoint/.../modules/geoprocessing/infrastructure/sedona_ops.py` | `geoint/.../modules/imagery/infrastructure/sedona_ops.py` | Distributed spatial processing operations. |
| `geoint/.../modules/geoprocessing/api/*` | `geoint/.../modules/imagery/api/*` | Exposed REST endpoints for geospatial operations. |
| `geoint/.../modules/mosaics/domain/schemas.py` | `geoint/.../modules/imagery/domain/schemas.py` | Mosaic metadata and tile contracts. |
| `geoint/.../modules/mosaics/application/service.py` | `geoint/.../modules/imagery/mosaics/builder.py` | Multi-scene mosaic stitching and pyramid builder. |
| `geoint/.../modules/mosaics/api/routes.py` | `geoint/.../modules/imagery/api/mosaics.py` | Mosaic tile and catalog REST API. |
| `geoint/.../modules/photogrammetry/infrastructure/client.py` | `geoint/.../modules/imagery/stitching/align.py` | Sub-pixel image co-registration and alignment. |
| `geoint/.../modules/photogrammetry/api/routes.py` | `geoint/.../modules/imagery/api/routes.py` | Image alignment REST endpoints. |
| `geoint/.../modules/imagery/infrastructure/cloud_store.py` | `geoint/.../modules/imagery/cloud_store/nas.py` | Storage access with file locking. |
| `geoint/.../modules/imagery/infrastructure/planet_adapter.py` | `geoint/.../modules/imagery/infrastructure/planet_adapter.py` | Planet tile indexer and metadata reader. |
| `geoint/.../modules/imagery/infrastructure/roots.py` | `geoint/.../modules/imagery/infrastructure/roots.py` | Resolves NAS file directory roots. |
| `geoint/.../modules/imagery/domain/aoi_shapes.py` | `geoint/.../modules/imagery/domain/aoi_shapes.py` | Bounding box and AOI geometry models. |
| `geoint/.../modules/imagery/application/bundle.py` | `geoint/.../modules/imagery/bundles/packager.py` | Bundles raster scenes with metadata for download. |
| `geoint/.../modules/imagery/application/clip.py` | `geoint/.../modules/imagery/clipping/raster_clip.py` | Raster array clipping to arbitrary polygon bounds. |
| `geoint/.../modules/change_detection/infrastructure/models/*` | `geoint/.../modules/medium_resolution/change_detection/models/*` | Neural network architectures (MCCA-Net, BiT, TinyCD, etc.). |
| `geoint/.../modules/change_detection/infrastructure/inference.py` | `geoint/.../modules/medium_resolution/change_detection/gpu/runner.py` | CUDA inference executor with FP16 support. |
| `geoint/.../modules/change_detection/application/cloud_detection.py` | `geoint/.../modules/medium_resolution/change_detection/preprocessing/cloud_mask.py` | Cloud and shadow detection filter. |
| `geoint/.../modules/change_detection/application/geo_alignment.py` | `geoint/.../modules/medium_resolution/change_detection/engine/alignment.py` | Temporal pair co-registration. |
| `geoint/.../modules/change_detection/application/postprocessing.py` | `geoint/.../modules/medium_resolution/change_detection/postprocessing/polygonize.py` | Raster difference to vector polygons. |
| `geoint/.../modules/change_detection/application/outputs.py` | `geoint/.../modules/medium_resolution/reports/geojson_export.py` | Formats change outputs into standard FeatureCollections. |
| `geoint/.../modules/change_detection/api/routes.py` | `geoint/.../modules/medium_resolution/api/change_routes.py` | Change detection execution REST API. |
| `geoint/.../modules/flight_detection/infrastructure/engine.py` | `geoint/.../modules/medium_resolution/flight_detection/engine/detector.py` | Airfield aircraft detection coordinator. |
| `geoint/.../modules/flight_detection/infrastructure/backends.py` | `geoint/.../modules/medium_resolution/flight_detection/models/yolo_obb.py` | Oriented Bounding Box aircraft detector backend. |
| `geoint/.../modules/flight_detection/domain/geometry.py` | `geoint/.../modules/medium_resolution/flight_detection/postprocessing/rot_nms.py` | Rotated bounding box geometry and NMS. |
| `geoint/.../modules/flight_detection/application/facade.py` | `geoint/.../modules/medium_resolution/application/flight_service.py` | Aircraft detection use case orchestrator. |
| `geoint/.../modules/alerts/application/service.py` | `geoint/.../modules/medium_resolution/alerts/evaluator.py` | Optical change alert rule evaluation. |
| `geoint/.../modules/trend_analysis/application/service.py` | `geoint/.../modules/medium_resolution/trend_analysis/series.py` | Multi-date observation trend curves. |
| `geoint/.../modules/store/infrastructure/ops_schema.py` | `geoint/.../modules/medium_resolution/store/schema.py` | DDL for core change runs, observations, and mosaics. |
| `geoint/.../modules/assistant/*` | `geoint/.../modules/assistant/*` | Conversational assistant, LLM client, vector search, tools. |
| `geoint/.../capabilities/satellite_query.py` | `geoint/.../capabilities/satellite_query.py` | Headless endpoint for unified SNSF Assistant. |

---

### 3.2 Mapping Existing Fortress Files

| Existing Path in Codebase | Target Path in New Architecture | Role & Implementation Responsibility |
|---|---|---|
| `fortress/.../modules/change_detection/application/analysis.py` | `fortress/.../modules/medium_resolution/scans/place_trigger.py` | Place change scan execution. |
| `fortress/.../modules/change_detection/application/review.py` | `fortress/.../modules/medium_resolution/change_detection/review/` | Analyst human-in-the-loop review workflow. |
| `fortress/.../modules/change_detection/api/review.py` | `fortress/.../modules/medium_resolution/api/review_routes.py` | Review actions REST API (approve, reject, edit). |
| `fortress/.../modules/flight_detection/application/service.py` | `fortress/.../modules/medium_resolution/flight_detection/place_monitoring/` | Monitors aircraft changes on customer airfields. |
| `fortress/.../modules/flight_detection/domain/rules.py` | `fortress/.../modules/medium_resolution/flight_detection/rules/` | Alert threshold rules for customer airfields. |
| `fortress/.../modules/flight_detection/infrastructure/store.py` | `fortress/.../modules/medium_resolution/flight_detection/results/` | Customer airfield detection persistence. |
| `fortress/.../modules/osm/application/service.py` | `fortress/.../modules/osm/application/service.py` | Customer watched place OSM change tracking. |
| `fortress/.../modules/osm/domain/rules.py` | `fortress/.../modules/osm/domain/rules.py` | Rules for alerts near monitored borders. |
| `fortress/.../modules/osm/api/routes.py` | `fortress/.../modules/osm/api/routes.py` | Customer OSM change review REST API. |
| `fortress/.../modules/nightlight/*` | `fortress/.../modules/nightlight/*` | Customer place radiance tracking & blackout alerts. |
| `fortress/.../modules/mosaics/infrastructure/catalog.py` | `fortress/.../modules/imagery/mosaics/catalog.py` | Customer place mosaic collection catalog. |
| `fortress/.../modules/mosaics/application/backend.py` | `fortress/.../modules/imagery/mosaics/backend.py` | Implements MosaicBackend port for customer places. |
| `fortress/.../modules/daily_scan/*` | `fortress/.../modules/daily_scan/*` | Scheduled scans across customer places. |
| `fortress/.../modules/places/*` | `fortress/.../modules/places/*` | Customer place management & polygon imports. |
| `fortress/.../modules/uploads/*` | `fortress/.../modules/uploads/*` | Analyst ad-hoc image uploads & compare. |
| `fortress/.../modules/retention/*` | `fortress/.../modules/retention/*` | Scratch file retention & NAS purge. |
| `fortress/.../modules/maintenance/*` | `fortress/.../modules/maintenance/*` | Regridding & reprocessing utilities. |
| `fortress/.../modules/border_blocks/*` | `fortress/.../modules/border_blocks/*` | Border surveillance grid scans. |
| `fortress/.../modules/alerts/application/projection.py` | `fortress/.../modules/medium_resolution/change_detection/alerts/` | Project customer alert feeds. |
| `fortress/.../assistant/vocabulary.py` | `fortress/.../modules/assistant_tools/vocabulary.py` | Customer region terms & acronyms for the LLM. |

---

## 4. End-to-End Processing & Review Sequence

```mermaid
sequenceDiagram
    autonumber
    participant EXT as External Feed<br/>(Planet/NASA/OSM)
    participant ING as ingestion_service<br/>(Runner Container)
    participant NAS as Shared NAS<br/>(Staging & Products)
    participant WEB as geoint / web API<br/>(/internal/v1/ingest/*)
    participant WORKER as geoint / worker<br/>(GPU & Batch Engine)
    participant IMG as geoint / imagery<br/>(Shared GIS Foundation)
    participant MR as geoint / medium_resolution<br/>(Domain Engine)
    participant FORT as fortress / medium_resolution<br/>(Customer Review)
    participant UI as Analyst UI Cockpit<br/>(Frontend)

    Note over EXT,ING: 1. Ingestion Phase
    ING->>EXT: Poll & Download Raw Scenes / Granules / Diffs
    ING->>NAS: Write Raw Files into Staging Root
    ING->>WEB: POST /internal/v1/ingest/{source} (Scene Metadata & Staging Path)
    WEB->>MR: Register Ingested Scene in Catalog
    
    Note over MR,WORKER: 2. Heavy GIS & Inference Phase
    WORKER->>MR: Pick Up Scheduled Scan Job
    MR->>IMG: Request AOI Processing (Clip to Bounds, Reproject to UTM, Normalize)
    IMG->>NAS: Read Staged GeoTIFFs
    IMG->>IMG: Apply Geodesic Mask & Bilinear Resampling
    IMG-->>MR: Return Preprocessed Multi-Band Numpy Arrays
    
    MR->>WORKER: Dispatch Inference to GPU Queue
    WORKER->>WORKER: Execute MCCA-Net / YOLO-OBB Inference (CUDA FP16)
    WORKER-->>MR: Return Raw Prediction Tensors
    
    MR->>IMG: Request Polygonization & Geometry Cleaning
    IMG->>IMG: Morphological Filtering, Vector Polygonization, Douglas-Peucker Smoothing
    IMG-->>MR: Return Valid GeoJSON FeatureCollection
    
    MR->>MR: Save Change Polygons & Update Time-Series Trends
    
    Note over MR,FORT: 3. Customer Rule & Review Phase
    MR->>FORT: Notify Intersection with Watched Places (via SDK Port)
    FORT->>FORT: Evaluate Customer Threshold Rules (>3000m² change)
    FORT->>FORT: Insert into fortress_monitoring Review Queue
    
    Note over FORT,UI: 4. Analyst Verification
    UI->>FORT: GET /fortress/medium-res/review/pending
    FORT-->>UI: Return Change Polygons & Bitemporal Chips
    UI->>FORT: POST /fortress/medium-res/review/{id}/action (Approve Change)
    FORT->>FORT: Mark Change Confirmed & Dispatch Alert to Customer Channel
```

---

## 5. Database Schema Specification (PostGIS Target)

```
Database: geoint_db (PostgreSQL 16 + PostGIS 3.4)
│
├── schema: geoint_platform
│   ├── users                           # User accounts, hashed credentials, SSO subject ID
│   ├── roles                           # System roles (viewer, analyst, admin, superadmin)
│   ├── user_roles                      # User-to-role mappings
│   ├── spatial_scopes                  # Bounding box / geometry access grants per user
│   └── audit_logs                      # Immutable audit trail with cryptographic hashes
│
├── schema: geoint_imagery
│   ├── sensors                         # Sensor profiles (PlanetScope, Sentinel-2, Landsat)
│   ├── scene_catalog                   # Index of all available satellite scenes
│   │   # (id, sensor_id, acquisition_date, cloud_cover, footprint GEOMETRY(Polygon, 4326), file_path)
│   ├── mosaics                         # Rendered mosaic pyramids
│   └── spatial_indexes                 # R-Tree and H3 spatial index mapping tables
│
├── schema: geoint_medium_res
│   ├── change_runs                     # Execution records of change detection runs
│   ├── change_polygons                 # Extracted difference polygons
│   │   # (id, run_id, confidence, area_m2, geom GEOMETRY(Polygon, 4326), change_type)
│   ├── flight_detections               # Aircraft detected on satellite imagery
│   │   # (id, scene_id, airfield_id, class_name, confidence, obb_geom GEOMETRY(Polygon, 4326), heading)
│   └── observation_trends              # Aggregated time-series trend metrics
│
├── schema: geoint_nightlight
│   ├── viirs_granules                  # Downloaded NASA VIIRS DNB granules
│   ├── radiance_series                 # Time-series radiance metrics per zonal boundary
│   └── blackout_anomalies              # Detected power blackout polygons and severity
│
├── schema: geoint_osm
│   ├── osm_sync_ledger                 # Applied OSC diff version log
│   ├── feature_changes                 # Detected road and building modifications
│   │   # (id, osm_id, feature_type, change_action, old_geom, new_geom, tags JSONB)
│   └── corridor_events                 # Changes occurring within strategic border corridors
│
├── schema: geoint_assistant
│   ├── chat_sessions                   # Active conversational sessions
│   ├── chat_messages                   # Message histories with prompt and completion tokens
│   ├── tool_invocations                # Tool execution logs and structured evidence citations
│   └── semantic_embeddings             # Vector embeddings for spatial entities (pgvector)
│
└── schema: fortress_monitoring
    ├── places                          # Customer places of interest (AOIs)
    │   # (id, name, place_type, geom GEOMETRY(Polygon, 4326), owner_id, priority)
    ├── place_monitoring_rules          # Per-place detection sensitivity and alerting thresholds
    ├── review_tasks                    # Analyst human-in-the-loop review queue
    │   # (id, place_id, feature_ref, status [pending/approved/rejected], analyst_id, notes)
    ├── customer_alerts                 # Generated alerts dispatched to customer webhooks/UI
    └── scan_schedules                  # Daily/weekly scheduled scan triggers
```

---

## 6. Shared Storage Architecture (NAS Volume Conventions)

All nodes mount the shared high-throughput NAS at `$GEOINT_NAS_ROOT` (`/data/nas/geoint`):

```text
$GEOINT_NAS_ROOT/
│
├── staging/                                          # Read-Write by ingestion_service
│   ├── planet/                                       # Raw Planet scenes (.tar.gz / GeoTIFF)
│   ├── sentinel/                                     # Raw Sentinel-2 SAFE / JP2 archives
│   ├── viirs/                                        # Raw NASA Black Marble HDF5/GeoTIFF
│   └── osm_diffs/                                    # Raw daily .osc.gz diff streams
│
├── products/                                         # Read-Write by geoint/modules/imagery
│   ├── mosaics/                                      # Synthesized mosaic tile hierarchies
│   │   └── {region_id}/{date_key}/                   # Multi-resolution COGs (Cloud Optimized GeoTIFF)
│   ├── basemaps/                                     # Vector tile archives (.pmtiles)
│   └── rasters/                                      # Calibrated surface reflectance GeoTIFFs
│
├── runs/                                             # Read-Write by geoint domain modules (worker)
│   ├── change_detection/                             # Bitemporal difference chips and debug masks
│   │   └── {run_id}/                                 # (t1.tif, t2.tif, diff_mask.tif, vectors.geojson)
│   ├── flight_detection/                             # Aircraft airfield chips
│   │   └── {detection_id}/                           # (airfield_crop.png, detection_meta.json)
│   └── nightlight/                                   # Calibrated DNB radiance GeoTIFFs
│
└── customer/                                         # Read-Write by fortress
    ├── places/                                       # Uploaded customer boundary shapefiles/KML
    ├── uploads/                                      # Analyst manual image uploads
    └── exports/                                      # Customer generated PDF briefs & ZIP dossiers
```

---

## 7. Concrete API Routes & SDK Boundaries

### 7.1 Internal Ingest API (Invoked by `ingestion_service`)
- `POST /internal/v1/ingest/planet`: Submits downloaded Planet scene metadata and staging file paths.
- `POST /internal/v1/ingest/nightlight`: Submits raw VIIRS granule metadata and file paths.
- `POST /internal/v1/ingest/osm`: Submits applied OSC diff summaries and modified bounding boxes.

### 7.2 Headless Capability API (Invoked by Unified SNSF Assistant)
- `POST /internal/v1/capabilities/satellite-query`:
  ```json
  // Request
  {
    "bbox": [74.5, 31.2, 75.2, 31.9],
    "time_range": {"start": "2026-10-01", "end": "2026-11-20"},
    "domain": "all" // "change" | "flight" | "nightlight" | "osm" | "all"
  }
  // Response
  {
    "evidence_card": {
      "observation_count": 14,
      "changes_detected": true,
      "change_polygons_count": 3,
      "total_area_changed_m2": 14200.5,
      "aircraft_detected": 4,
      "nightlight_anomaly": "none",
      "osm_infrastructure_updates": 1,
      "confidence_score": 0.94,
      "imagery_sources": ["PlanetScope 3m", "Sentinel-2 10m"],
      "last_observed_at": "2026-11-19T08:30:00Z"
    }
  }
  ```

### 7.3 `geoint.sdk` Python Facade (The ONLY Allowed Import for `fortress`)
```python
# geoint/src/geoint/sdk/core.py

class GeoIntSDK:
    @staticmethod
    def get_imagery_foundation() -> ImageryFoundationProtocol:
        """Access shared GIS math, clipping, reprojection, and mosaic generation."""
        ...

    @staticmethod
    def get_medium_res_engine() -> MediumResolutionProtocol:
        """Access optical change detection, flight detection, and observation curves."""
        ...

    @staticmethod
    def get_nightlight_engine() -> NightlightProtocol:
        """Access VIIRS radiance calculations, zonal stats, and blackout anomalies."""
        ...

    @staticmethod
    def get_osm_engine() -> OSMEngineProtocol:
        """Access OSM diff history, tactical feature changes, and vector basemaps."""
        ...

    @staticmethod
    def get_assistant_service() -> AssistantProtocol:
        """Access conversational geospatial assistant and semantic tool execution."""
        ...
```

---

## 8. Implementation & Migration Roadmap

| Phase | Milestone | Actions | Exit Gate / Test Verification |
|---|---|---|---|
| **Phase 0** | **Architectural Sign-off** | Align team on target structure; verify dev baseline (:8196). | Baseline: 1,222 tests green (560 geoint, 376 fortress, 13 ingest, 273 UI). |
| **Phase 1** | **Consolidate `imagery/` Foundation** | Move `geoprocessing`, `mosaics`, and `photogrammetry` into `imagery/`. Organize into 15 explicit sub-packages. Add backward-compatible shims in old paths. | All GIS, raster, and clipping unit tests pass. 0 regressions. |
| **Phase 2** | **Consolidate `medium_resolution/`** | Group `change_detection` and `flight_detection` as sub-engines under `medium_resolution/`. Integrate optical scans, store, trends, and alerts. | Change detection and flight detection test suites pass with identical scores. |
| **Phase 3** | **Formalize `nightlight/` & `osm/`** | Expand `nightlight/` (VIIRS calibration, blackout detection) and `osm/` (OSC parser, diff change extractor) into full domain engines. | Standalone domain verification suites pass cleanly. |
| **Phase 4** | **Mirror Fortress Structure** | Align `fortress/modules/{imagery, medium_resolution, nightlight, osm}` to mirror GeoInt. Keep customer operations intact. | All 376 Fortress tests pass. `test_import_boundaries.py` 100% clean. |
| **Phase 5** | **Decouple Ingestion Service** | Implement typed HTTP delivery clients in `ingestion_service` and corresponding `/internal/v1/ingest/*` endpoints in GeoInt web API. | Ingest tests pass; zero direct database connections from ingestion container. |
| **Phase 6** | **Three Containers & PostGIS Migration** | Transition storage to PostGIS multi-schema layout. Launch separate `web`, `worker`, and `ingest` containers. | 200-user concurrency benchmark passes with 0 deadlocks. |
| **Phase 7** | **Final Verification & Production Parity** | End-to-end browser check across all customer cockpits on port :8196. Rehearse production deployment. | Dev stack: 0 5xx responses, 0 preflight errors, 100% feature verification. |


---

## 9. Execution status (2026-11-24)

Backup before the work: git tag `pre-restructure-20261124-2145`. Moves were done by an exact old-to-new module map (`git mv` plus an AST-aware rewrite of every import, string, Dockerfile line, route baseline and doc); no compatibility shims were left behind (the old paths do not exist any more), because a shim keeps the old folders alive and the point of this work is the folder structure.

| Phase | State | What was done |
|---|---|---|
| 1 Consolidate `imagery/` | **done** | `geoprocessing` (api, conversion, raster -> `raster_processing/bands`, vector -> `vector_processing/buffer`, whitebox -> `geoprocessing/surface`, postgis -> `application/postgis_ops`, runtime, sedona), `mosaics` (-> `mosaics/builder`, `api/mosaics`, `domain/schemas`), `photogrammetry` (-> `stitching/align`, `api/alignment`), `cloud_store/nas`, `bundles/packager`, `clipping/raster_clip`, and the DuckDB ingest (`application/duckdb_ingest`, `api/duckdb_ingest`) all live under `modules/imagery/` |
| 2 Consolidate `medium_resolution/` | **done** | `change_detection` split into `models/`, `gpu/{runner,client}`, `preprocessing/cloud_mask`, `engine/alignment`, `postprocessing/polygonize`; `flight_detection` into `engine/detector`, `models/yolo_obb`, `postprocessing/rot_nms`; `alerts/{evaluator,subscribers}`, `trend_analysis/series`, `store/schema` (the operations DDL), `reports/geojson_export`, `api/{change,alert,trend}_routes`, `application/flight_service` |
| 3 `nightlight/` and `osm/` | **structure only** | folders from the plan exist as documented skeletons; the engines already built (night light: zonal stats, spikes, clip, RGB, maritime) keep their current layout inside `nightlight/application`. OSC parser / diff extractor are not written |
| 4 Mirror Fortress | **done** | `access` -> `platform` (policy, regions), `assistant` -> `modules/assistant_tools`, `mosaics` -> `modules/imagery/mosaics/{catalog,backend}`, alerts projection -> `medium_resolution/change_detection/alerts`, change review -> `change_detection/review/{workflow,analysis_review}`, place change scan -> `scans/{place_trigger,place_area}`, aircraft -> `flight_detection/{place_monitoring,rules,results}` and `api/{flight_routes,flight_policy,review_routes}` |
| 5 Decouple ingestion | already true | the ingestion container delivers only over HTTP and never opens the database |
| 6 Three containers + PostGIS | **not started** | waits for the store decision |
| 7 Final verification | pending | browser check on dev needs the dev login |

Deliberate deviations from the plan, and why:
* `photogrammetry/api/routes.py` lives in `imagery/api/alignment.py` (not merged into `routes.py`, which is the geoprocessing router aggregate): two routers cannot share one file without merging unrelated endpoints.
* The geoint `alerts` engine and the operations DDL sit under `medium_resolution/` as the plan says, although night light and OSM use them too. They reach them through `geoint.sdk.core.*`; moving the shared engine to `platform/` is a follow-up if you want it.
* The DuckDB ingest (`/duckdb-ingest`) is not in the plan; it is a GIS data-loading tool, so it went under `imagery/`.
* Packages with no code yet were created as documented skeletons (their `__init__` says so); nothing imports them.
