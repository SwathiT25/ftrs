import { useEffect, useState, type PointerEvent as ReactPointerEvent, type RefObject } from "react";
import { createPortal } from "react-dom";
import { Button, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuTrigger } from "@geoint/ui";
import { Download, X } from "lucide-react";
import { Tabs } from "@app/admin/ui";
import { downloadFile, exportUrl, type Change, type ChangesetRow, type Filter } from "./monitor/api";
import type { Target } from "./monitor/api";
import AnalyticsTab from "./monitor/AnalyticsTab";
import AreasTab from "./monitor/AreasTab";
import ChangesTable from "./monitor/ChangesTable";
import ComparePanel from "./monitor/ComparePanel";
import { ChangesetsTable, EditorsTable } from "./monitor/DockTables";
import { clampDockHeight, clampPanelWidth, periodText, type SortKey } from "./monitor/logic";
import type { TileSyncFeature } from "./monitor/tilesyncApi";
import { regionLabel, type OsmArea, type OsmBorder } from "./osm";

export type DockTab = "changes" | "changesets" | "editors" | "compare" | "analytics" | "areas";
export const PAGE = 500;                                  // changes are loaded this many at a time; "Load more" continues the list, and Export carries all of them
const STATUS_BAR = 26;                                    // the map screen's status bar: the dock sits just above it

/**
 * The dock under the map: all the TABLES of the monitor in the width a table needs: Changes (every change of the current filters), Changesets, Editors, Past vs now and the watched Areas.
 * The filters live in the panel on the left, and so does the work: click a change (or a changeset) here and it opens in the panel. It is drawn over the lower part of the map, starting at
 * the panel's right edge.
 */
export default function OsmDrawer({ anchorRef, tab, onTab, onClose, height, onHeight, panelWidth, onPanelWidth, filter, rows, total, loadingMore, onLoadMore, loading, selectedKey, selectedTileKey = null, sort, onSort, onOpen, onChangeset, onEditor, onRegion, onOpenObject, onFocusTileFeature,
  areas, borders = [], areasLoading, busy, canAddAreas, onAddArea, onToggleArea, onRemoveArea, onFocusArea, onLoadArea, onUpdateAreaBorders, onFocusChangeset }: {
  anchorRef: RefObject<HTMLElement | null>; tab: DockTab; onTab: (t: DockTab) => void; onClose: () => void; height: number; onHeight: (h: number) => void; panelWidth: number; onPanelWidth: (w: number) => void;
  filter: Filter; rows: Change[]; total: number; loadingMore: boolean; onLoadMore: () => void; loading: boolean; selectedKey: string | null; selectedTileKey?: string | null; sort: SortKey; onSort: (s: SortKey) => void; onOpen: (c: Change) => void; onChangeset: (id: string, row?: ChangesetRow) => void; onEditor: (n: string) => void; onRegion: (r: string) => void;
  onOpenObject: (t: Target) => void; onFocusTileFeature?: (f: TileSyncFeature) => void; areas: OsmArea[]; borders?: OsmBorder[]; areasLoading: boolean; busy: boolean; canAddAreas: boolean; onAddArea: () => void; onToggleArea: (a: OsmArea) => void; onRemoveArea: (a: OsmArea) => void;
  onFocusArea: (a: OsmArea) => void; onLoadArea?: (a: OsmArea) => void; onUpdateAreaBorders?: (a: OsmArea, codes: string[]) => void; onFocusChangeset: (r: ChangesetRow) => void;
}) {
  const [left, setLeft] = useState(0);
  const [note, setNote] = useState("");
  const [compareDays, setCompareDays] = useState(7);

  useEffect(() => {                                                       // follow the panel's right edge as it is resized
    const el = anchorRef.current;
    if (!el) return;
    const place = () => setLeft(Math.round(el.getBoundingClientRect().right));
    place();
    const ro = new ResizeObserver(place); ro.observe(el);
    window.addEventListener("resize", place);
    return () => { ro.disconnect(); window.removeEventListener("resize", place); };
  }, [anchorRef]);

  const resize = (e: ReactPointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    const y0 = e.clientY, h0 = height;
    const move = (ev: PointerEvent) => onHeight(clampDockHeight(h0 + (y0 - ev.clientY)));
    const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); };
    window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
  };
  // the corner where the panel and the table meet moves both at once: drag it up and to the right to give the panel and the table more room, down and to the left to give the map more
  const resizeBoth = (e: ReactPointerEvent<HTMLDivElement>) => {
    e.preventDefault(); e.stopPropagation();
    const x0 = e.clientX, y0 = e.clientY, w0 = panelWidth, h0 = height;
    const move = (ev: PointerEvent) => { onPanelWidth(clampPanelWidth(w0 + (ev.clientX - x0))); onHeight(clampDockHeight(h0 + (y0 - ev.clientY))); };
    const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); };
    window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
  };
  const download = async (what: "csv" | "geojson") => {
    try { await downloadFile(exportUrl(filter, what), what === "csv" ? "osm_border_changes.csv" : "osm_border_changes.geojson"); setNote(""); } catch (e) { setNote(e instanceof Error ? e.message : "The download failed."); }
  };
  const tabs: { id: DockTab; label: string }[] = [
    { id: "changes", label: `Changes (${total.toLocaleString()})` }, { id: "changesets", label: "Changesets" }, { id: "editors", label: "Editors" },
    { id: "compare", label: "Past vs now" }, { id: "analytics", label: "Analytics & Health" }, { id: "areas", label: `Watched areas${areas.length ? ` (${areas.length})` : ""}` },
  ];

  return createPortal(
    <section aria-label="OSM tables" data-testid="osm-drawer" style={{ left, bottom: STATUS_BAR, height }} className="fixed end-0 z-30 flex flex-col border-t-2 border-primary/50 bg-background shadow-[0_-8px_24px_rgba(0,0,0,0.35)]">
      <div role="separator" aria-orientation="horizontal" aria-label="Drag to change the height of the table" onPointerDown={resize} className="absolute inset-x-0 -top-1 z-10 h-2 cursor-row-resize hover:bg-primary/40" />
      <div role="separator" aria-label="Drag to resize the panel and the table together" title="Drag to resize the panel and the table together" onPointerDown={resizeBoth}
        className="group absolute -start-2.5 -top-2.5 z-20 flex h-6 w-6 cursor-nesw-resize items-center justify-center rounded-full"><span className="h-3 w-3 rounded-full border-2 border-primary bg-background shadow transition-transform group-hover:scale-125 group-active:bg-primary" /></div>
      <div className="flex flex-wrap items-center gap-2 border-b px-3 py-1.5">
        <Tabs<DockTab> label="OSM tables" value={tab} onChange={onTab} tabs={tabs} />
        <span className="hidden text-xs text-muted-foreground xl:inline">{filter.region === "All" ? "all areas" : regionLabel(filter.region, borders)} · {periodText({ days: filter.days, from: filter.from ?? "", to: filter.to ?? "" })}{filter.kind !== "All" ? ` · ${filter.kind === "Sensitive" ? "sensitive" : filter.kind === "ADDED" ? "added" : filter.kind === "CHANGED" ? "modified" : "removed"}` : ""}{filter.q ? ` · “${filter.q}”` : ""}</span>
        <span className="ms-auto flex items-center gap-1.5">
          {note && <span role="alert" className="text-xs text-destructive">{note}</span>}
          <DropdownMenu>
            <DropdownMenuTrigger asChild><Button size="sm" variant="outline"><Download className="me-1.5 h-4 w-4" aria-hidden="true" />Export</Button></DropdownMenuTrigger>
            <DropdownMenuContent align="end"><DropdownMenuLabel>The changes as filtered</DropdownMenuLabel><DropdownMenuItem onSelect={() => void download("csv")}>CSV (spreadsheet)</DropdownMenuItem><DropdownMenuItem onSelect={() => void download("geojson")}>GeoJSON (GIS)</DropdownMenuItem></DropdownMenuContent>
          </DropdownMenu>
          <Button size="icon" variant="ghost" className="h-8 w-8" onClick={onClose} aria-label="Close the tables"><X className="h-4 w-4" /></Button>
        </span>
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {tab === "changes" && (
          <>
            <ChangesTable rows={rows} loading={loading} selectedKey={selectedKey} onSelect={onOpen} onHistory={onOpen} onChangeset={(id) => onChangeset(id)} onEditor={onEditor} sort={sort} onSort={onSort} />
            {rows.length < total && (
              <div className="sticky bottom-0 flex flex-wrap items-center justify-center gap-3 border-t bg-background/95 p-2.5 text-sm backdrop-blur">
                <span className="text-muted-foreground">Showing <b className="text-foreground tabular-nums">{rows.length.toLocaleString()}</b> of <b className="text-foreground tabular-nums">{total.toLocaleString()}</b></span>
                <Button size="sm" onClick={onLoadMore} disabled={loadingMore}>{loadingMore ? "Loading…" : `Load ${Math.min(PAGE, total - rows.length).toLocaleString()} more`}</Button>
                <span className="text-xs text-muted-foreground">Export has all {total.toLocaleString()}.</span>
              </div>
            )}
          </>
        )}
        {tab === "changesets" && <ChangesetsTable filter={filter} onOpen={(id, row) => { onFocusChangeset(row); onChangeset(id, row); }} />}
        {tab === "editors" && <EditorsTable filter={filter} onShow={onEditor} />}
        {tab === "compare" && <div className="p-3"><ComparePanel region={filter.region} days={compareDays} onDays={setCompareDays} onOpen={onOpenObject} /></div>}
        {tab === "analytics" && <div className="p-3"><AnalyticsTab region={filter.region} days={filter.days} from={filter.from ?? ""} to={filter.to ?? ""} onEditor={onEditor} onRegion={(name) => { const a = areas.find((x) => x.name === name); if (a) onFocusArea(a); else onRegion(name); }} /></div>}
        {tab === "areas" && <div className="p-3"><AreasTab hideMap areas={areas} borders={borders} loading={areasLoading} busy={busy} canAdd={canAddAreas} onAdd={onAddArea} onToggle={onToggleArea} onRemove={onRemoveArea} onShow={onFocusArea} onFocus={onFocusArea} onLoad={onLoadArea} onUpdateBorders={onUpdateAreaBorders} /></div>}
      </div>
    </section>,
    document.body,
  );
}
