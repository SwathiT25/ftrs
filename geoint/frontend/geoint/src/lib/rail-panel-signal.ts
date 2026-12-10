/**
 * Lets code outside the shell open (or close) one of a customer's left-rail panels, e.g. an alert link or the assistant opening the review
 * editor. ``DesktopShell`` subscribes and sets the panel that claims the shared sidebar; ``null`` hands the sidebar back to Layers.
 */
const listeners = new Set<(id: string | null) => void>();

export function requestRailPanel(id: string | null): void {
  for (const listener of listeners) listener(id);
}

/** Another page (Administration) can ask for a panel to be open when the map screen loads: the wish is kept in sessionStorage across the page load and read once. */
const KEY = "geoint.openRailPanel";

export function subscribeRailPanel(listener: (id: string | null) => void): () => void {
  listeners.add(listener);
  try { const id = sessionStorage.getItem(KEY); if (id) { sessionStorage.removeItem(KEY); listener(id); } } catch { /* storage is blocked: nothing was waiting */ }
  return () => listeners.delete(listener);
}
