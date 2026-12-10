import type { GeoIntLayer, LayerGroup, MapViewState } from "@geoint/core";

export interface WorkspaceSnapshot {
  layers: GeoIntLayer[];
  layerGroups: LayerGroup[];
  selectedLayerId: string | null;
  selectedFeatureId: string | null;
  selectedFeatureIds: string[];
  basemapStyleUrl: string;
  mapView: MapViewState;
  openExtraId: string | null;
  rightPanelId: string | null;
  assistantOpen?: boolean;
}

export interface StoreLikeState {
  layers: GeoIntLayer[];
  layerGroups: LayerGroup[];
  selectedLayerId: string | null;
  selectedFeatureId: string | null;
  selectedFeatureIds: string[];
  basemapStyleUrl: string;
  mapView: MapViewState;
}

/**
 * Capture the active workspace's layers, groups, selection, basemap, camera, and
 * left-rail panel state so switching workspaces leaves it intact for return.
 */
export function captureWorkspaceSnapshot(
  storeState: StoreLikeState,
  uiState: { openExtraId: string | null; rightPanelId: string | null; assistantOpen?: boolean; liveView?: Partial<MapViewState> | null },
): WorkspaceSnapshot {
  const mapView: MapViewState = uiState.liveView
    ? {
        ...storeState.mapView,
        center: uiState.liveView.center ?? storeState.mapView.center,
        zoom: uiState.liveView.zoom ?? storeState.mapView.zoom,
        pitch: uiState.liveView.pitch ?? storeState.mapView.pitch,
        bearing: uiState.liveView.bearing ?? storeState.mapView.bearing,
      }
    : storeState.mapView;
  return {
    layers: [...storeState.layers],
    layerGroups: [...storeState.layerGroups],
    selectedLayerId: storeState.selectedLayerId,
    selectedFeatureId: storeState.selectedFeatureId,
    selectedFeatureIds: [...storeState.selectedFeatureIds],
    basemapStyleUrl: storeState.basemapStyleUrl,
    mapView,
    openExtraId: uiState.openExtraId,
    rightPanelId: uiState.rightPanelId,
    assistantOpen: Boolean(uiState.assistantOpen),
  };
}

/**
 * Produce the next store patch when entering `target`: restore a saved snapshot
 * cleanly or start from a blank layer/group slate with zero leaks from the previous workspace.
 */
export function workspaceStorePatch(snapshot: WorkspaceSnapshot | null | undefined): Pick<
  StoreLikeState,
  "layers" | "layerGroups" | "selectedLayerId" | "selectedFeatureId" | "selectedFeatureIds"
> & { mapView?: MapViewState } {
  if (!snapshot) {
    return {
      layers: [],
      layerGroups: [],
      selectedLayerId: null,
      selectedFeatureId: null,
      selectedFeatureIds: [],
    };
  }
  return {
    layers: [...snapshot.layers],
    layerGroups: [...snapshot.layerGroups],
    selectedLayerId: snapshot.selectedLayerId,
    selectedFeatureId: snapshot.selectedFeatureId,
    selectedFeatureIds: [...snapshot.selectedFeatureIds],
    mapView: snapshot.mapView,
  };
}
