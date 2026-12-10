import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { useAppStore } from "@geoint/core";
import type { FeatureCollection } from "geojson";
import { CD_LAYER_DEFAULTS, PREPROCESS_GROUP_NAME, applyCloudDefaults, groupPreprocessLayers, removePreprocessGroup } from "./change-detection-layer-defaults";
import { mosaicTileTemplate, splitCloudGeoJson, splitSnowGeoJson } from "./assistant/cd-outputs-client";

const empty: FeatureCollection = { type: "FeatureCollection", features: [] };
const names = () => [...useAppStore.getState().layers].reverse().map((l) => l.name);          // the Layers panel lists the store last-first

beforeEach(() => useAppStore.getState().newProject?.());

test("cloud and snow layers form one Preprocess group that starts off and collapsed, between Change and the pictures", () => {
  const store = useAppStore.getState();
  const before = store.addImageOverlayLayer("Before · 1 Oct", { url: "x", coordinates: [[0, 1], [1, 1], [1, 0], [0, 0]] });
  const after = store.addImageOverlayLayer("After · 2 Oct", { url: "x", coordinates: [[0, 1], [1, 1], [1, 0], [0, 0]] });
  const change = useAppStore.getState().addGeoJsonLayer("Change", empty);
  // each goes just under the change: bottom first (snow before, snow after, cloud before, cloud after)
  const ids = (["Snow before", "Snow after", "Cloud before", "Cloud after"] as const).map((name) => useAppStore.getState().addGeoJsonLayer(name, empty, undefined, change));
  ids.forEach(applyCloudDefaults);
  // the pictures sit just under the lowest Preprocess layer, as in the review
  useAppStore.getState().moveLayer(before, 0);
  useAppStore.getState().moveLayer(after, 1);
  const groupId = groupPreprocessLayers(ids);
  assert.ok(groupId);
  const s = useAppStore.getState();
  const group = s.layerGroups.find((g) => g.id === groupId)!;
  assert.equal(group.name, PREPROCESS_GROUP_NAME);
  assert.equal(group.visible, false, "the group is off at first");
  assert.equal(group.collapsed, true, "and closed");
  assert.deepEqual(names(), ["Change", "Cloud after", "Cloud before", "Snow after", "Snow before", "After · 2 Oct", "Before · 1 Oct"]);
  for (const id of ids) {
    const layer = s.layers.find((l) => l.id === id)!;
    assert.equal(layer.groupId, groupId);
    assert.equal(layer.visible, CD_LAYER_DEFAULTS.cloudVisible, "each keeps its own switch on: the group is what hides them");
    assert.equal(layer.opacity, 1);
  }
});

test("a group of layers that are gone is not made, and removing one takes it away cleanly", () => {
  assert.equal(groupPreprocessLayers([null, undefined, "no-such-layer"]), null);
  const id = useAppStore.getState().addGeoJsonLayer("Cloud before", empty);
  const groupId = groupPreprocessLayers([id]);
  removePreprocessGroup(groupId);
  assert.equal(useAppStore.getState().layerGroups.length, 0);
  assert.equal(useAppStore.getState().layers.length, 0);
  removePreprocessGroup(groupId);                       // already gone: ignored
  removePreprocessGroup(null);
});

test("snow and cloud outlines are split by the picture each was found on", () => {
  const f = (props: Record<string, unknown>) => ({ type: "Feature" as const, properties: props, geometry: { type: "Point" as const, coordinates: [0, 0] } });
  const snow = { type: "FeatureCollection" as const, features: [f({ snow_side: "before" }), f({ snow_side: "after" }), f({ feature: "snow_after" }), f({ snow_side: "union" })] };
  const split = splitSnowGeoJson(snow);
  assert.equal(split.before.features.length, 1);
  assert.equal(split.after.features.length, 2);
  const cloud = { type: "FeatureCollection" as const, features: [f({ cloud_side: "before" }), f({ snow_side: "before" })] };
  assert.equal(splitCloudGeoJson(cloud).before.features.length, 1, "a snow outline is never taken for a cloud one");
});

test("a mosaic is shown as tiles only when the server says it can be; otherwise the whole picture is the way back", () => {
  assert.equal(mosaicTileTemplate({ source: "none" }), null);
  assert.equal(mosaicTileTemplate({ source: "tiles" }), null, "no template, no tiles");
  const url = mosaicTileTemplate({ source: "cut", url: "/mosaics/tiles/7/{z}/{x}/{y}?v=abc" });
  assert.ok(url?.endsWith("/mosaics/tiles/7/{z}/{x}/{y}?v=abc") && url.includes("{z}") && !url.includes(".png"));
});
