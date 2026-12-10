# External names that still say "geolibre" (and why they were not renamed)

GeoInt was rebranded from GeoLibre; every name that belongs to GeoInt (UI text, ids, file names, config) now says GeoInt. The
remaining `geolibre` strings are **names owned by someone else**. Renaming them to `geoint` would point the product at hosts and
packages that do not exist and break the feature that uses them.

| Name | Where | What it is | If you want it gone |
|---|---|---|---|
| `geolibre-wasm` | `frontend/geoint/packages/processing` (imports, `package.json`), `vite.config.ts` | An npm package (WebAssembly raster/vector tools: COG, PMTiles, format conversion, topology). The name is the published package name. | Replace the dependency with your own build of it under a new name, then change the imports. |
| `tiles.geolibre.app` | `packages/core/src/ellipsoids.ts`, `packages/plugins/.../maplibre-openaerialmap.ts`, `source-coop-api.ts` | A hosted proxy for tile/WMS/OpenAerialMap/Source Cooperative sources (adds CORS). | Host your own proxy and replace the constants. |
| `datasets.geolibre.app` | `packages/plugins/.../maplibre-geolens.ts`, `geolens-api.ts` | A hosted datasets catalogue (GeoLens) offered as an optional source. | Point to your own catalogue or remove the preset. |
| `plugins.geolibre.app` | `src/lib/plugin-registry.ts` | The curated plugin registry. | Host your own `plugin-registry.json`. |
| `web.geolibre.app`, `share.geolibre.app`, `collab.geolibre.app`, `ai.geolibre.app` | `src/lib/html-export.ts`, `whitebox-tool-url.ts`, `hooks/useProjectFileActions.ts`, the 16 locale files (share/sign-in texts) | A hosted web viewer, a project-sharing service, collaboration and an AI proxy. They are optional features the user must sign in to. | Host equivalents, or remove the features. |
| `evilgeolibre.app` | one security test | A deliberate look-alike domain used to prove a host check refuses it. | Keep. |

The deployment's own NAS mount point is a host setting (`GEOINT_MOSAIC_MOUNT_HOST_PATH` and related variables in `.env`); the code
and docs refer to it by variable, not by path.

Fixed on the way: `frontend/geoint/public/geolibre-runtime-config.js` was the only GeoLibre-named file. The page loads
`geoint-runtime-config.js` (and the Docker entrypoint writes that name), so plain builds got a 404; the file is now `geoint-runtime-config.js`.
