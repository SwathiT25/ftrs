# GeoInt backend API handoff

This document is the integration contract for the GeoInt backend. It is written
for a developer building or replacing the frontend. It describes the browser
routes, request formats, response shapes, asynchronous jobs, binary downloads,
optional capabilities, and the rules for handling failures.

The backend is a single FastAPI application. It owns the database, NAS access,
GPU change detection, server-side GIS processing, alert scanning, and the RAG
assistant. The frontend owns presentation, map rendering, client-side state,
and browser-only GIS operations. A browser must never read the backend's
filesystem, NAS mounts, DuckDB files, model weights, or internal service ports.

The live machine-readable contract is always authoritative for field additions:

- `GET /sidecar/openapi.json` through the deployed frontend.
- `GET /sidecar/docs` for Swagger UI.
- The backend source under `src/geoint/` for behavior that
  cannot be represented completely in OpenAPI, such as pass-through multipart
  requests and binary downloads.

## 1. How the frontend connects

### Production/Docker browser routes

The frontend is served by Nginx on the public origin. Use relative, same-origin
URLs so the browser never needs to know the backend container name or port.

| Browser base | Nginx forwards to | Use it for |
| --- | --- | --- |
| `/sidecar` | Backend root (`:8765`) | Mosaics, ingestion, change detection, GIS processing, ML, Whitebox, SQL, PostGIS, stitching, OpenAPI |
| `/rag` | Backend mounted RAG app (`:8765/rag`) | Chatbot JSON and SSE streaming |
| `/trend` | Backend `/trend` | Trend locations, time-series analysis, changepoints |
| `/alerts` | Backend `/alerts` | Alert list, unread badge, alert exports, read state, scan/configuration |
| `/osm-tiles`, `/geocode` | Optional configured OSM Live Server proxy | Hosted/self-hosted OSM tiles and geocoding, only when enabled |

Examples:

```ts
const health = await fetch("/sidecar/health");
const locations = await fetch("/sidecar/mosaics/locations");
const trendLocations = await fetch("/trend/locations");
const alerts = await fetch("/alerts/list?limit=50");
const chatbot = await fetch("/rag/api/v1/query", {
  method: "POST",
  headers: { "content-type": "application/json" },
  body: JSON.stringify({ query: "What changed in Chennai?", mode: "hybrid" }),
});
```

Do not call these from browser code in Docker:

- `http://backend:8765`
- `http://127.0.0.1:8765`
- `http://127.0.0.1:8000`
- `http://host.docker.internal:*`
- `/mnt/*`, `/app/*`, `/data/*`, NAS paths, DuckDB paths, or model paths

Those names are meaningful only inside the deployment network or backend
container.

### Direct backend and desktop development

When running FastAPI directly, the backend origin is commonly
`http://127.0.0.1:8765`. In that mode the path does not include `/sidecar`:

```text
http://127.0.0.1:8765/mosaics/locations
http://127.0.0.1:8765/trend/locations
http://127.0.0.1:8765/rag/api/v1/query
```

The existing TypeScript processing client automatically chooses the direct
sidecar during Tauri/Vite development and `/sidecar` when served by Docker.
A new frontend should use the same rule or configure `VITE_SIDECAR_URL`.

### Authentication

The Docker deployment normally uses the same-origin Nginx boundary and has no
browser-visible sidecar token. A desktop sidecar may enable a per-launch token.
When a token is supplied by the desktop launcher, send one of:

```http
X-GeoInt-Token: <token>
```

or:

```http
Authorization: Bearer <token>
```

The token is never sent to OSM, the LLM, GitHub, or any other external service.
Health, OpenAPI, Swagger, and Redoc paths are exempt from sidecar-token
validation. Do not put a token in a URL query string or local project file.

## 2. Request and response conventions

### Headers

Use these headers for JSON requests:

```http
Accept: application/json
Content-Type: application/json
```

For `multipart/form-data`, use `FormData` and do **not** set
`Content-Type` manually; the browser must add the boundary.

```ts
const form = new FormData();
form.append("file", file);
await fetch("/sidecar/conversion/quick-add", {
  method: "POST",
  body: form,
});
```

### JSON errors

FastAPI validation errors are normally `422`:

```json
{
  "detail": [
    {
      "loc": ["body", "location_id"],
      "msg": "Field required",
      "type": "missing"
    }
  ]
}
```

Application errors normally use:

```json
{ "detail": "Human-readable error message" }
```

A reusable frontend error reader:

```ts
export async function readApiError(response: Response): Promise<string> {
  const body = await response.json().catch(() => null);
  if (typeof body?.detail === "string") return body.detail;
  if (Array.isArray(body?.detail)) {
    return body.detail.map((item: { msg?: string }) => item.msg ?? "Invalid request").join("; ");
  }
  if (typeof body?.error === "string") return body.error;
  return `${response.status} ${response.statusText || "Backend request failed"}`;
}

export async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) throw new Error(await readApiError(response));
  return response.json() as Promise<T>;
}
```

### Status meanings

| Status | Frontend meaning |
| --- | --- |
| `200`/`201` | Operation or status request succeeded |
| `400` | User input, parameter, SQL, path, or operation is invalid |
| `401` | Missing/invalid desktop sidecar token |
| `404` | Location, job, output, tool, alert, or resource does not exist |
| `409` | Resource exists but is not ready for the requested action; for example, a job has not succeeded |
| `413` | Upload, feature count, table size, or input is too large |
| `422` | FastAPI request validation failed; fix the payload |
| `500` | Unexpected backend failure; show retry/report action |
| `501` | Explicitly unimplemented legacy endpoint; do not retry automatically |
| `502` | Configured upstream service failed, such as LLM, NodeODM, change detection, or SAMGeo |
| `503` | Optional runtime, NAS mount, database, GPU service, or external dependency is unavailable |

A `200` status endpoint only means the capability is configured or reachable at
that moment. Always handle failure from the operation itself.

### Dates, numbers, and files

- Dates are ISO strings: `YYYY-MM-DD` unless the endpoint explicitly returns a
  timestamp in `created_at`.
- Coordinates are longitude/latitude in GeoJSON order where GeoJSON is used.
- Change-detection polygons and editable vector responses are WGS84/EPSG:4326.
- Area fields ending in `_sq_m` are square metres; fields ending in `_sq_km`
  are square kilometres; percentage fields are `0..100`, not `0..1`.
- Binary endpoints return their actual media type. Use `response.blob()` or a
  download stream, not `response.json()`.
- Backend-local paths are informational and must not be displayed as browser
  links. Use the documented download endpoint for generated files.

## 3. Recommended frontend startup sequence

Run these calls once when the application shell starts, then refresh them when a
user opens the relevant feature:

```text
GET /sidecar/health
GET /sidecar/mosaics/status
GET /sidecar/changedetect/status
GET /sidecar/changedetect/models
GET /sidecar/conversion/status
GET /sidecar/conversion/formats
GET /sidecar/raster/status
GET /sidecar/vector/status
GET /sidecar/sql/status
GET /sidecar/postgis/status
GET /sidecar/whitebox/status
GET /sidecar/ml/status
GET /sidecar/stitching/status
GET /trend/status
GET /rag/api/v1/health
GET /alerts/unread-count
```

Optional capabilities should be represented as disabled/unavailable features,
not as a global application failure. The initial map can still work when, for
example, PostGIS, Whitebox, NodeODM, SAMGeo, or the LLM is unavailable.

## 4. Health, discovery, and legacy routes

### Health and OpenAPI

| Method | Browser route | Response |
| --- | --- | --- |
| `GET` | `/healthz` | Nginx liveness text: `ok` |
| `GET` | `/sidecar/health` | `{ "status": "ok" }` |
| `GET` | `/sidecar/api/v1/health` | Versioned health alias |
| `GET` | `/sidecar/openapi.json` | OpenAPI JSON |
| `GET` | `/sidecar/docs` | Swagger UI HTML |
| `GET` | `/sidecar/redoc` | ReDoc HTML |
| `GET` | `/rag/api/v1/health` | `{ "status": "ok" }` |
| `GET` | `/rag/health` | RAG compatibility alias |

The Nginx `/healthz` endpoint is not the FastAPI health endpoint and returns
plain text. Use `/sidecar/health` when checking the backend itself.

### Legacy algorithm endpoints

| Method | Route | Behavior |
| --- | --- | --- |
| `GET` | `/sidecar/algorithms` | Returns the legacy algorithm list |
| `POST` | `/sidecar/run` | Returns `501`; not implemented, do not use for new UI code |
| `POST` | `/sidecar/shutdown` | Requests process shutdown; internal/admin only, never expose as a user button |

`POST /sidecar/run` accepts:

```json
{
  "algorithm_id": "buffer",
  "parameters": {}
}
```

The actual GIS APIs below are the supported replacement.

## 5. Mosaic catalog and imagery API

Mosaic endpoints read the server-side DuckDB catalog and NAS-backed imagery.
The browser uses IDs and metadata; it never submits a NAS path for these calls.

| Method | Browser route | Query/path | Response |
| --- | --- | --- | --- |
| `GET` | `/sidecar/mosaics/status` | — | Availability, DB/mount/raster status |
| `GET` | `/sidecar/mosaics/locations` | — | `{ locations: MosaicLocation[] }` |
| `GET` | `/sidecar/mosaics/dates` | `location_id` required integer | `{ location_id, mosaics: MosaicDate[] }` |
| `GET` | `/sidecar/mosaics/sizes` | `location_id` required integer | `{ location_id, sizes: MosaicSize[] }` |
| `GET` | `/sidecar/mosaics/bbox/{mosaic_id}` | Path integer | `{ mosaic_id, west, south, east, north }` |
| `GET` | `/sidecar/mosaics/cog/{mosaic_id}` | Path integer | Binary `image/tiff` COG |

#### Location response

```json
{
  "locations": [
    {
      "location_id": 12,
      "location_name": "Chennai",
      "center_lat": 13.0827,
      "center_lon": 80.2707,
      "radius_m": 5000,
      "mosaic_count": 8
    }
  ]
}
```

An empty `locations` array is valid when the database is present but no mosaic
rows have been ingested. A `503` means the database or source is not configured.

#### Dates response

```json
{
  "location_id": 12,
  "mosaics": [
    {
      "mosaic_id": 101,
      "mosaic_no": 1,
      "acquisition_date": "2026-01-30"
    }
  ]
}
```

Use `mosaic_id` for change detection. Use `acquisition_date` for display and
trend filters. Do not derive a server path from `mosaic_id` in frontend code.

#### Sizes response

```json
{
  "location_id": 12,
  "sizes": [
    {
      "width": 4096,
      "height": 4096,
      "label": "4096x4096",
      "count": 3,
      "mosaic_ids": [101, 102, 103]
    }
  ]
}
```

#### COG and bounding box

```ts
const bbox = await fetchJson<{
  mosaic_id: number;
  west: number;
  south: number;
  east: number;
  north: number;
}>(`/sidecar/mosaics/bbox/${mosaicId}`);

const tiff = await fetch(`/sidecar/mosaics/cog/${mosaicId}`);
if (!tiff.ok) throw new Error(await readApiError(tiff));
const blob = await tiff.blob();
```

`/cog/{mosaic_id}` may create/cache a COG on the server before returning it and
can therefore take longer than metadata calls.

## 6. Change detection API

The sidecar is a safe proxy in front of the configured GPU change-detection
server. The GPU server is not a browser endpoint.

Supported model names are returned by `GET /sidecar/changedetect/models` and
commonly include `snunet`, `siamese_resnet`, and `bit`. Do not hardcode a model
without checking the response.

| Method | Browser route | Purpose |
| --- | --- | --- |
| `GET` | `/sidecar/changedetect/status` | GPU service availability/device/model status |
| `GET` | `/sidecar/changedetect/models` | Upstream model catalogue, passed through |
| `POST` | `/sidecar/changedetect/predict/{model_name}` | Compare two uploaded images |
| `POST` | `/sidecar/changedetect/predict_paths/{model_name}` | Compare two catalogued mosaics by IDs |

### Status

Typical response when ready:

```json
{
  "available": true,
  "message": "Change detection backend is ready.",
  "url": "http://127.0.0.1:8000",
  "device": "cuda",
  "gpu": "NVIDIA ...",
  "models_loaded": ["snunet", "siamese_resnet", "bit"]
}
```

The URL is redacted if it contains credentials. If unavailable, the endpoint
still returns `200` with `available: false`; prediction calls return `503`.

### Compare catalogued mosaics

Use this for the Mosaic Timeline. Only IDs cross the browser boundary; the
backend resolves the actual imagery paths and sends them to the GPU service.

```http
POST /sidecar/changedetect/predict_paths/siamese_resnet
Content-Type: application/json
```

```json
{
  "pre_mosaic_id": 101,
  "post_mosaic_id": 108,
  "threshold": 0.5,
  "img_size": 1024,
  "window_overlap": 16
}
```

Fields:

| Field | Required | Meaning |
| --- | --- | --- |
| `pre_mosaic_id` | yes | Earlier catalog mosaic ID |
| `post_mosaic_id` | yes | Later catalog mosaic ID |
| `threshold` | no | `0..1`, default `0.5` |
| `img_size` | no | Positive model working size; `null` lets the service decide |
| `window_overlap` | no | Non-negative sliding-window overlap, default `16` |

Identical requests are cached in the backend for the configured TTL, normally
600 seconds. The first request may take a long time. The response is the GPU
service's JSON, normally containing fields like:

```json
{
  "status": "success",
  "model": "siamese_resnet",
  "pre_date": "2026-01-30",
  "post_date": "2026-05-27",
  "changed_area_pct": 4.2,
  "area_changed": 42000.0,
  "total_area": 1000000.0,
  "polygon_count": 12,
  "pre_base64": "...",
  "post_base64": "...",
  "mask_base64": "...",
  "overlay_base64": "...",
  "heatmap_base64": "...",
  "geojson": { "type": "FeatureCollection", "features": [] },
  "file_id": "Chennai_2026-01-30_2026-05-27_siamese_resnet"
}
```

The upstream service may omit optional fields. Treat base64 images and
`geojson` as optional and use `file_id` to retrieve persistent outputs.

### Compare two browser-uploaded images

```ts
const form = new FormData();
form.append("pre", beforeFile, beforeFile.name);
form.append("post", afterFile, afterFile.name);
form.append("threshold", "0.5");
form.append("img_size", "1024");
form.append("window_overlap", "16");

const response = await fetch(
  `/sidecar/changedetect/predict/${encodeURIComponent(modelName)}`,
  { method: "POST", body: form },
);
```

The `pre` and `post` fields are required by the upstream service. Optional
multipart tuning fields are forwarded without the sidecar re-encoding them.
The sidecar streams the request and response so large imagery is not copied into
one giant in-memory buffer.

### Persisted output files

A successful RAG/live run may return `change_detection.file_id`. Use that ID,
not a path from the response, to render/download outputs:

| Method | Browser route | Result |
| --- | --- | --- |
| `GET` | `/sidecar/assistant/cd-outputs/{file_id}` | Boolean manifest of available kinds |
| `GET` | `/sidecar/assistant/cd-outputs/{file_id}/{kind}` | One binary/text/GeoJSON output |
| `GET` | `/sidecar/assistant/cd-outputs/{file_id}/zip` | ZIP of all available outputs |

Allowed `kind` values:

```text
past_png, past_pgw,
present_png, present_pgw,
mask_png, overlay_png, heatmap_png,
mask_pgw, mask_prj,
cloud_mask_before, cloud_mask_after, cloud_mask_union,
geojson, cloud_geojson
```

Manifest example:

```json
{
  "past_png": true,
  "past_pgw": true,
  "present_png": true,
  "present_pgw": true,
  "mask_png": true,
  "overlay_png": true,
  "heatmap_png": false,
  "mask_pgw": true,
  "mask_prj": true,
  "cloud_mask_before": false,
  "cloud_mask_after": false,
  "cloud_mask_union": false,
  "geojson": true
}
```

The manifest can be partial or all false; that is normal for an incomplete run
or an older run without cloud/GeoJSON output. A file endpoint returns `404` for
an unavailable kind. The file endpoint media types are PNG, `text/plain`, or
`application/geo+json` as appropriate.

The ZIP endpoint accepts the structured location/date query parameters used by
the Assistant for compatibility with existing links:

```text
/sidecar/assistant/cd-outputs/{file_id}/zip
  ?location_name=Chennai
  &pre_date=2026-01-30
  &post_date=2026-05-27
```

Those values determine the portable archive name. Every export uses this
canonical layout (including review links, alert exports, and email
attachments):

```text
<location>_<before-date>_<after-date>/
├── images/<id>_{before,after}.{png,pgw}
├── change/<id>_{overlay.png,change.geojson,change.shp,change.shx,change.dbf,change.prj,change.cpg}
└── cloud/
    ├── before/<id>_cloud_before.{png,geojson,shp,shx,dbf,prj,cpg}
    ├── after/<id>_cloud_after.{png,geojson,shp,shx,dbf,prj,cpg}
    └── union/<id>_cloud_union.{png,geojson,shp,shx,dbf,prj,cpg}
```

Internal masks, heatmaps, TIFF/COG intermediates, model-specific names, and
source-mosaic duplicates are not included in exports.

## 7. Chatbot/RAG API

The assistant is a backend feature available from every frontend page. It is
not tied to the map page or Trend Analysis. The global assistant UI should use
`/rag`, not call the LLM or Yukta directly.

### JSON query

Preferred endpoint:

```http
POST /rag/api/v1/query
Content-Type: application/json
```

Compatibility aliases:

```text
POST /rag/query
POST /rag/chat
```

Request:

```json
{
  "query": "How much area changed in Chennai during the last six months?",
  "mode": "hybrid"
}
```

`query` is required and must not be empty. `mode` is:

- `change_detection`: live change-detection and stored analytics flows only.
- `hybrid`: also supports greetings, definitions, explanations, and unit
  conversions when no region/time data lookup is required.

Response:

```json
{
  "success": true,
  "flow": "live",
  "summary": "Readable answer for the user.",
  "summary_deterministic": "Stable code-generated analytical answer.",
  "intent": { "name": "change_detection" },
  "rows": null,
  "sql": null,
  "change_detection": {
    "location_name": "Chennai",
    "center_lat": 13.0827,
    "center_lon": 80.2707,
    "total_region_area_sq_km": 100.0,
    "pre_date": "2026-01-30",
    "post_date": "2026-05-27",
    "comparison_period": "2026-01-30 to 2026-05-27",
    "analysis_duration": "12.4 seconds",
    "area_changed_sq_km": 4.2,
    "area_changed_sq_m": 4200000.0,
    "change_percentage": 4.2,
    "image_total_pixels": 1048576,
    "changed_pixels": 44040,
    "feature_count": 12,
    "significant_feature_count": 8,
    "valid_pixels": 1000000,
    "valid_area_sq_km": 98.5,
    "cloud_excluded_pixels": 48576,
    "cloud_excluded_area_sq_km": 1.5,
    "cloud_before_pixels": 12000,
    "cloud_before_area_sq_km": 0.4,
    "cloud_before_percentage": 0.4,
    "cloud_after_pixels": 36576,
    "cloud_after_area_sq_km": 1.1,
    "cloud_after_percentage": 1.1,
    "cloud_scenario": "after_only",
    "cloud_data_quality": "good",
    "images": {
      "mask": null,
      "overlay": null,
      "heatmap": null,
      "pgw": null,
      "prj": null
    },
    "file_id": "Chennai_2026-01-30_2026-05-27_siamese_resnet"
  },
  "error": null
}
```

`flow` is normally `live`, `analytics`, `general`, `greeting`, or `unknown`.
`change_detection` is normally present only for `live`. `rows` and `sql` are
normally used by `analytics`. The LLM-readable `summary` can change wording;
use numeric fields and `summary_deterministic` for charts, cards, comparisons,
and tests. Never parse numbers out of `summary`.

When `success` is false or `error` is present, render the error and preserve the
query so the user can retry. Upstream dispatcher failures normally become
`502`; unexpected failures become `500`.

### Server-Sent Events query

Preferred endpoint:

```text
GET /rag/api/v1/query/stream?query=<url-encoded>&mode=hybrid
```

Compatibility alias:

```text
GET /rag/query/stream?query=<url-encoded>&mode=hybrid
```

The response is `text/event-stream`, not a JSON array. Nginx buffering is
already disabled for `/rag/`. Handle these events:

```text
event: progress
data: {"message":"Resolving location..."}

event: progress
data: {"message":"Running analysis..."}

event: done
data: {"success":true,"flow":"analytics",...}
```

On failure:

```text
event: error
data: {"message":"Readable failure message"}
```

Example:

```ts
const params = new URLSearchParams({ query, mode: "hybrid" });
const source = new EventSource(`/rag/api/v1/query/stream?${params}`);
source.addEventListener("progress", (event) => {
  setAssistantProgress(JSON.parse((event as MessageEvent).data).message);
});
source.addEventListener("done", (event) => {
  setAssistantResponse(JSON.parse((event as MessageEvent).data));
  source.close();
});
source.addEventListener("error", () => {
  setAssistantError("The assistant stream failed.");
  source.close();
});
```

If the frontend needs `AbortController`, use `fetch()` and parse SSE chunks
instead of `EventSource`, because native `EventSource` cannot be cancelled with
an `AbortSignal`. Close the stream when the assistant panel unmounts or the user
starts a new query.

## 8. Trend Analysis API

The trend API reads stored change-detection facts from DuckDB and computes PELT
changepoints when the `ruptures` runtime is available. It does not run a new
GPU inference for each chart request.

| Method | Browser route | Purpose |
| --- | --- | --- |
| `GET` | `/trend/status` | `{ available, pelt_enabled, message }` |
| `GET` | `/trend/locations` | `LocationInfo[]` |
| `GET` | `/trend/analyze` | Time series plus changepoints |

`/sidecar/trend/*` is also available through the generic sidecar proxy, but
`/trend/*` is the preferred public route because it has a dedicated Nginx
location.

### Locations

```json
[
  {
    "location_id": 12,
    "location_name": "Chennai",
    "center_lat": 13.0827,
    "center_lon": 80.2707
  }
]
```

### Analyze

Required query parameter: `location_id`.

Optional query parameters:

| Parameter | Default | Meaning |
| --- | --- | --- |
| `days_back` | `90` | Number of days when `start_date` is not supplied |
| `start_date` | omitted | ISO date; overrides `days_back` |
| `end_date` | current date | ISO date |
| `min_changepoints` | `1` | Minimum PELT changepoints to seek |

Example:

```text
GET /trend/analyze?location_id=12&days_back=365&min_changepoints=1
```

Response:

```json
{
  "location_id": 12,
  "location_name": "Chennai",
  "start_date": "2025-09-19",
  "end_date": "2026-09-19",
  "has_data": true,
  "total_area_sq_m": 100000000.0,
  "message": "",
  "data_points": [
    {
      "date": "2026-01-30",
      "changed_area_percent": 1.4,
      "changed_area_sq_m": 1400000.0,
      "change_count": 3
    }
  ],
  "changepoints": [
    { "date": "2026-05-27", "index": 4, "severity": 0.72 }
  ]
}
```

A valid location with no data returns `200`, `has_data: false`, an empty
`data_points` array, an empty `changepoints` array, and a user-facing `message`.
An unknown location returns `404`.

## 9. DuckDB/NAS ingestion API

Ingestion is a server-side, read-only NAS scan followed by idempotent DuckDB
inserts. The browser selects a relative folder and never submits an arbitrary
absolute path.

Datasets:

- `mosaics`: reads the configured Data_Annotations mount.
- `annotations`: reads the separate Nets/annotations mount and normally uses
  the deployment-configured `annotations_unzipped` root.

| Method | Browser route | Purpose |
| --- | --- | --- |
| `GET` | `/sidecar/duckdb-ingest/status` | Mount/database/module status |
| `GET` | `/sidecar/duckdb-ingest/browse` | List folders inside a dataset mount |
| `POST` | `/sidecar/duckdb-ingest/validate` | Validate DB integrity and row counts |
| `POST` | `/sidecar/duckdb-ingest/run` | Start an ingestion job |
| `GET` | `/sidecar/duckdb-ingest/jobs/{job_id}` | Poll an ingestion job |

### Browse

```text
GET /sidecar/duckdb-ingest/browse?dataset=mosaics&path=
GET /sidecar/duckdb-ingest/browse?dataset=annotations&path=annotations_unzipped
```

Response:

```json
{
  "path": "2026/Chennai",
  "directories": ["before", "after"]
}
```

`path` is relative to the selected dataset's mount. `..` and absolute paths are
rejected. A missing mount returns `503`; a missing directory returns `404`.

### Status

The status response contains top-level backward-compatible mosaic fields and a
`datasets` object. Use `datasets[dataset]` for new code:

```json
{
  "available": true,
  "module_available": true,
  "module_error": null,
  "db_dir": "/app/db",
  "db_files_present": {
    "mosaics": true,
    "annotations": true
  },
  "datasets": {
    "mosaics": {
      "db_file": "geoint_master.duckdb",
      "nas_mount": "/mnt/geoint-data-annotations",
      "nas_mount_available": true,
      "default_root": "",
      "fixed_root": false
    },
    "annotations": {
      "db_file": "geoint_master.duckdb",
      "nas_mount": "/mnt/geoint-annotations",
      "nas_mount_available": true,
      "default_root": "annotations_unzipped",
      "fixed_root": true
    }
  }
}
```

Do not display the internal paths as clickable links.

### Start and poll

Start:

```http
POST /sidecar/duckdb-ingest/run
Content-Type: application/json
```

```json
{
  "dataset": "mosaics",
  "nas_root": "2026/Chennai",
  "dry_run": false
}
```

Response:

```json
{ "id": "job-uuid", "status": "running" }
```

Poll:

```text
GET /sidecar/duckdb-ingest/jobs/job-uuid
```

```json
{
  "id": "job-uuid",
  "dataset": "mosaics",
  "status": "succeeded",
  "messages": ["...recent bounded progress messages..."],
  "result": {
    "scanned": 100,
    "inserted": 80,
    "would_insert": 0,
    "skipped_existing": 20,
    "errors": 0,
    "summary": "..."
  },
  "error": null
}
```

`status` is `running`, `succeeded`, or `failed`. Do not assume the first
response remains `running`; a very fast job may already be `succeeded`.

### Validate

```text
POST /sidecar/duckdb-ingest/validate
POST /sidecar/duckdb-ingest/validate?dataset=mosaics
POST /sidecar/duckdb-ingest/validate?dataset=annotations
```

With no dataset, both configured database targets are checked. The response is
an object keyed by database filename containing validation counts and orphan
checks. Treat validation failure as an operation error, not as a missing UI
feature.

## 10. Alerts API

The alert scanner creates in-app alerts from stored change-detection rows with
positive changed area. A background scanner runs periodically, and the frontend
may call `/scan` after ingestion or a manual processing run.

| Method | Browser route | Purpose |
| --- | --- | --- |
| `GET` | `/alerts/list` | Paginated alert rows |
| `GET` | `/alerts/count` | Count matching filters |
| `GET` | `/alerts/unread-count` | Bell badge count |
| `GET` | `/alerts/locations` | Distinct location filter options |
| `POST` | `/alerts/mark-read` | Mark selected/all alerts read |
| `GET` | `/alerts/{alert_id}/export` | Download one alert as ZIP |
| `POST` | `/alerts/scan` | Run one scan immediately |
| `GET` | `/alerts/config` | Read email sender/recipients |
| `PUT` | `/alerts/config` | Update email sender/recipients |

### List and filters

```text
GET /alerts/list?limit=50&offset=0
GET /alerts/list?location_id=12&start_date=2026-01-01&end_date=2026-12-31&min_percent=1&unread_only=true
```

`limit` is `1..1000`, default `50`; `offset` defaults to `0`. Optional filters
are `location_id`, `start_date`, `end_date`, `min_percent`, and `unread_only`.

Each row:

```json
{
  "alert_id": 4,
  "change_id": 91,
  "location_id": 12,
  "location_name": "Chennai",
  "before_date": "2026-01-30",
  "after_date": "2026-05-27",
  "total_area_sq_m": 100000000.0,
  "changed_area_sq_m": 4200000.0,
  "changed_area_percent": 4.2,
  "created_at": "2026-05-28 09:30:00",
  "is_read": false,
  "email_sent": false,
  "email_error": "SMTP host ..."
}
```

Other response shapes:

```json
GET /alerts/count        -> { "count": 12 }
GET /alerts/unread-count -> { "count": 3 }
GET /alerts/locations    -> [{ "location_id": 12, "location_name": "Chennai" }]
POST /alerts/scan        -> { "new_alerts": 2 }
POST /alerts/mark-read   -> { "status": "ok" }
```

Mark selected alerts:

```json
{ "alert_ids": [4, 5, 8] }
```

Mark all unread alerts:

```json
{ "alert_ids": null }
```

The export endpoint returns the same canonical `images/`, `change/`, and
`cloud/` archive layout as the Assistant and review-link downloads. Use a
browser download, not JSON parsing.

### Email configuration

```json
GET /alerts/config -> {
  "from_email": "alerts@example.com",
  "to_emails": ["operator@example.com"]
}
```

Update with the same shape using `PUT`. In-app alerts still work when SMTP is
not configured; `email_sent` is false and `email_error` explains why.

## 11. Conversion API and asynchronous jobs

Conversion operates on server-accessible files inside the configured conversion
roots. For browser imports, use `inspect-upload` followed by `auto-quick-add`:
inspection lists every provider-reported inner layer (for example NetCDF/HDF
variables or vector database layers), and the frontend can submit the selected
`layer_index` values independently. The selected layer becomes one GeoJSON
or COG result; only a result with valid geographic reference is safe to place
on the map. The older `quick-add` and `raster-quick-add` routes
remain for compatibility. Desktop clients may submit a path that the sidecar
can access.

A multi-file browser selection is a queue of logical datasets: independent
files are inspected and converted separately, while companion files remain
with their primary file (`.shp/.shx/.dbf/.prj`, ENVI header/data pairs, and
world/auxiliary files). One failed item returns a per-item error without
cancelling the other imports. Frontends should add successful results in
selection order and consume each result file exactly once. TIFF/GeoTIFF drops
are converted to tiled COGs before map rendering; the web frontend uses a
bounded three-worker queue for independent bands and inserts completed layers
in deterministic selection order.

### Browser upload size and timeout policy

Browser quick-add uploads are unlimited by default. The backend setting is:

```dotenv
GEOINT_QUICKADD_MAX_UPLOAD_BYTES=0
```

`0` means no application-level size limit. A positive value enforces a byte
quota when required by a deployment. The bundled Nginx proxy is configured with
`client_max_body_size 0` and one-hour upload/proxy timeouts so it does not
return HTTP 413 before FastAPI/GDAL receives a large raster. Uploaded files are
still staged in temporary quick-add directories and removed when the result is
consumed or the scratch TTL cleanup runs.

### Common conversion job lifecycle

Most conversion endpoints return a job object immediately:

```json
{
  "id": "job-uuid",
  "status": "pending",
  "tool_id": "vector-to-geoparquet",
  "created_at": "2026-09-19T12:00:00+00:00",
  "updated_at": "2026-09-19T12:00:00+00:00",
  "messages": [],
  "outputs": {},
  "result": null,
  "error": null
}
```

Poll:

```text
GET /sidecar/conversion/jobs/{job_id}
```

Statuses are `pending`, `running`, `succeeded`, or `failed`. On success, use
`result` and `outputs`; on failure, display `error` and recent `messages`.
Finished jobs are retained only up to a bounded in-memory limit, so the
frontend should consume/download results promptly.

### Runtime format support and reader selection

GeoInt does not pretend to be one monolithic QGIS provider. QGIS combines
GDAL/OGR, GDAL raster, MDAL, PDAL, database providers, and OGC providers. The
running GeoInt deployment uses the same separation so every input reaches a
reader that understands its data model:

| Data family | GeoInt reader | Supported path | Important limitation |
| --- | --- | --- | --- |
| Vector files | DuckDB Spatial / GDAL-OGR | Browser loading, backend conversion, layer listing, reprojection | Only drivers reported as openable by the running build are available |
| Raster files | GDAL/Rasterio | Direct GeoTIFF/COG or temporary COG conversion | Raster pixels never use `ST_Read` |
| NetCDF/HDF/HDF5/GRIB | GDAL subdatasets, browser NetCDF/HDF5/Zarr readers | Variable selection, subdataset selection, COG conversion, time-aware browser rendering where supported | A container is not a vector layer; use `subdataset` for a known variable |
| LAS/LAZ/COPC/EPT | `maplibre-gl-lidar` | Local file view, remote COPC/EPT streaming, classification/RGB/intensity | Not a DuckDB vector or backend conversion input |
| PMTiles/vector tiles | Native MapLibre/PMTiles provider plus MBTiles raster mosaic worker | Local PMTiles, raster MBTiles auto-import, remote PMTiles, remote MVT/PBF, OGC API Tiles | Vector MBTiles/MVT must be converted to PMTiles or supplied as a remote tile URL |
| 3D Tiles/I3S | Native 3D Tiles and ArcGIS I3S providers | `tileset.json`, 3D Tiles URLs, 3TZ/B3DM-family URLs, I3S | URL/native 3D provider, not GDAL |
| Databases | DuckDB-WASM and PostGIS sidecar APIs | Query layers, PostGIS table discovery/edit/write-back, GeoPackage/SQLite reads | SpatiaLite/MSSQL/Oracle are not bundled |
| OGC services | Frontend WMS/WMTS/WFS/WCS/OGC API providers | Capabilities, map display, feature queries where the service supports them | Service CORS/authentication still applies |
| Scientific meshes | MDAL | Not bundled currently | `.2dm`, UGRID, XMDF, and similar files are rejected with a clear provider message, never sent to `ST_Read` |

Use the live capability endpoint instead of maintaining a static QGIS extension
whitelist:

```ts
const capabilities = await fetchJson<FormatCapabilities>(
  "/sidecar/conversion/formats",
);

capabilities.raster.drivers;       // installed GDAL/Rasterio drivers
capabilities.vector.drivers;       // installed OGR/DuckDB drivers
capabilities.multidimensional;     // NetCDF/HDF/GRIB routing
capabilities.point_cloud;          // frontend LiDAR provider
capabilities.vector_tiles;          // PMTiles/MVT provider
capabilities.three_d_tiles;        // 3D Tiles/I3S provider
capabilities.databases;             // DuckDB/PostGIS/database providers
capabilities.ogc_services;           // WMS/WMTS/WFS/WCS/OGC API providers
```

The response has `schema_version: 2`. Each provider reports `available`,
`reader`, `execution`, `operations`, `formats` or `drivers`, and `notes`. The
legacy `raster.drivers` and `vector.drivers` fields remain available for older
frontends. A format is available only when its provider is available and the
runtime driver or browser reader can actually open it.

#### Raster/multidimensional routing is mandatory

Never send `.nc`, `.nc4`, `.cdf`, `.hdf`, `.h5`, `.hdf5`, `.he5`, `.grb`, `.grib`,
GeoTIFF, or another raster container to `vector-layers`, `vector-to-vector`,
`quick-add`, or a browser `ST_Read` query. Those routes now return HTTP 400 before
starting a job with a clear message. Use `raster-to-cog` or `raster-quick-add`;
pass `subdataset` when a scientific product exposes multiple internal variables.
This prevents the low-level error `Could not open GDAL dataset ... DESCRIBE SELECT
* FROM ST_Read(...)` and keeps vector conversion strictly OGR/vector-only.

The conversion worker also includes compatibility paths for installed GDAL
writers: FlatGeobuf uses pyogrio when DuckDB's FlatGeobuf writer is unavailable,
DXF exports geometry-only because DXF does not support arbitrary fields, and GPX
exports point waypoints or line tracks with standard GPX fields while reporting
omitted attributes in the job warning list.

NetCDF/HDF/GRIB request example with an explicit GDAL subdataset:

```json
{
  "input_path": "/allowed/input/VNP02DNB.nc",
  "output_path": "/tmp/VNP02DNB.tif",
  "subdataset": "NETCDF:\"/allowed/input/VNP02DNB.nc\":observation_data/DNB_observations"
}
```

If `subdataset` is omitted, the raster worker selects the first advertised GDAL
subdataset. For scientific products, frontend variable selection is preferred
because it exposes the product's dimensions and time/coordinate metadata.

### Endpoints and request bodies

| Method | Route | Body | Result |
| --- | --- | --- | --- |
| `GET` | `/sidecar/conversion/status` | — | `{ available, message }` |
| `GET` | `/sidecar/conversion/formats` | — | Provider-aware capability registry plus installed GDAL/Rasterio and DuckDB Spatial drivers |
| `POST` | `/sidecar/conversion/vector-layers` | `{ input_path }` | Job; result has `layers` |
| `POST` | `/sidecar/conversion/vector-to-vector` | `input_path`, `output_path`, optional `input_layer`, `target_srs`, `source_srs` | Job |
| `POST` | `/sidecar/conversion/vector-to-geoparquet` | `input_path`, `output_path`, optional `compression`, `row_group_size` | Job |
| `POST` | `/sidecar/conversion/vector-to-flatgeobuf` | `input_path`, `output_path` | Job |
| `POST` | `/sidecar/conversion/vector-to-shapefile` | `input_path`, `output_path` | Job |
| `POST` | `/sidecar/conversion/vector-to-geopackage` | `input_path`, `output_path` | Job |
| `POST` | `/sidecar/conversion/csv-to-geoparquet` | CSV fields below | Job |
| `POST` | `/sidecar/conversion/vector-to-pmtiles` | PMTiles fields below | Job |
| `POST` | `/sidecar/conversion/raster-to-cog` | `{ input_path, output_path, compression?, subdataset? }` | Job |
| `POST` | `/sidecar/conversion/inspect-upload` | multipart `files[]`, optional `primary_filename` | Read-only provider probe with `sublayers[]` metadata; no job is created |
| `POST` | `/sidecar/conversion/auto-quick-add` | multipart `files[]`, optional `primary_filename`, optional zero-based `layer_index` | Provider-probed job for the selected inner layer; output fetched with result-file |
| `POST` | `/sidecar/conversion/quick-add` | multipart `file` | Legacy vector job; output fetched with result-file |
| `POST` | `/sidecar/conversion/raster-quick-add` | multipart `file` | Legacy raster job; output fetched with result-file |
| `GET` | `/sidecar/conversion/jobs/{job_id}/result-file` | — | Binary quick-add result |

Defaults:

```json
{
  "input_path": "/allowed/input/data.gpkg",
  "output_path": "/allowed/output/data.parquet",
  "compression": "zstd",
  "row_group_size": 30000,
  "layer_name": "data",
  "min_zoom": 0,
  "max_zoom": 14
}
```

A CSV-to-GeoParquet request is:

```json
{
  "input_path": "/allowed/input/points.csv",
  "output_path": "/allowed/output/points.parquet",
  "lon_column": "longitude",
  "lat_column": "latitude",
  "compression": "zstd",
  "row_group_size": 30000
}
```

A vector-to-PMTiles request is:

```json
{
  "input_path": "/allowed/input/roads.geojson",
  "output_path": "/allowed/output/roads.pmtiles",
  "layer_name": "roads",
  "min_zoom": 0,
  "max_zoom": 14
}
```

The generic vector-to-vector output format is selected by `output_path`
extension. `target_srs` and `source_srs` are CRS strings such as
`EPSG:4326`. `input_layer` selects a layer from a GeoPackage/FileGDB.

Recommended browser upload (inspect first, then load selected layers):

```ts
const inspection = await fetchJson<{
  kind: string;
  reader: string | null;
  primary_filename: string;
  sublayers: Array<{
    id: string;
    index: number;
    name: string;
    width?: number | null;
    height?: number | null;
    crs?: string | null;
    georeferenced?: boolean;
    error?: string | null;
  }>;
}>("/sidecar/conversion/inspect-upload", {
  method: "POST",
  body: (() => {
    const form = new FormData();
    for (const file of selectedFiles) form.append("files", file, file.name);
    form.append("primary_filename", selectedFiles[0].name);
    return form;
  })(),
});

// Render inspection.sublayers as checkboxes. Start one job for each selected
// index; independent browser files should be inspected/started as separate
// logical groups rather than treating the first file as the whole selection.
const form = new FormData();
for (const file of selectedFiles) form.append("files", file, file.name);
form.append("primary_filename", selectedFiles[0].name);
form.append("layer_index", String(inspection.sublayers[0].index));
const job = await fetchJson<{ id: string; status: string }>(
  "/sidecar/conversion/auto-quick-add",
  { method: "POST", body: form },
);
```

The response includes `sublayers[]` entries with a stable `index`, display name,
dimensions, band count, CRS, bounds, and `georeferenced` flag. Never present a
layer with `georeferenced: false` as correctly positioned geographic data; show
the user that CRS/geolocation is required. The selected `layer_index` is always
validated against the provider's current list, so the frontend must use the
returned index instead of constructing GDAL subdataset URIs.

For a direct upload without inner-layer selection, the same endpoint remains
compatible:

```ts
const form = new FormData();
for (const file of selectedFiles) form.append("files", file, file.name);
form.append("primary_filename", selectedFiles[0].name);
const job = await fetchJson<{ id: string; status: string }>(
  "/sidecar/conversion/auto-quick-add",
  { method: "POST", body: form },
);
const finished = await pollUntilDone(job.id);
if (finished.result?.georeferenced === false) {
  // Readable scientific pixels without CRS/geolocation are not map-safe.
  showGeolocationRequiredMessage();
}
const result = await fetch(
  `/sidecar/conversion/jobs/${encodeURIComponent(job.id)}/result-file`,
);
```

`files` may contain a Shapefile's `.shp/.shx/.dbf/.prj`, an ENVI/ESRI Grid
companion set, or a product archive. Do not set the multipart `Content-Type`
header manually. `result-file` is single-use and deletes the staged upload after
the binary has been read.

Uploads over 200 MiB are rejected with `413`.

The bundled Nginx frontend proxy accepts up to 256 MiB and streams the request
to FastAPI, so uploads at or below
the backend's 200 MiB application limit reach the sidecar, while uploads over
200 MiB receive the documented application `413` instead of an early proxy
failure. The result-file endpoint is only valid after the job is `succeeded`;
otherwise it returns `409` or `404`.

Abandoned upload scratch directories are removed automatically after the
configured TTL (`GEOINT_QUICKADD_TTL_SECONDS`, default one hour). Successful
result downloads remove their scratch directory immediately.

#### Swath NetCDF/HDF products and geolocation

A NetCDF/HDF container can be readable without being directly mappable. For
example, the VIIRS `VNP02DNB` L1B file contains observation arrays and a global
four-corner footprint, but no per-pixel latitude/longitude arrays or GDAL
geotransform. The local browser NetCDF dialog will list its variables, then
reject map creation with an actionable coordinate error. `raster-quick-add`
correctly selects the first GDAL subdataset and creates a valid COG, but GDAL
will report `NotGeoreferencedWarning` and the result cannot be accurately
placed on a geographic map by itself. Pair the observation file with its
matching `VNP03DNB` geolocation product, or run an explicit geolocation/
reprojection workflow before displaying it. GeoInt must not infer a simple
rectangle from the footprint because that would misplace swath pixels.

## 12. Raster and vector processing API

These are optional server-side GIS operations. The frontend can fall back to
browser/WASM operations when their status endpoint reports unavailable.

### Raster

| Method | Route | Request/response |
| --- | --- | --- |
| `GET` | `/sidecar/raster/status` | `{ available, message }` |
| `POST` | `/sidecar/raster/run` | Starts a common conversion job |
| `GET` | `/sidecar/conversion/jobs/{job_id}` | Poll the raster job |

Request:

```json
{
  "tool_id": "<tool supplied by the processing catalog>",
  "input_path": "/allowed/input/input.tif",
  "output_path": "/allowed/output/output.tif",
  "parameters": {}
}
```

The raster job uses the same conversion job store and poll endpoint. Extra
raster input paths in `parameters` are checked against the server allowlist.
Use the frontend processing tool metadata for the accepted `tool_id` and
parameter names; do not invent tool IDs in a separate UI.

### Vector geometry operations

| Method | Route | Response |
| --- | --- | --- |
| `GET` | `/sidecar/vector/status` | `{ available, message }` |
| `POST` | `/sidecar/vector/run` | `{ geojson, messages }` |
| `POST` | `/sidecar/vector/write` | Write-back result |

Run request:

```json
{
  "tool_id": "buffer",
  "geojson": {
    "type": "FeatureCollection",
    "features": []
  },
  "overlay": null,
  "parameters": { "distance": 1000 }
}
```

The operation returns a GeoJSON result and human-readable `messages`. Invalid
operation IDs, missing features, and invalid parameters return `400`; oversized
inputs return `413`; a missing GeoPandas runtime returns `503`.

Write-back request:

```json
{
  "path": "/allowed/layers/edited.gpkg",
  "layer": "roads",
  "geojson": {
    "type": "FeatureCollection",
    "features": []
  }
}
```

Response:

```json
{
  "path": "/allowed/layers/edited.gpkg",
  "layer": "roads",
  "feature_count": 42,
  "messages": ["..." ]
}
```

Write-back is supported for GeoJSON and GeoPackage only. It is atomic and
preserves a GeoPackage's sibling tables. The frontend must warn users that this
is an in-place edit and require an explicit save action.

## 13. Spatial SQL and PostGIS API

### Sedona spatial SQL

| Method | Route | Response |
| --- | --- | --- |
| `GET` | `/sidecar/sql/status` | `{ available, message }` |
| `POST` | `/sidecar/sql/run` | Rows and optional GeoJSON |

Request:

```json
{
  "sql": "SELECT * FROM roads LIMIT 100",
  "layers": [
    {
      "name": "roads",
      "geojson": {
        "type": "FeatureCollection",
        "features": []
      }
    }
  ]
}
```

The `layers` array registers client-provided GeoJSON layers as named SQL views.
A result has this shape:

```json
{
  "columns": ["id", "name", "geometry"],
  "rows": [{ "id": 1, "name": "A", "geometry": "POINT (...)" }],
  "geometry_column": "geometry",
  "geojson": {
    "type": "FeatureCollection",
    "features": []
  }
}
```

When the runtime is unavailable, use the frontend WASM SQL fallback. Do not
show raw SQL exceptions as trusted content; display them as an operation error.

### PostGIS

The connection string is sent only to the backend for that request. Do not
persist it in browser local storage, URLs, application logs, or analytics.

| Method | Route | Request/response |
| --- | --- | --- |
| `GET` | `/sidecar/postgis/status` | `{ available, message }` |
| `POST` | `/sidecar/postgis/tables` | `{ connection }` -> `{ tables: [...] }` |
| `POST` | `/sidecar/postgis/read` | Connection/table -> WGS84 GeoJSON |
| `POST` | `/sidecar/postgis/write` | Edited WGS84 GeoJSON -> write counts |

List tables:

```json
{ "connection": "postgresql://user:password@host:5432/db" }
```

Table entries:

```json
{
  "schema": "public",
  "table": "roads",
  "geometry_column": "geom",
  "srid": 32644,
  "geometry_type": "MULTILINESTRING",
  "primary_key": "id"
}
```

Read:

```json
{
  "connection": "...",
  "schema_name": "public",
  "table": "roads"
}
```

Read response:

```json
{
  "geojson": { "type": "FeatureCollection", "features": [] },
  "schema": "public",
  "table": "roads",
  "geometry_column": "geom",
  "srid": 32644,
  "primary_key": "id",
  "feature_count": 42
}
```

Write uses the same connection/schema/table and adds:

```json
{
  "connection": "...",
  "schema_name": "public",
  "table": "roads",
  "geojson": { "type": "FeatureCollection", "features": [] },
  "baseline_keys": [1, 2, 3]
}
```

`baseline_keys` scopes deletions to the keys present when the edit session
started, protecting rows inserted concurrently. The write response contains
`feature_count`, `inserted`, `updated`, `deleted`, `messages`, and
`skipped_fields`. A single-column primary key is required for write-back.

## 14. Whitebox API

Whitebox is an optional server-side processing runtime with a dynamic tool
catalog and background jobs.

| Method | Route | Purpose |
| --- | --- | --- |
| `GET` | `/sidecar/whitebox/status` | Runtime availability |
| `GET` | `/sidecar/whitebox/tools` | Tool catalog |
| `GET` | `/sidecar/whitebox/tools/{tool_id}` | One tool's metadata |
| `POST` | `/sidecar/whitebox/run` | Start a tool job |
| `GET` | `/sidecar/whitebox/jobs/{job_id}` | Poll job |
| `GET` | `/sidecar/whitebox/output?path=...` | Read known JSON/GeoJSON output |

Catalog query parameters:

```text
/sidecar/whitebox/tools?include_pro=false&tier=open
/sidecar/whitebox/tools/{tool_id}?include_pro=false&tier=open
```

Catalog response:

```json
{ "tools": [/* normalized tool metadata */], "tool_count": 123 }
```

Run request:

```json
{
  "tool_id": "buffer",
  "parameters": { "distance": 1000 },
  "tool": null,
  "layer_inputs": {},
  "include_pro": false,
  "tier": "open"
}
```

The returned job uses the common fields `id`, `status`, `tool_id`,
`created_at`, `updated_at`, `messages`, `outputs`, `result`, and `error`.
Poll until `succeeded` or `failed`.

`/whitebox/output` is deliberately restricted to JSON/GeoJSON output paths
recorded by known jobs. It is not a general file browser. Only call it with an
output path returned by the corresponding job, and still handle `403`/`404`.

## 15. AI segmentation API

The sidecar proxies an optional SAMGeo/samgeo-api server. The exact multipart
fields and response are owned by that upstream service and are passed through.
Use the upstream model catalogue and the existing processing client for its
form fields.

| Method | Route | Purpose |
| --- | --- | --- |
| `GET` | `/sidecar/ml/status` | Availability, default model, version, models |
| `GET` | `/sidecar/ml/models` | Upstream model catalogue |
| `POST` | `/sidecar/ml/segment/automatic` | Automatic segmentation |
| `POST` | `/sidecar/ml/segment/predict` | Box/point prompt segmentation |
| `POST` | `/sidecar/ml/segment/text` | Text-prompt segmentation |

All three POST endpoints accept the upstream `multipart/form-data` unchanged.
Forward files and fields with `FormData`, do not manually serialize images to
JSON, and do not manually set the multipart content type. A missing/unhealthy
SAMGeo runtime is `503`; an upstream failure is `502`.

## 16. Photogrammetry/stitching API

Stitching is an optional proxy to an already-running external NodeODM service.
It is a GIS/photogrammetry operation behind the backend, not a third GeoInt
container. The browser still talks only to the sidecar.

| Method | Route | Purpose |
| --- | --- | --- |
| `GET` | `/sidecar/stitching/status` | NodeODM availability |
| `GET` | `/sidecar/stitching/options` | NodeODM processing option schema |
| `POST` | `/sidecar/stitching/tasks` | Upload photos and create task |
| `GET` | `/sidecar/stitching/tasks/{task_uuid}` | Poll task |
| `GET` | `/sidecar/stitching/tasks/{task_uuid}/download` | Download result asset |
| `POST` | `/sidecar/stitching/tasks/{task_uuid}/cancel` | Cancel task |
| `POST` | `/sidecar/stitching/tasks/{task_uuid}/remove` | Remove task/output from NodeODM |

Create task uses multipart form data:

- `images`: repeated image files; use one `append` per image.
- `name`: optional task name.
- `options`: optional JSON string containing the selected processing options.
- The optional GCP file is also sent as an `images` part by the current client.

```ts
const form = new FormData();
for (const image of images) form.append("images", image, image.name);
form.append("name", "Chennai survey");
form.append("options", JSON.stringify(selectedOptions));
const created = await fetchJson<{ uuid: string }>(
  "/sidecar/stitching/tasks",
  { method: "POST", body: form },
);
```

Task statuses use NodeODM codes:

| Code | Meaning |
| --- | --- |
| `10` | Queued/pending |
| `20` | Running |
| `30` | Failed |
| `40` | Completed |
| `50` | Canceled |

A task response commonly contains `uuid`, `name`, `status: { code, errorMessage }`,
`progress` (`0..100` while running), `processingTime`, `imagesCount`, and
`error`. Poll every few seconds and stop at 30/40/50.

Download:

```text
GET /sidecar/stitching/tasks/{uuid}/download?asset=orthophoto.tif
```

The default asset is `all.zip` at the backend proxy level. Use the asset names
returned by the NodeODM task/options response and download as a `Blob`.
Always call `remove` after the user has saved the result, because the external
service retains task storage.

## 17. Versioned aliases and route compatibility

The backend also mounts the domain routers under `/api/v1/satellite`. Through
the Nginx sidecar prefix, the equivalent form is generally:

```text
/sidecar/api/v1/satellite/<same-domain-path>
```

For example:

```text
/sidecar/api/v1/satellite/mosaics/locations
/sidecar/api/v1/satellite/changedetect/status
/sidecar/api/v1/satellite/trend/analyze?location_id=12
```

The unversioned root routes documented above are the paths used by the current
frontend and should remain the default integration paths. The versioned mount
exists for API clients and future compatibility. Because the assistant router
contains its own `/api/v1/query` path, it also creates a nested
`/api/v1/satellite/api/v1/query` OpenAPI entry; new frontend code should not use
that nested spelling. Use `/rag/api/v1/query` for the deployed chatbot or
`/sidecar/query` only for the legacy unified assistant router.

## 18. Capability configuration reference

The frontend should discover availability from the status endpoints rather than
reading these variables. This table is included so a frontend developer knows
which backend operator setting controls an unavailable feature.

| Backend setting | Affected API | Purpose |
| --- | --- | --- |
| `GEOINT_SIDECAR_TOKEN` | All protected sidecar routes | Desktop per-launch authentication token |
| `GEOINT_MOSAIC_DB_PATH` | Mosaics, trend, alerts, ingestion | DuckDB catalog containing locations and imagery metadata |
| `GEOINT_MOSAIC_MOUNT` | Mosaics and mosaic ingestion | Read-only mounted mosaic source |
| `GEOINT_ANNOTATIONS_MOUNT` | Annotation ingestion | Read-only mounted annotations source |
| `GEOINT_CHANGE_DETECTION_URL` | `/changedetect/*` | Private GPU change-detection API |
| `GEOINT_CHANGE_DETECTION_CACHE_TTL_SECS` | `predict_paths` | Identical-request cache TTL; `0` disables caching |
| `GEOINT_CD_OUTPUT_DIR` | `/assistant/cd-outputs/*` | Server-side generated output directory |
| `GEOINT_CONVERSION_ROOTS` | Conversion, raster, Whitebox, vector write-back | Allowed server filesystem roots |
| `GEOINT_STITCHING_URL` | `/stitching/*` | External NodeODM server |
| `GEOINT_ML_SAMGEO_URL` | `/ml/*` | External SAMGeo API; otherwise the backend may launch it |
| `GEOINT_ML_SAMGEO_CMD` | `/ml/*` | On-demand SAMGeo launch command |
| `LLM_BASE_URL` | `/rag/*` | OpenAI-compatible LLM endpoint used by Yukta/RAG |
| `API_CORS_ORIGINS` | Direct RAG/backend access | CORS allowlist when bypassing Nginx |
| `GEOINT_SMTP_*` | Alert email delivery | SMTP transport; in-app alerts do not require SMTP |

Never place `LLM_BASE_URL`, SMTP passwords, CIFS passwords, GitHub tokens,
PostGIS connection strings, or sidecar tokens in frontend build variables. A
frontend only needs public OSM/geocoder variables and, in a desktop build, the
short-lived token handed back by the launcher.

## 19. Map, OSM, and geocoding integration

MapLibre is a frontend renderer. The backend does not render the map. The
frontend obtains style, tile, and geocoding URLs from deployment configuration.
Keep these values configurable:

| Variable | Meaning |
| --- | --- |
| `VITE_OSM_LIVE_SERVER_BASE_URL` | Hosted OSM Light/Dark style/tile base |
| `VITE_GEOCODING_BASE_URL` | Hosted geocoder base |
| `GEOINT_OSM_TILESERVER_URL` | Optional Nginx server-side OSM proxy target |
| `GEOINT_OSM_GEOCODING_URL` | Optional Nginx server-side geocoder proxy target |

The frontend may expose light and dark OSM styles, but should not assume that an
optional decorative `coastline` source layer exists in every hosted style. The
known MapLibre message:

```text
Source layer "coastline" does not exist on source "src_asia"
```

is ignored when it is the optional `coastal_border_asia` style layer. Other
source/layer failures remain actionable and must still be shown in diagnostics.

## 20. Frontend implementation checklist

A new frontend developer should implement the following:

- Use same-origin relative URLs in Docker.
- Centralize `fetch`, JSON error parsing, auth-token attachment, and aborts.
- Call capability status endpoints before enabling optional tools.
- Treat empty arrays and `has_data: false` as valid empty-state responses.
- Poll ingestion, conversion, raster, Whitebox, and stitching jobs until a
  terminal state; do not assume `POST` means completed.
- Use `mosaic_id` for server operations and never construct NAS paths.
- Use `file_id` plus `/assistant/cd-outputs/*` for change-detection assets.
- Use structured numbers for charts/cards, not chatbot prose.
- Render SSE progress incrementally and close the stream on completion/error.
- Use `Blob` for TIFF, ZIP, image, and task downloads.
- Abort stale requests when the user changes location, date, model, or query.
- Never persist DB connection strings, SMTP values, sidecar tokens, or LLM
  credentials in frontend storage or URLs.
- Keep the chatbot launcher available at workspace level, including Trend
  Analysis and shared/non-map pages.
- Show optional dependency failures locally in the feature panel rather than
  taking down the whole application.

## 21. Local validation for a frontend handoff

From the repository root:

```bash
docker compose config --quiet
docker compose ps
curl -fsS http://127.0.0.1:8096/healthz
curl -fsS http://127.0.0.1:8096/sidecar/health
curl -fsS http://127.0.0.1:8096/sidecar/openapi.json >/tmp/geoint-openapi.json
curl -fsS http://127.0.0.1:8096/rag/api/v1/health
curl -fsS http://127.0.0.1:8096/trend/status
curl -fsS http://127.0.0.1:8096/alerts/unread-count
```

Minimal chatbot smoke test:

```bash
curl -fsS http://127.0.0.1:8096/rag/api/v1/query \
  -H 'content-type: application/json' \
  -d '{"query":"What is GIS?","mode":"hybrid"}'
```

The backend logs are failure-focused. Access logs and routine successful
button/API requests are not written line-by-line:

```text
data/logs/backend/error.log
data/logs/backend/chatbot.log
data/logs/backend/change-detection.log
data/logs/backend/security.log
data/logs/frontend/error.log
```

The dedicated chatbot log contains Yukta/RAG/LLM warnings and errors only at
the default warning level. The frontend diagnostics panel keeps actionable
network, runtime, and real map failures while suppressing known third-party
noise. For a temporary deeper chatbot trace, set
`GEOINT_CHATBOT_LOG_LEVEL=info`, reproduce the issue, then return it to
`warning`.
