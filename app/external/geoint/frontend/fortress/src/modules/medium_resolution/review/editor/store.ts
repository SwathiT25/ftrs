import { useSyncExternalStore } from "react";
import type { FeatureCollection } from "geojson";
import { useAppStore } from "@geoint/core";
import { ensureCorrectionLayer, ensureTargetLayer } from "../layers";
import { getReview } from "../store";
import { initEditor, toDisplayCollection, toFeatureCollection, type EditorState } from "./state";

let state: EditorState | null = null;
let editing: string | null = null;           // which outline the editor holds (its target and result)
let showDeleted: boolean | string = false;                       // deleted shapes (and the outlines of reshaped ones) are shown on the map only on request
let submitted: { sampleId: string; decision: string; at: number } | null = null;
const listeners = new Set<() => void>();
const notify = () => { for (const l of listeners) l(); };
const subscribe = (l: () => void) => { listeners.add(l); return () => listeners.delete(l); };

export const subscribeEditor = subscribe;
export const getEditor = (): EditorState | null => state;
export const useEditor = (): EditorState | null => useSyncExternalStore(subscribe, getEditor, getEditor);
export const getSubmitted = () => submitted;
/** The person has drawn or changed shapes that were not saved yet. */
export const hasUnsavedEdits = (): boolean => Boolean(state && state.past.length > 0 && !submitted);
export const useSubmitted = () => useSyncExternalStore(subscribe, getSubmitted, getSubmitted);
export const markSubmitted = (sampleId: string, decision: string): void => { submitted = { sampleId, decision, at: Date.now() }; notify(); };
export const getShowDeleted = (): boolean | string => showDeleted;
export const useShowDeleted = (): boolean | string => useSyncExternalStore(subscribe, getShowDeleted, getShowDeleted);

/**
 * Put the editor's shapes on the map. While the change outlines are being corrected the editor's own layer is the only one shown, so a
 * deleted shape is really gone and every shape keeps its class colour; the model's original outlines stay in the result, not on the map.
 */
export function refreshEditorLayers(): void {
  if (!state) return;
  if (getReview().target === "change") {
    ensureCorrectionLayer(toDisplayCollection(state, showDeleted), "Correction · draft");
    const original = getReview().layers.change;
    if (original) useAppStore.getState().setLayerVisibility(original, false);
  } else ensureTargetLayer(getReview().target, toFeatureCollection(state));
}

/** Show every deleted shape on the map (true), only one of them (its id), or none (false). */
export function setShowDeleted(on: boolean | string): void {
  if (showDeleted === on) return;
  showDeleted = on;
  refreshEditorLayers();
  notify();
}

/** Begin editing the polygons the model drew (or an empty set when it drew none). Called when the Edit tab opens. */
export function startEditor(fc: FeatureCollection, id: string = "change"): void {
  if (state && editing === id) return;
  state = initEditor(fc);
  editing = id;
  submitted = null;
  showDeleted = false;
  notify();
}
export function stopEditor(): void { showDeleted = false; state = null; editing = null; submitted = null; notify(); }

/** Apply a change. When the shapes changed, the map's change layer follows at once so the Layers panel and the map agree. */
export function dispatch(fn: (s: EditorState) => EditorState): void {
  if (!state) return;
  const before = state.features;
  state = fn(state);
  if (state.features !== before) {
    submitted = null;                                       // edited since the last submission
    refreshEditorLayers();
  }
  notify();
}

export const reviewHasPolygonsLayer = (): boolean => Boolean(getReview().layers.change);
