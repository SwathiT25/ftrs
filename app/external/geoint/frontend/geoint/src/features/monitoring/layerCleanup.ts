import { useAppStore } from "@geoint/core";
import { askConfirm } from "../../lib/confirm-ask";

/** What the question says: how many layers are on the map, and that the earlier comparisons stay in the Processing history. */
export function cleanupMessage(count: number): string {
  const what = count === 1 ? "1 layer is" : `${count} layers are`;
  return `${what} on the map (the layers of earlier comparisons and anything else you added).\n\nRemove them so this result is easy to see? Earlier comparisons stay in the Processing history for a few days, where you can open them again.`;
}

/** Before a new Processing result is shown: when the map already has layers, ask whether to remove them all so the result stands out. Resolves to true when they were removed.
 *  The basemap is not a layer and always stays. Asked once per result; "Keep them" leaves everything as it is. */
export async function offerLayerCleanup(): Promise<boolean> {
  const layers = useAppStore.getState().layers;
  if (layers.length === 0) return false;
  const yes = await askConfirm({ title: "Clear the map before showing this result?", message: cleanupMessage(layers.length), confirmLabel: "Remove all layers", cancelLabel: "Keep them" });
  if (!yes) return false;
  const store = useAppStore.getState();
  for (const layer of [...store.layers]) store.removeLayer(layer.id);
  return true;
}
