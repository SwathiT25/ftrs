/**
 * Moved to `@geoint/core` (frontend/geoint/packages/core/src/coordinates.ts) so
 * `@geoint/plugins`' on-map search box could use the same parser without a
 * wrong-direction dependency (plugins -> geoint-web isn't allowed; both
 * already depend on @geoint/core). Re-exported here unchanged so this
 * module's existing import path (`../../lib/coordinates`, from
 * SetViewDialog.tsx) keeps working.
 */
export { type LatLon, formatLatLon, parseLatLon } from "@geoint/core";
