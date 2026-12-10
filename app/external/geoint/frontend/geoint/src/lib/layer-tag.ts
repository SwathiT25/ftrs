import type { GeoIntLayer } from "@geoint/core";

export type LayerTagTone = "ok" | "warn" | "info" | "muted";
export interface LayerTag { text: string; tone: LayerTagTone; title?: string }

/** A short label a module can put next to a layer's name in the Layers panel (``layer.metadata.tag``), e.g. a change percentage. */
export function layerTag(layer: Pick<GeoIntLayer, "metadata">): LayerTag | null {
  const raw = layer.metadata?.tag as Partial<LayerTag> | undefined;
  if (!raw || typeof raw.text !== "string" || !raw.text) return null;
  const tone: LayerTagTone = raw.tone === "ok" || raw.tone === "warn" || raw.tone === "info" ? raw.tone : "muted";
  return { text: raw.text.slice(0, 40), tone, title: typeof raw.title === "string" ? raw.title : undefined };
}

export const LAYER_TAG_CLASS: Record<LayerTagTone, string> = {
  ok: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
  warn: "bg-amber-500/15 text-amber-700 dark:text-amber-300",
  info: "bg-sky-500/15 text-sky-700 dark:text-sky-300",
  muted: "bg-muted text-muted-foreground",
};
