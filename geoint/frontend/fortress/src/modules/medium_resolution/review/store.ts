import { useSyncExternalStore } from "react";
import type { MapController } from "@geoint/map";
import type { EditTarget, PartLoad, ReviewKey, ReviewManifest } from "./types";

export type LayerKey = "change" | "correction" | "cloudBefore" | "cloudAfter" | "snowBefore" | "snowAfter" | "before" | "after";

/** The cloud and snow layers: the ones that live in the "Preprocess" group. */
export const PREPROCESS_KEYS: readonly LayerKey[] = ["cloudBefore", "cloudAfter", "snowBefore", "snowAfter"];

export interface ReviewState {
  phase: "idle" | "loading" | "ready" | "error";
  error: string | null;
  key: ReviewKey | null;
  source: "alert" | "assistant" | "other";
  manifest: ReviewManifest | null;
  parts: Record<"change" | "cloud" | "before" | "after", PartLoad>;
  /** Browser-ready pictures for the alert/assistant review stack, ordered After then Before. */
  imageryPreview: { before: string | null; after: string | null };
  layers: Partial<Record<LayerKey, string>>;
  /** The Layers-panel group "Preprocess" that holds every cloud and snow layer of this result (off at first). */
  preprocessGroup: string | null;
  visible: Record<LayerKey, boolean>;
  tab: "layers" | "edit";
  /** Which outline the editor is correcting. */
  target: EditTarget;
  collapsed: boolean;
}

export const INITIAL: ReviewState = {
  phase: "idle", error: null, key: null, source: "alert", manifest: null,
  parts: { change: "idle", cloud: "idle", before: "idle", after: "idle" }, imageryPreview: { before: null, after: null },
  layers: {}, preprocessGroup: null, visible: { change: true, correction: true, cloudBefore: true, cloudAfter: true, snowBefore: true, snowAfter: true, before: true, after: true }, tab: "layers", target: "change", collapsed: false,
};

let state: ReviewState = INITIAL;
const listeners = new Set<() => void>();
let controller: React.RefObject<MapController | null> | null = null;

export const getReview = (): ReviewState => state;
export function setReview(patch: Partial<ReviewState> | ((s: ReviewState) => Partial<ReviewState>)): void {
  const next = typeof patch === "function" ? patch(state) : patch;
  state = { ...state, ...next };
  for (const l of listeners) l();
}
export function resetReview(): void { state = INITIAL; for (const l of listeners) l(); }
const subscribe = (l: () => void) => { listeners.add(l); return () => listeners.delete(l); };
export const useReview = (): ReviewState => useSyncExternalStore(subscribe, getReview, getReview);

/** The dock registers the map here so anything (an alert link, the assistant) can open a review without carrying the map around. */
export function registerMap(ref: React.RefObject<MapController | null> | null): void { controller = ref; }
export const getMapController = (): MapController | null => controller?.current ?? null;
