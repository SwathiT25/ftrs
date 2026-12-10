import { useAppStore } from "@geoint/core";

/** Shared change-polygon symbology used by the map, review and timeline. */
export const CHANGE_POLYGON_COLOR = "#ef4444";
export const CHANGE_POLYGON_STYLE = {
  fillColor: CHANGE_POLYGON_COLOR,
  strokeColor: CHANGE_POLYGON_COLOR,
  fillOpacity: 0.55,
  strokeWidth: 1,
} as const;

/** How the layers of a change-detection result start out. One place, so the dialog, the assistant and the alert links agree. */
export const CD_LAYER_DEFAULTS = {
  /** Before / after imagery layers. */
  imageryOpacity: 1,
  /** The cloud and snow layers (the "Preprocess" group) keep full opacity. */
  cloudOpacity: 1,
  /** Each cloud / snow layer is switched on by itself; what keeps them off the map at first is the Preprocess GROUP, which starts off, so one click on it shows them all. */
  cloudVisible: true,
  /** The Preprocess group (all cloud and snow layers) starts off and collapsed. */
  preprocessGroupVisible: false,
  /** The before/after compare slider starts in the middle. */
  compareStart: 50,
} as const;

/** The name of the Layers-panel group that holds every cloud and snow layer of a result. */
export const PREPROCESS_GROUP_NAME = "Preprocess";

/** The look of the cloud and snow outlines: sky blue for cloud, fuchsia for snow (apart from each other, and from the red change). */
export const CLOUD_LAYER_STYLE = { fillColor: "#38bdf8", strokeColor: "#0284c7", fillOpacity: 0.45, strokeWidth: 1.5 } as const;
export const SNOW_LAYER_STYLE = { fillColor: "#d946ef", strokeColor: "#a21caf", fillOpacity: 0.4, strokeWidth: 1.5 } as const;

/** Full opacity, on by itself: the Preprocess group is what hides a freshly added cloud or snow layer (see {@link groupPreprocessLayers}). */
export function applyCloudDefaults(layerId: string): void {
  const store = useAppStore.getState();
  store.setLayerOpacity(layerId, CD_LAYER_DEFAULTS.cloudOpacity);
  store.setLayerVisibility(layerId, CD_LAYER_DEFAULTS.cloudVisible);
}

/**
 * Put the cloud and snow layers of a result into one group called "Preprocess", collapsed and switched OFF. Switching the group on shows them all;
 * each layer keeps its own switch inside. Returns the group's id, or ``null`` when there was nothing to group. Layers that are gone are skipped.
 * The layers must already sit next to each other (they are added under the change layer, one after the other), so the group stays in place.
 */
export function groupPreprocessLayers(layerIds: Array<string | null | undefined>): string | null {
  const store = useAppStore.getState();
  const existing = new Set(store.layers.map((layer) => layer.id));
  const ids = layerIds.filter((id): id is string => Boolean(id) && existing.has(id as string));
  if (ids.length === 0) return null;
  const groupId = store.addLayerGroup(PREPROCESS_GROUP_NAME, ids);
  useAppStore.getState().setLayerGroupVisibility(groupId, CD_LAYER_DEFAULTS.preprocessGroupVisible);
  const group = useAppStore.getState().layerGroups.find((g) => g.id === groupId);
  if (group && !group.collapsed) useAppStore.getState().toggleLayerGroupCollapsed(groupId);
  return groupId;
}

/** Remove the Preprocess group (not the layers: remove those first or let the group go with them). A group id that is gone is ignored. */
export function removePreprocessGroup(groupId: string | null | undefined): void {
  if (!groupId) return;
  const store = useAppStore.getState();
  if (store.layerGroups.some((g) => g.id === groupId)) store.removeLayerGroup(groupId, { removeChildren: true });
}

/**
 * Put these layers at the top of the Layers panel, in the given order (the first one is "Layer 1").
 * The panel lists the store's layers last-first, so the first id must end up last in the store.
 */
export function moveLayersToTop(layerIds: Array<string | null | undefined>): void {
  const ids = layerIds.filter((id): id is string => Boolean(id));
  for (let i = ids.length - 1; i >= 0; i -= 1) {
    const store = useAppStore.getState();
    store.moveLayer(ids[i], store.layers.length - 1);
  }
}

/**
 * Before/after imagery for the compare slider. In the middle both are fully visible (100%); moving towards either end fades the other
 * one out, so 0 shows only "before" and 100 only "after".
 */
export function compareOpacities(value: number): { before: number; after: number } {
  const ratio = Math.min(1, Math.max(0, value / 100));
  return { before: Math.min(1, 2 * (1 - ratio)), after: Math.min(1, 2 * ratio) };
}
