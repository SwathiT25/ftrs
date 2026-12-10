# Repository layout and customer modules

GeoInt core has **no login and no customer data**. Everything customer-specific lives beside it, in the same shape:

```text
services/                          BACKEND
├── geoint/                        the engine (Python package geoint)
│   └── src/geoint/
│       ├── access/                Access Engine mechanics (instantiated per customer module; inert in GeoInt-only)
│       ├── capabilities/          raster, vector, change detection, stitching … generic imagery/GIS capabilities
│       ├── modules/               engines with HTTP routes: mosaics (route shell), alerts, trend, assistant, scans, …
│       ├── platform/              config, DuckDB access, module loader, engine registry, guard seam, mosaic port facade
│       ├── sdk/                   the ONLY surface a customer may import: ports, types, scope, host services
│       └── api/ infrastructure/ workers/ models/
├── fortress/                      customer Fortress_SICD (Python package fortress_sicd)   same shape, customer-owned:
│   ├── module.json  pyproject.toml
│   └── src/fortress_sicd/
│       ├── access/                policy (roles, permissions) + region resolvers
│       ├── capabilities/          mosaics/ (catalog + MosaicBackend)   ingestion/ (NAS layout scanner + bootstrap)
│       ├── assistant/             vocabulary (region aliases, terminology)
│       ├── config/                module.defaults.json, access.json
│       └── module.py              build_manifest(): names the engines it runs, supplies the ports
└── <customer>/                    optional additional customer module

frontend/                          FRONTEND
├── geoint/                        the shell (npm package geoint-web): map, GIS, access gate, admin console
├── fortress/                      Fortress_SICD major UI (timeline, assistant, trend, alerts, review overlays)
├── <customer>/                    optional additional customer UI
├── packages/                      shared @geoint/* packages
└── docker/ …
```

## Rules (enforced by tests)
* GeoInt never imports a customer package; a customer imports GeoInt **only** through `geoint.sdk`
  (`services/satellite_imagery_service/geoint/tests/unit/test_import_boundaries.py`). The shell never imports a customer UI except through the
  build-time alias `@customer/active`; a customer UI reaches the shell only through `@app/*` and `@geoint/*`
  (`frontend/geoint/src/modules/boundaries.test.ts`).
* Engines reach the customer's catalog only through the `MosaicBackend` port (`platform/mosaic_catalog.py`).
* A customer **names** the engines it runs (`engines=("mosaics","alerts",…)` in its manifest); GeoInt contributes their
  routers, startup hooks and background jobs (`platform/engines.py`). Customer code never imports engine modules.
* What a customer needs from the host (settings, shared DuckDB handle, ops database) comes from `sdk/host.py`.

## What a customer provides
| Part | Where | Provides |
|---|---|---|
| Manifest | `services/<name>/module.json` + `module.py` | id, version, API prefix, engines, ports, guard scope |
| Mosaic backend | `capabilities/mosaics/` | locations, catalog, source layout, path resolution, ingestion |
| Access policy | `access/` | roles, permissions, region resolvers, `config/access.json` |
| Assistant vocabulary | `assistant/` | region aliases, terminology |
| UI | `frontend/<name>/src/index.ts` | `CustomerUiManifest`: plugins, slots, admin pages |
| Data | `GEOINT_CUSTOMER_DATA_DIR` + the customer's DuckDB | the access tables (schema `access`), backups, exports |

## UI features a customer can switch on
The monitoring tools (measure, add an area, upload a picture, compare without position, scan history) are **GeoInt core**
(`frontend/geoint/src/features/monitoring/`). A customer does not copy them; it enables the ones it needs in its UI manifest and
the shell's Tools menu lists exactly those, to the people who hold each tool's permission:

```ts
// frontend/<customer>/src/index.ts  (CustomerUiManifest)
apiPrefix: "/<customer>",                                  // where its server routes are (no default)
features: ["measure", "cd-pictures"],                      // measure | cd-polygon | cd-geojson | cd-pictures | scan-history
featureHooks: { openReview: (changeRunId) => { /* optional: lets the scan history open a result */ } },
```
Permissions are core ids (a feature needs ALL of its ids): `cd-polygon`, `cd-geojson` and `cd-pictures` need `geoint.changes.compare` (temporary results, nothing saved; a customer's User role should hold it), `scan-history` needs `geoint.imagery.view` (it is a page, `features/monitoring/ScanHistoryPage`, that the customer lists in `adminPages`); `measure` needs none.
Tools shows Measure; Processing -> Change detection shows the three `cd-*` types. The customer's backend must serve the routes
under its prefix (see `fortress/modules/uploads/api/uploads.py` and `fortress/modules/places/api/areas.py` in the Fortress package for the shapes).

## Selecting a customer
* Runtime: `GEOINT_CUSTOMER=Fortress_SICD` (unset → Fortress_SICD; empty → GeoInt-only, no login, no customer routes).
* Backend image: `GEOINT_CUSTOMER_BUILD=<folder> docker compose build backend` (`fortress` or `none`).
* Frontend bundle: `VITE_CUSTOMER=<folder>` (`fortress` or `none`).

## Adding a customer
1. Create `services/<customer>` and `frontend/<customer>` following the Fortress module shape; rename the package, `module.json` id and entry point.
2. Implement the ports (`MosaicBackend`, `AccessPolicy`, optional vocabulary/hooks), list the engines you want, and give
   it an `access.json` (its login database is created in your own DuckDB; PostgreSQL later).
3. Run `services/satellite_imagery_service/geoint/tests/unit/test_import_boundaries.py` (set `GEOINT_BOUNDARY_CUSTOMERS=<package>`) and the SDK
   contract checks in `sdk/testing.py`; add an end-to-end integration test for the new customer.
