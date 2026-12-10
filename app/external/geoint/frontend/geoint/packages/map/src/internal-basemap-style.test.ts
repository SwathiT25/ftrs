import assert from "node:assert/strict";
import test from "node:test";
import { resolveInternalBasemapFallback } from "./internal-basemap-style";

test("internal basemap ids resolve to a concrete fallback instead of reaching fetch", () => {
  const fallbackStyle = { version: 8, sources: { imagery: { type: "raster" } } };
  for (const styleUrl of [
    "geoint://esri-satellite",
    "geoint://planetary-missing",
    " geoint://stale-style ",
  ]) {
    assert.equal(resolveInternalBasemapFallback(styleUrl, () => fallbackStyle), fallbackStyle);
  }
});

test("external style URLs are left for MapLibre to load", () => {
  let fallbackCalled = false;
  const resolved = resolveInternalBasemapFallback("https://example.test/style.json", () => {
    fallbackCalled = true;
    return {};
  });

  assert.equal(resolved, null);
  assert.equal(fallbackCalled, false);
});
