import assert from "node:assert/strict";
import test from "node:test";
import { shortSource } from "./source-label";

test("a long file path shows its last two parts, the full path is kept", () => {
  const r = shortSource("/mnt/nas/Team/Live Ingestion/changes/Mugu_2026-09-25_2026-09-27_mccanet.geojson");
  assert.equal(r.short, "…/changes/Mugu_2026-09-25_2026-09-27_mccanet.geojson");
  assert.ok(r.full.startsWith("/mnt/nas"));
});
test("a URL shows the host and the file", () => {
  assert.equal(shortSource("https://tiles.example.com/a/b/c/tile.pmtiles?x=1").short, "tiles.example.com/…/tile.pmtiles");
});
test("short values and Windows paths", () => {
  assert.equal(shortSource("roads.geojson").short, "roads.geojson");
  assert.equal(shortSource("C:\\data\\gis\\roads.shp").short, "…/gis/roads.shp");
  assert.equal(shortSource("").short, "");
});
