import { type GeoIntLayer, useAppStore } from "@geoint/core";
import { RASTER_SOURCE_KIND } from "@geoint/plugins";
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  Input,
  Label,
  Select,
  Textarea,
} from "@geoint/ui";
import { ChevronDown, ChevronRight, Info, Palette, RotateCcw, Settings2 } from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { shortSource } from "../../lib/source-label";
import { rasterExportUrl } from "../../lib/raster-export";
import { readRasterInfo, type RasterInfo } from "../../lib/raster-info";
import {
  DEFAULT_RASTER_STATE,
  RasterSymbologySection,
} from "./RasterSymbologySection";

interface LayerPropertiesDialogProps {
  layer: GeoIntLayer | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onApply: (patch: Partial<GeoIntLayer>) => void;
  onOpenStyleEditor?: () => void;
}

function textMetadata(metadata: Record<string, unknown>, key: string): string {
  const value = metadata[key];
  if (Array.isArray(value)) return value.map(String).join(", ");
  return typeof value === "string" ? value : "";
}

function displayValue(value: unknown): string {
  if (value === undefined || value === null || value === "") return "—";
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  try {
    return JSON.stringify(value);
  } catch {
    return "—";
  }
}

function metadataWithText(
  source: Record<string, unknown>,
  key: string,
  value: string,
): Record<string, unknown> {
  const next = { ...source };
  if (value.trim()) next[key] = value.trim();
  else delete next[key];
  return next;
}

/**
 * The web equivalent of QGIS' common Layer Properties dialog.
 *
 * Provider-specific editors remain in their existing dedicated panels. This
 * dialog owns the common, reversible layer settings and descriptive metadata;
 * source URI, provider and CRS are intentionally displayed as facts rather
 * than pretending a text edit can safely reproject/render a dataset.
 */
type PropertiesTab = "information" | "symbology";
type RasterDisplaySettings = {
  blendMode: string;
  invert: boolean;
  grayscale: "off" | "luma" | "lightness";
  colorize: boolean;
  colorizeColor: string;
  colorizeStrength: number;
  resamplingIn: string;
  resamplingOut: string;
  oversampling: number;
  earlyResampling: boolean;
};

const DEFAULT_RASTER_DISPLAY_SETTINGS: RasterDisplaySettings = {
  blendMode: "normal",
  invert: false,
  grayscale: "off",
  colorize: false,
  colorizeColor: "#4f8cff",
  colorizeStrength: 100,
  resamplingIn: "nearest",
  resamplingOut: "nearest",
  oversampling: 2,
  earlyResampling: false,
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isRasterLayer(layer: GeoIntLayer): boolean {
  return (
    layer.type === "raster" ||
    layer.type === "cog" ||
    layer.metadata.sourceKind === RASTER_SOURCE_KIND ||
    layer.metadata.tileType === "raster"
  );
}

/** A picture layer that carries its own legend (`metadata.legend`, e.g. night light): its symbology is that legend. */
function pictureLegend(layer: GeoIntLayer): { title: string; items: { label: string; color: string }[] } | null {
  const l = layer.metadata?.legend as { title?: unknown; items?: unknown } | undefined;
  if (!l || !Array.isArray(l.items)) return null;
  const items = l.items.filter((i): i is { label: string; color: string } => isRecord(i) && typeof i.label === "string" && typeof i.color === "string");
  return items.length ? { title: typeof l.title === "string" ? l.title : layer.name, items } : null;
}

function numberValue(...values: unknown[]): number | null {
  for (const value of values) {
    if (typeof value === "number" && Number.isFinite(value)) return value;
  }
  return null;
}

function arrayValue(...values: unknown[]): unknown[] | null {
  for (const value of values) {
    if (Array.isArray(value) && value.length > 0) return value;
  }
  return null;
}

function formatExtent(value: unknown): string {
  if (!Array.isArray(value) || value.length < 4) return displayValue(value);
  return value
    .slice(0, 4)
    .map((part) => (typeof part === "number" ? part.toFixed(6).replace(/0+$/, "").replace(/\.$/, "") : String(part)))
    .join(", ");
}

function formatPixelSize(value: unknown): string {
  if (!Array.isArray(value) || value.length < 2) return displayValue(value);
  return `${displayValue(value[0])} × ${displayValue(value[1])}`;
}

function extentPart(value: unknown, index: number): string {
  return Array.isArray(value) && value.length > index ? displayValue(value[index]) : "—";
}

function readDisplaySettings(layer: GeoIntLayer): RasterDisplaySettings {
  const raw = layer.metadata.rasterRenderSettings;
  return { ...DEFAULT_RASTER_DISPLAY_SETTINGS, ...(isRecord(raw) ? raw : {}) } as RasterDisplaySettings;
}

function Section({
  title,
  children,
  defaultOpen = true,
}: {
  title: string;
  children: ReactNode;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section className="overflow-hidden rounded-md border border-border/70 bg-background">
      <button
        type="button"
        className="flex w-full items-center gap-2 border-b border-border/60 bg-muted/25 px-3 py-2 text-start text-[11px] font-semibold uppercase tracking-[0.12em] hover:bg-muted/45"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
      >
        {open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
        {title}
      </button>
      {open ? <div className="space-y-3 p-3">{children}</div> : null}
    </section>
  );
}

/** The source of a layer: a short readable name, the full path on hover and behind "Show full path". */
function SourceValue({ value }: { value: string }) {
  const [open, setOpen] = useState(false);
  if (value === "—") return <>—</>;
  const { short, full } = shortSource(value);
  return (
    <span className="block min-w-0">
      <span className="block truncate" title={full} data-testid="source-short">{short}</span>
      {short !== full && (
        <button type="button" className="text-[11px] font-normal text-muted-foreground underline underline-offset-2 hover:text-foreground" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
          {open ? "Hide full path" : "Show full path"}
        </button>
      )}
      {open && <span className="mt-1 block select-all break-all rounded bg-muted/60 p-1.5 font-mono text-[11px] font-normal" data-testid="source-full">{full}</span>}
    </span>
  );
}

function PropertyRow({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="grid min-w-0 grid-cols-[8.5rem_minmax(0,1fr)] items-start gap-3 border-b border-border/40 py-2 last:border-b-0">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-words text-xs font-medium">{value}</dd>
    </div>
  );
}

function RangeControl({
  id,
  label,
  value,
  min,
  max,
  step,
  suffix,
  onChange,
}: {
  id: string;
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  suffix?: string;
  onChange: (value: number) => void;
}) {
  return (
    <div className="grid grid-cols-[7.5rem_minmax(0,1fr)_6.5rem] items-center gap-3">
      <Label htmlFor={id} className="text-xs font-normal">{label}</Label>
      <input id={id} className="h-1.5 w-full cursor-pointer accent-primary" type="range" min={min} max={max} step={step} value={value} onChange={(event) => onChange(Number(event.target.value))} />
      <div className="flex items-center gap-1">
        <Input className="h-8 min-w-0 text-right text-xs" type="number" min={min} max={max} step={step} value={value} onChange={(event) => onChange(Number(event.target.value))} aria-label={`${label} value`} />
        {suffix ? <span className="text-xs text-muted-foreground">{suffix}</span> : null}
      </div>
    </div>
  );
}

function RasterRenderingControls({ layer }: { layer: GeoIntLayer }) {
  const setLayerStyle = useAppStore((state) => state.setLayerStyle);
  const updateLayer = useAppStore((state) => state.updateLayer);
  const settings = readDisplaySettings(layer);
  const brightness = Math.round(((layer.style.rasterBrightnessMin + layer.style.rasterBrightnessMax) / 2) * 100 - 50);
  const setSettings = (patch: Partial<RasterDisplaySettings>) =>
    updateLayer(layer.id, { metadata: { ...layer.metadata, rasterRenderSettings: { ...settings, ...patch } } });

  return (
    <>
      <div className="grid grid-cols-[7.5rem_minmax(0,1fr)] items-center gap-3">
        <Label className="text-xs font-normal">Blending mode</Label>
        <Select value={settings.blendMode} onChange={(event) => setSettings({ blendMode: event.target.value })}>
          <option value="normal">Normal</option><option value="multiply">Multiply</option><option value="screen">Screen</option><option value="overlay">Overlay</option><option value="darken">Darken</option><option value="lighten">Lighten</option>
        </Select>
      </div>
      <RangeControl id="raster-brightness" label="Brightness" value={brightness} min={-50} max={50} step={1} onChange={(value) => {
        const shift = value / 100;
        setLayerStyle(layer.id, { rasterBrightnessMin: Math.max(0, Math.min(1, shift)), rasterBrightnessMax: Math.max(0, Math.min(1, 1 + shift)) });
      }} />
      <RangeControl id="raster-contrast" label="Contrast" value={Math.round(layer.style.rasterContrast * 100)} min={-100} max={100} step={1} onChange={(value) => setLayerStyle(layer.id, { rasterContrast: value / 100 })} />
      <RangeControl id="raster-gamma" label="Gamma" value={Number((Number(layer.metadata.rasterGamma) || 1).toFixed(2))} min={0.1} max={5} step={0.05} onChange={(value) => updateLayer(layer.id, { metadata: { ...layer.metadata, rasterGamma: value } })} />
      <RangeControl id="raster-saturation" label="Saturation" value={Math.round(layer.style.rasterSaturation * 100)} min={-100} max={100} step={1} onChange={(value) => setLayerStyle(layer.id, { rasterSaturation: value / 100 })} />
      <div className="flex flex-wrap gap-4 text-xs">
        <label className="flex items-center gap-2"><input type="checkbox" checked={settings.invert} onChange={(event) => setSettings({ invert: event.target.checked })} />Invert colors</label>
        <label className="flex items-center gap-2"><span>Grayscale</span><Select value={settings.grayscale} onChange={(event) => setSettings({ grayscale: event.target.value as RasterDisplaySettings["grayscale"] })}><option value="off">Off</option><option value="luma">Luma</option><option value="lightness">Lightness</option></Select></label>
      </div>
      <div className="grid grid-cols-[7.5rem_minmax(0,1fr)] items-center gap-3">
        <Label className="text-xs font-normal">Hue</Label>
        <div className="flex items-center gap-3"><label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={settings.colorize} onChange={(event) => setSettings({ colorize: event.target.checked })} />Colorize</label><Input className="h-8 w-20 p-1" type="color" value={settings.colorizeColor} onChange={(event) => setSettings({ colorizeColor: event.target.value })} disabled={!settings.colorize} /></div>
      </div>
      <RangeControl id="raster-colorize-strength" label="Strength" value={settings.colorizeStrength} min={0} max={100} step={1} suffix="%" onChange={(value) => setSettings({ colorizeStrength: value })} />
      <div className="flex justify-end"><Button type="button" variant="ghost" size="sm" className="gap-2 text-xs" onClick={() => { setLayerStyle(layer.id, { rasterBrightnessMin: 0, rasterBrightnessMax: 1, rasterSaturation: 0, rasterContrast: 0, rasterHueRotate: 0 }); updateLayer(layer.id, { metadata: { ...layer.metadata, rasterRenderSettings: DEFAULT_RASTER_DISPLAY_SETTINGS, rasterGamma: 1 } }); }}><RotateCcw className="h-3.5 w-3.5" />Reset</Button></div>
    </>
  );
}

function RasterResamplingControls({ layer }: { layer: GeoIntLayer }) {
  const updateLayer = useAppStore((state) => state.updateLayer);
  const settings = readDisplaySettings(layer);
  const setSettings = (patch: Partial<RasterDisplaySettings>) => updateLayer(layer.id, { metadata: { ...layer.metadata, rasterRenderSettings: { ...settings, ...patch } } });
  return (
    <>
      <div className="grid grid-cols-[7.5rem_minmax(0,1fr)] items-center gap-3"><Label className="text-xs font-normal">Zoomed in</Label><Select value={settings.resamplingIn} onChange={(event) => setSettings({ resamplingIn: event.target.value })}><option value="nearest">Nearest Neighbour</option><option value="bilinear">Bilinear</option><option value="cubic">Cubic</option></Select></div>
      <div className="grid grid-cols-[7.5rem_minmax(0,1fr)] items-center gap-3"><Label className="text-xs font-normal">Zoomed out</Label><Select value={settings.resamplingOut} onChange={(event) => setSettings({ resamplingOut: event.target.value })}><option value="nearest">Nearest Neighbour</option><option value="bilinear">Bilinear</option><option value="cubic">Cubic</option><option value="average">Average</option></Select></div>
      <div className="grid grid-cols-[7.5rem_minmax(0,1fr)] items-center gap-3"><Label htmlFor="raster-oversampling" className="text-xs font-normal">Oversampling</Label><Input id="raster-oversampling" type="number" min="1" max="8" step="0.25" value={settings.oversampling} onChange={(event) => setSettings({ oversampling: Number(event.target.value) })} /></div>
      <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={settings.earlyResampling} onChange={(event) => setSettings({ earlyResampling: event.target.checked })} />Early resampling</label>
    </>
  );
}

/** QGIS-inspired, two-tab Layer Properties dialog. */
export function LayerPropertiesDialog({
  layer,
  open,
  onOpenChange,
  onApply,
  onOpenStyleEditor,
}: LayerPropertiesDialogProps) {
  const liveLayer = useAppStore((state) => layer ? state.layers.find((candidate) => candidate.id === layer.id) ?? null : null);
  const layers = useAppStore((state) => state.layers);
  const setLayerStyle = useAppStore((state) => state.setLayerStyle);
  const moveLayer = useAppStore((state) => state.moveLayer);
  const updateLayer = useAppStore((state) => state.updateLayer);
  const currentLayer = liveLayer ?? layer;
  const [activeTab, setActiveTab] = useState<PropertiesTab>("information");
  const [name, setName] = useState("");
  const [visible, setVisible] = useState(true);
  const [opacity, setOpacity] = useState(1);
  const [description, setDescription] = useState("");
  const [abstractText, setAbstractText] = useState("");
  const [keywords, setKeywords] = useState("");
  const [rasterInfo, setRasterInfo] = useState<RasterInfo | null>(null);
  const [rasterInfoLoading, setRasterInfoLoading] = useState(false);

  useEffect(() => {
    if (!currentLayer || !open) return;
    setActiveTab("information"); setName(currentLayer.name); setVisible(currentLayer.visible); setOpacity(Number.isFinite(currentLayer.opacity) ? currentLayer.opacity : 1);
    setDescription(textMetadata(currentLayer.metadata, "description")); setAbstractText(textMetadata(currentLayer.metadata, "abstract")); setKeywords(textMetadata(currentLayer.metadata, "keywords"));
  }, [currentLayer?.id, open]);

  const rasterUrl = useMemo(() => {
    if (!currentLayer || !isRasterLayer(currentLayer)) return null;
    try { return rasterExportUrl(currentLayer); } catch { return null; }
  }, [currentLayer]);

  useEffect(() => {
    setRasterInfo(null);
    if (!open || !rasterUrl) return;
    let cancelled = false; setRasterInfoLoading(true);
    void readRasterInfo(rasterUrl).then((info) => { if (!cancelled) setRasterInfo(info); }).catch(() => undefined).finally(() => { if (!cancelled) setRasterInfoLoading(false); });
    return () => { cancelled = true; };
  }, [open, rasterUrl]);

  if (!currentLayer) return null;
  const raster = isRasterLayer(currentLayer);
  const rasterMetadata = isRecord(currentLayer.metadata.raster) ? currentLayer.metadata.raster : {};
  const sourceFile = displayValue(currentLayer.sourcePath ?? currentLayer.metadata.sourceFileName ?? currentLayer.metadata.sourceUrl ?? currentLayer.source?.url);
  const provider = displayValue(currentLayer.metadata.sourceKind ?? currentLayer.source?.type);
  const sourceCrs = displayValue(currentLayer.metadata.crs ?? currentLayer.metadata.sourceCrs ?? rasterMetadata.crs);
  const width = numberValue(rasterInfo?.width, currentLayer.metadata.width, rasterMetadata.width);
  const height = numberValue(rasterInfo?.height, currentLayer.metadata.height, rasterMetadata.height);
  const bandCount = numberValue(rasterInfo?.bandCount, currentLayer.metadata.bandCount, rasterMetadata.bandCount);
  const dataType = displayValue(rasterInfo?.dataType ?? currentLayer.metadata.dataType ?? rasterMetadata.dataType);
  const pixelSize = rasterInfo?.pixelSize ?? arrayValue(currentLayer.metadata.pixelSize, rasterMetadata.pixelSize);
  const nodata = rasterInfo?.nodata ?? currentLayer.metadata.nodata ?? currentLayer.metadata.noData ?? rasterMetadata.nodata;
  const extent = rasterInfo?.extent ?? currentLayer.metadata.extent ?? currentLayer.metadata.bounds ?? currentLayer.metadata.bbox ?? rasterMetadata.extent;
  const otherLayers = layers.filter((candidate) => candidate.id !== currentLayer.id);
  const minZoom = currentLayer.style.minZoom; const maxZoom = currentLayer.style.maxZoom;

  const apply = (close: boolean) => {
    const metadata = metadataWithText(metadataWithText(metadataWithText(currentLayer.metadata, "description", description), "abstract", abstractText), "keywords", keywords);
    onApply({ name: name.trim() || currentLayer.name, visible, opacity: Math.min(1, Math.max(0, Number.isFinite(opacity) ? opacity : 1)), metadata });
    if (close) onOpenChange(false);
  };

  const resetRaster = () => {
    const metadata: GeoIntLayer["metadata"] = { ...currentLayer.metadata, rasterState: { ...DEFAULT_RASTER_STATE }, rasterRenderSettings: DEFAULT_RASTER_DISPLAY_SETTINGS, rasterDisplayMode: "pseudocolor", rasterGamma: 1 };
    delete metadata.rasterSymbology;
    updateLayer(currentLayer.id, { metadata });
    setLayerStyle(currentLayer.id, { rasterBrightnessMin: 0, rasterBrightnessMax: 1, rasterSaturation: 0, rasterContrast: 0, rasterHueRotate: 0 });
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="h-[min(90vh,820px)] max-w-6xl" bodyClassName="flex min-h-0 flex-1 flex-col gap-0 overflow-hidden p-0" onEscapeKeyDown={(event) => { event.preventDefault(); onOpenChange(false); }}>
        <DialogHeader className="shrink-0 border-b border-border/70 px-5 py-4 pe-12 text-start"><DialogTitle className="break-words text-base">Layer Properties — {currentLayer.name}</DialogTitle><DialogDescription className="text-xs">Inspect dataset metadata and tune display settings. Press Escape to close.</DialogDescription></DialogHeader>
        <div className="grid min-h-0 flex-1 grid-cols-[11.5rem_minmax(0,1fr)]">
          <nav className="border-e border-border/70 bg-muted/15 p-2" aria-label="Layer property tabs">
            <button type="button" className={`flex w-full items-center gap-2 rounded-md px-3 py-2.5 text-start text-sm ${activeTab === "information" ? "bg-primary/10 font-semibold text-primary" : "text-muted-foreground hover:bg-muted hover:text-foreground"}`} onClick={() => setActiveTab("information")} aria-current={activeTab === "information" ? "page" : undefined}><Info className="h-4 w-4 shrink-0" />Information</button>
            <button type="button" disabled={!raster && !pictureLegend(currentLayer)} className={`mt-1 flex w-full items-center gap-2 rounded-md px-3 py-2.5 text-start text-sm ${activeTab === "symbology" ? "bg-primary/10 font-semibold text-primary" : "text-muted-foreground hover:bg-muted hover:text-foreground disabled:cursor-not-allowed disabled:opacity-45"}`} onClick={() => setActiveTab("symbology")} aria-current={activeTab === "symbology" ? "page" : undefined}><Palette className="h-4 w-4 shrink-0" />Symbology</button>
            <div className="mt-5 border-t border-border/60 px-3 pt-3 text-[10px] uppercase tracking-[0.12em] text-muted-foreground">{raster ? "Raster layer" : "Vector / service layer"}</div>
          </nav>
          <div className="min-h-0 overflow-y-auto p-4 sm:p-5">
            {activeTab === "information" ? (
              <div className="space-y-5">
                <Section title="Information"><dl><PropertyRow label="Name" value={name || currentLayer.name} /><PropertyRow label="Source" value={<SourceValue value={sourceFile} />} /><PropertyRow label="Type" value={currentLayer.type} /><PropertyRow label="Provider" value={provider} />{raster ? <><PropertyRow label="Width" value={width === null ? (rasterInfoLoading ? "Loading…" : "—") : `${width} pixels`} /><PropertyRow label="Height" value={height === null ? (rasterInfoLoading ? "Loading…" : "—") : `${height} pixels`} /><PropertyRow label="Number of Bands" value={bandCount === null ? "—" : bandCount} /><PropertyRow label="Data Type" value={dataType} /><PropertyRow label="CRS" value={sourceCrs} /><PropertyRow label="Pixel Size" value={formatPixelSize(pixelSize)} /><PropertyRow label="NoData Value" value={displayValue(nodata)} /><div className="border-b border-border/40 py-2"><div className="mb-2 text-xs text-muted-foreground">Extent</div><div className="grid grid-cols-2 gap-x-5 gap-y-2"><PropertyRow label="Min X" value={extentPart(extent, 0)} /><PropertyRow label="Min Y" value={extentPart(extent, 1)} /><PropertyRow label="Max X" value={extentPart(extent, 2)} /><PropertyRow label="Max Y" value={extentPart(extent, 3)} /></div></div></> : <PropertyRow label="Bounds" value={formatExtent(extent)} />}</dl></Section>
                <Section title="Layer settings"><div className="grid gap-4 lg:grid-cols-2"><div className="space-y-1.5"><Label htmlFor="layer-properties-name">Layer name</Label><Input id="layer-properties-name" value={name} onChange={(event) => setName(event.target.value)} autoFocus /></div><div className="flex items-end pb-1"><label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={visible} onChange={(event) => setVisible(event.target.checked)} />Show this layer</label></div></div><div className="space-y-2"><div className="flex items-center justify-between gap-3"><Label htmlFor="layer-properties-opacity">Opacity</Label><Input id="layer-properties-opacity" className="w-24" type="number" min="0" max="1" step="0.01" value={opacity} onChange={(event) => setOpacity(Number(event.target.value))} /></div><input className="w-full accent-primary" type="range" min="0" max="1" step="0.01" value={Number.isFinite(opacity) ? opacity : 0} onChange={(event) => setOpacity(Number(event.target.value))} aria-label="Layer opacity" /></div><div className="grid gap-3 sm:grid-cols-2"><div className="space-y-1.5"><Label htmlFor="layer-properties-min-zoom">Min zoom</Label><Input id="layer-properties-min-zoom" type="number" min="0" max={maxZoom} step="1" value={minZoom} onChange={(event) => setLayerStyle(currentLayer.id, { minZoom: Math.max(0, Math.min(maxZoom, Number(event.target.value))) })} /></div><div className="space-y-1.5"><Label htmlFor="layer-properties-max-zoom">Max zoom</Label><Input id="layer-properties-max-zoom" type="number" min={minZoom} max="24" step="1" value={maxZoom} onChange={(event) => setLayerStyle(currentLayer.id, { maxZoom: Math.max(minZoom, Math.min(24, Number(event.target.value))) })} /></div></div><div className="space-y-1.5"><Label htmlFor="layer-properties-before-id">Insert below</Label><Select id="layer-properties-before-id" value={currentLayer.beforeId ?? ""} onChange={(event) => { const value = event.target.value; const targetIndex = otherLayers.findIndex((candidate) => candidate.id === value); if (targetIndex >= 0) { moveLayer(currentLayer.id, targetIndex); if (currentLayer.beforeId) updateLayer(currentLayer.id, { beforeId: undefined }); } else updateLayer(currentLayer.id, { beforeId: value || undefined }); }}><option value="">Layer order (default)</option>{otherLayers.length > 0 ? <optgroup label="Layers">{[...otherLayers].reverse().map((candidate) => <option key={candidate.id} value={candidate.id}>{candidate.name}</option>)}</optgroup> : null}</Select></div></Section>
                <Section title="Description and metadata"><div className="space-y-1.5"><Label htmlFor="layer-properties-description">Description</Label><Textarea id="layer-properties-description" rows={2} value={description} onChange={(event) => setDescription(event.target.value)} placeholder="Short description shown to collaborators" /></div><div className="space-y-1.5"><Label htmlFor="layer-properties-abstract">Abstract</Label><Textarea id="layer-properties-abstract" rows={3} value={abstractText} onChange={(event) => setAbstractText(event.target.value)} placeholder="Longer dataset summary" /></div><div className="space-y-1.5"><Label htmlFor="layer-properties-keywords">Keywords</Label><Input id="layer-properties-keywords" value={keywords} onChange={(event) => setKeywords(event.target.value)} placeholder="satellite, roads, change detection" /></div></Section>
                {!raster && onOpenStyleEditor ? <Button type="button" variant="outline" size="sm" onClick={onOpenStyleEditor}>Open vector style editor</Button> : null}
              </div>
            ) : !raster && pictureLegend(currentLayer) ? (
              <div className="space-y-4">
                <div><h2 className="text-sm font-semibold uppercase tracking-[0.12em]">Symbology</h2><p className="mt-1 text-xs text-muted-foreground">This layer is a finished picture, so its colours are fixed; the legend says what they mean. Opacity is on the Information tab.</p></div>
                {pictureLegend(currentLayer) && (
                <Section title={pictureLegend(currentLayer)!.title}>
                  <ul className="space-y-1.5">{pictureLegend(currentLayer)!.items.map((item) => (<li key={item.label} className="flex items-center gap-2 text-xs"><span className="h-3.5 w-3.5 shrink-0 rounded-sm border border-border/60" style={{ backgroundColor: item.color }} />{item.label}</li>))}</ul>
                </Section>)}
              </div>
            ) : (
              <div className="space-y-4"><div className="flex flex-wrap items-start justify-between gap-3"><div><h2 className="text-sm font-semibold uppercase tracking-[0.12em]">Symbology</h2><p className="mt-1 text-xs text-muted-foreground">QGIS-inspired band, renderer, color and resampling controls. Changes are applied to the live map.</p></div><div className="text-right text-[11px] text-muted-foreground">{currentLayer.name}</div></div><Section title="Band rendering"><RasterSymbologySection layer={currentLayer} /></Section><Section title="Layer rendering"><RasterRenderingControls layer={currentLayer} /></Section><Section title="Resampling"><RasterResamplingControls layer={currentLayer} /></Section></div>
            )}
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-t border-border/70 bg-muted/10 px-4 py-3 sm:px-5"><div className="flex items-center gap-2">{raster ? <Button type="button" variant="outline" size="sm" className="gap-2" onClick={resetRaster}><Settings2 className="h-3.5 w-3.5" />Style <ChevronDown className="h-3.5 w-3.5" /></Button> : null}{raster ? <span className="hidden text-[11px] text-muted-foreground sm:inline">Reset raster styling</span> : null}</div><div className="flex items-center gap-2"><Button type="button" variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button><Button type="button" variant="outline" onClick={() => apply(false)}>Apply</Button><Button type="button" onClick={() => apply(true)}>OK</Button></div></div>
      </DialogContent>
    </Dialog>
  );
}
