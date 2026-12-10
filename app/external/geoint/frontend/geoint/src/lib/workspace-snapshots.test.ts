import assert from "node:assert/strict";
import test from "node:test";
import { captureWorkspaceSnapshot, workspaceStorePatch } from "./workspace-snapshots";

const baseView = { center: [78, 22] as [number, number], zoom: 5, pitch: 0, bearing: 0 };

test("workspaceStorePatch isolates fresh entry and restores MRS snapshot intact", () => {
  const mrsLayer = { id: "change-1", name: "Change - 11-11-2026" } as never;
  const mrsGroup = { id: "grp-pre", name: "Preprocess" } as never;
  const snap = captureWorkspaceSnapshot(
    {
      layers: [mrsLayer],
      layerGroups: [mrsGroup],
      selectedLayerId: "change-1",
      selectedFeatureId: "f-1",
      selectedFeatureIds: ["f-1"],
      basemapStyleUrl: "geoint://osm-standard",
      mapView: baseView,
    },
    {
      openExtraId: null,
      rightPanelId: null,
      liveView: { center: [80.2, 34.1], zoom: 13 },
    },
  );
  assert.equal(snap.layers.length, 1);
  assert.deepEqual(snap.mapView.center, [80.2, 34.1]);
  assert.equal(snap.mapView.zoom, 13);

  // First visit to nightlight sees zero MRS layers/groups
  const freshNightlight = workspaceStorePatch(null);
  assert.deepEqual(freshNightlight, {
    layers: [],
    layerGroups: [],
    selectedLayerId: null,
    selectedFeatureId: null,
    selectedFeatureIds: [],
  });

  // Returning to imagery restores MRS layers, selection, and Dingxin viewport without mutation
  const backToMrs = workspaceStorePatch(snap);
  assert.equal(backToMrs.layers.length, 1);
  assert.equal((backToMrs.layers[0] as { id: string }).id, "change-1");
  assert.equal(backToMrs.layerGroups.length, 1);
  assert.equal(backToMrs.selectedLayerId, "change-1");
  assert.equal(backToMrs.selectedFeatureId, "f-1");
  assert.equal(backToMrs.mapView?.zoom, 13);
});
