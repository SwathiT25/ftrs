/**
 * A tiny external-store "expand the Layers panel" signal.
 *
 * Actions elsewhere in the app (e.g. the Assistant's "View before/after
 * imagery") add layers to the store, but that alone doesn't make them visible
 * if the Layers panel is currently collapsed to its rail, or Trend Analysis
 * is occupying the shared left-sidebar surface instead. `LayerPanel` (and,
 * via its controlled-collapse plumbing, `SharedSidebar`) subscribes to this
 * signal and expands itself whenever it fires, so callers just need
 * `requestLayersPanelExpand()` without reaching into either panel's internal
 * collapse state.
 */
let version = 0;
const listeners = new Set<() => void>();

export function requestLayersPanelExpand(): void {
  version += 1;
  for (const listener of listeners) listener();
}

export function getLayersPanelExpandVersion(): number {
  return version;
}

export function subscribeLayersPanelExpand(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
