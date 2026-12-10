import {
  BLANK_BASEMAP,
  COMPOSITE_BASEMAP_PREFIX,
  OSM_DARK_BASEMAP_SENTINEL,
  OSM_STANDARD_BASEMAP_SENTINEL,
  useAppStore,
} from "@geoint/core";
import {
  Button,
  cn,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  Input,
  Label,
} from "@geoint/ui";
import type { FormEvent } from "react";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { isOfflineBasemapSentinel, type ProtomapsFlavor } from "@geoint/map";
import { useActiveCustomer, useCustomerSlot } from "../../modules/registry";

const CUSTOM_CHOICE = "__custom__";
const OFFLINE_CHOICE = "__offline__";
const CUSTOM_URL_STORAGE_KEY = "geoint.basemapPicker.customUrl";
const CUSTOM_FLAVOR_STORAGE_KEY = "geoint.basemapPicker.customFlavor";

type BaseId = "osm-standard" | "osm-dark";

const BASES: Array<{ id: BaseId; name: string; sentinel: string }> = [
  { id: "osm-standard", name: "OpenStreetMap Light", sentinel: OSM_STANDARD_BASEMAP_SENTINEL },
  { id: "osm-dark", name: "OpenStreetMap Dark", sentinel: OSM_DARK_BASEMAP_SENTINEL },
];

const ESRI_OVERLAY = { id: "esri-satellite", name: "ESRI Satellite" } as const;

function readStoredCustomUrl(): string {
  try { return localStorage.getItem(CUSTOM_URL_STORAGE_KEY) ?? ""; } catch { return ""; }
}
function readStoredCustomFlavor(): ProtomapsFlavor {
  try {
    const stored = localStorage.getItem(CUSTOM_FLAVOR_STORAGE_KEY);
    if (stored === "light" || stored === "dark" || stored === "white" || stored === "grayscale" || stored === "black") return stored;
  } catch { /* ignore */ }
  return "light";
}

function parseComposite(styleUrl: string): { base: BaseId; overlays: string[] } | null {
  if (!styleUrl.startsWith(COMPOSITE_BASEMAP_PREFIX)) return null;
  const params = new URLSearchParams(styleUrl.slice("geoint://composite?".length));
  const rawBase = (params.get("base") || "osm-standard").trim();
  const base: BaseId = rawBase === "osm-dark" ? "osm-dark" : "osm-standard";
  const overlays = (params.get("overlays") || "").split(",").map((s) => s.trim()).filter(Boolean);
  return { base, overlays };
}

function buildComposite(base: BaseId, overlays: string[]): string {
  const seen = new Set<string>();
  const unique = overlays.filter((o) => { const v = o.trim(); if (!v || seen.has(v)) return false; seen.add(v); return true; });
  return `${COMPOSITE_BASEMAP_PREFIX}base=${encodeURIComponent(base)}&overlays=${encodeURIComponent(unique.join(","))}`;
}

function PresetButton({ name, selected, onSelect }: { name: string; selected: boolean; onSelect: () => void }) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      className={cn(
        "flex min-h-10 items-center justify-center rounded-md border px-3 py-1.5 text-center text-sm font-medium leading-tight transition-colors",
        "hover:bg-accent hover:text-accent-foreground",
        selected
          ? "border-primary bg-primary text-primary-foreground hover:bg-primary hover:text-primary-foreground"
          : "border-input bg-background",
      )}
      onClick={onSelect}
    >
      {name}
    </button>
  );
}

interface BasemapPickerDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function BasemapPickerDialog({ open, onOpenChange }: BasemapPickerDialogProps) {
  const { t } = useTranslation();
  const basemapStyleUrl = useAppStore((s) => s.basemapStyleUrl);
  const setBasemapStyleUrl = useAppStore((s) => s.setBasemapStyleUrl);
  const activeCustomer = useActiveCustomer();
  const osmEsriOnly = activeCustomer?.chrome?.basemaps === "osm-esri";
  const BasemapExtras = useCustomerSlot("basemap.extras");

  const [readyExtras, setReadyExtras] = useState<Set<string>>(new Set());
  useEffect(() => {
    const extras = activeCustomer?.extraBasemaps ?? [];
    if (!extras.length) return;
    let live = true;
    void Promise.all(extras.map(async (b) => {
      try {
        const r = await fetch(b.styleUrl, { credentials: "same-origin" });
        const style = r.ok ? await r.json() as { sources?: Record<string, unknown> } : null;
        return { id: b.id, ok: Boolean(style && Object.keys(style.sources ?? {}).length) };
      } catch { return { id: b.id, ok: false }; }
    })).then((rows) => { if (live) setReadyExtras(new Set(rows.filter((r) => r.ok).map((r) => r.id))); });
    return () => { live = false; };
  }, [activeCustomer?.extraBasemaps]);

  const sentinelOverlays = useMemo(() => {
    const extras = (activeCustomer?.extraBasemaps ?? []).filter((b) => readyExtras.has(b.id));
    return extras.map((b) => ({ id: b.id, name: b.name, value: b.styleUrl }));
  }, [activeCustomer?.extraBasemaps, readyExtras]);

  const composite = useMemo(() => parseComposite(basemapStyleUrl), [basemapStyleUrl]);
  const activeBase: BaseId = composite?.base
    ?? (basemapStyleUrl === OSM_DARK_BASEMAP_SENTINEL ? "osm-dark" : "osm-standard");
  const activeOverlays = useMemo(() => {
    if (composite) return new Set(composite.overlays);
    // Legacy single selection -> represent as overlay/base for highlighting.
    if (basemapStyleUrl === ESRI_OVERLAY.id || basemapStyleUrl.includes("esri-satellite")) return new Set([ESRI_OVERLAY.id]);
    return new Set<string>();
  }, [composite, basemapStyleUrl]);

  const isCustom = !composite && basemapStyleUrl !== BLANK_BASEMAP && !isOfflineBasemapSentinel(basemapStyleUrl)
    && !BASES.some((b) => b.sentinel === basemapStyleUrl);

  const [customUrl, setCustomUrl] = useState("");
  const [customFlavor, setCustomFlavor] = useState<ProtomapsFlavor>("light");
  useEffect(() => {
    if (!open) return;
    setCustomUrl(isCustom ? basemapStyleUrl : readStoredCustomUrl());
    setCustomFlavor(readStoredCustomFlavor());
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const customStyleUrl = customUrl.trim();
  const isCustomUrlValid = useMemo(() => {
    if (!customStyleUrl) return false;
    try { const u = new URL(customStyleUrl); return u.protocol === "http:" || u.protocol === "https:" || u.protocol === "pmtiles:"; } catch { return false; }
  }, [customStyleUrl]);

  const setBase = (base: BaseId) => {
    const overlays = Array.from(activeOverlays);
    setBasemapStyleUrl(buildComposite(base, overlays));
  };

  const toggleOverlay = (overlayValue: string) => {
    const current = composite?.overlays ?? Array.from(activeOverlays);
    const exists = current.includes(overlayValue);
    const next = exists ? current.filter((o) => o !== overlayValue) : [...current, overlayValue];
    setBasemapStyleUrl(buildComposite(activeBase, next));
  };

  const applyCustom = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!isCustomUrlValid) return;
    try {
      localStorage.setItem(CUSTOM_URL_STORAGE_KEY, customStyleUrl);
      localStorage.setItem(CUSTOM_FLAVOR_STORAGE_KEY, customFlavor);
    } catch { /* ignore */ }
    setBasemapStyleUrl(customStyleUrl);
    onOpenChange(false);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle>{t("basemapPicker.title")}</DialogTitle>
          <DialogDescription>
            OSM static base by default. Select one or more overlays above it (ESRI/Sentinel) for multi-basemap view.
          </DialogDescription>
        </DialogHeader>

        <form className="space-y-5" onSubmit={applyCustom}>
          <div className="space-y-2">
            <p className="text-xs font-medium text-muted-foreground">Base map (OSM static)</p>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
              {BASES.map((b) => (
                <PresetButton
                  key={b.id}
                  name={b.name}
                  selected={activeBase === b.id && !isCustom && basemapStyleUrl !== BLANK_BASEMAP && !isOfflineBasemapSentinel(basemapStyleUrl)}
                  onSelect={() => setBase(b.id)}
                />
              ))}
              {!osmEsriOnly && <PresetButton name="Blank" selected={basemapStyleUrl === BLANK_BASEMAP} onSelect={() => setBasemapStyleUrl(BLANK_BASEMAP)} />}
            </div>
          </div>

          <div className="space-y-2">
            <p className="text-xs font-medium text-muted-foreground">Satellite overlays</p>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
              <PresetButton
                name="ESRI Satellite"
                selected={activeOverlays.has(ESRI_OVERLAY.id)}
                onSelect={() => toggleOverlay(ESRI_OVERLAY.id)}
              />
              {sentinelOverlays.map((b) => (
                <PresetButton
                  key={b.id}
                  name={b.name}
                  selected={activeOverlays.has(b.value) || activeOverlays.has(b.id)}
                  onSelect={() => toggleOverlay(b.value)}
                />
              ))}
            </div>
            <p className="text-[11px] text-muted-foreground">
              Select one or more overlays. The most recently turned-on overlay appears on top.
            </p>
          </div>

          {BasemapExtras ? <BasemapExtras onClose={() => onOpenChange(false)} /> : null}

          {!osmEsriOnly && (
            <div className="space-y-2 border-t pt-4">
              <Label htmlFor="basemap-picker-custom-url">{t("newProject.customUrlButton")}</Label>
              <div className="flex gap-2">
                <Input
                  id="basemap-picker-custom-url"
                  type="text"
                  inputMode="url"
                  placeholder="https://example.com/style.json"
                  value={customUrl}
                  onChange={(event) => setCustomUrl(event.target.value)}
                />
                <Button type="submit" disabled={!isCustomUrlValid}>
                  {t("basemapPicker.applyCustom")}
                </Button>
              </div>
              {customStyleUrl && !isCustomUrlValid ? (
                <p className="text-xs text-destructive">{t("basemapPicker.invalidUrl")}</p>
              ) : null}
            </div>
          )}
        </form>
      </DialogContent>
    </Dialog>
  );
}
