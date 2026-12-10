import assert from "node:assert/strict";
import { test } from "node:test";
import { getOsmLiveServerTileUrl } from "./runtime-env";

test("the OSM server is used as PNG tiles, light and dark", () => {
  const env = { VITE_OSM_LIVE_SERVER_BASE_URL: "http://osm.example:8091/" };
  assert.equal(getOsmLiveServerTileUrl("light", env), "http://osm.example:8091/styles/basic-preview/{z}/{x}/{y}.png");
  assert.equal(getOsmLiveServerTileUrl("dark", env), "http://osm.example:8091/styles/dark-preview/{z}/{x}/{y}.png");
});

test("an explicit style URL is turned into its tile template, and nothing configured gives nothing", () => {
  assert.equal(getOsmLiveServerTileUrl("dark", { VITE_OSM_LIVE_SERVER_DARK_STYLE_URL: "https://x/y/style.json" }), "https://x/y/{z}/{x}/{y}.png");
  assert.equal(getOsmLiveServerTileUrl("light", {}), undefined);
});
