import { useEffect } from "react";
import { formatDate } from "@app/lib/date-format";
import { Button } from "@geoint/ui";
import { ArrowLeft, Loader2, PencilRuler, X } from "lucide-react";
import { useAppStore } from "@geoint/core";
import { useActiveWorkspace } from "@app/modules/workspace";
import type { MapSlotProps } from "@app/modules/types";
import { EditTab } from "./EditTab";
import { GIAS_FEEDBACK_LABELS } from "./labels";
import { restoreDefaultView } from "./layers";
import { closeReview, confirmLeaveReview } from "./loader";
import { registerMap, setReview, useReview } from "./store";
import { setShowDeleted, useEditor, useShowDeleted } from "./editor/store";
import { ReviewTab } from "./ReviewTab";

/**
 * The review of one change result, at the top of the Layers panel: what was found, then the editor, with the layers (each labelled)
 * right underneath, so nothing needs a switch of panel. One card for an alert and for the assistant alike.
 */
export default function LayersReview({ mapControllerRef }: MapSlotProps) {
  const ws = useActiveWorkspace();
  const r = useReview();
  const ed = useEditor();
  const showDeleted = useShowDeleted();
  const deletedCount = ed ? ed.features.filter((f) => f.status === "deleted").length : 0;
  const overlayOpacity = useAppStore((state) => {
    const correction = state.layers.find((layer) => layer.id === r.layers.correction);
    const change = state.layers.find((layer) => layer.id === r.layers.change);
    return correction?.opacity ?? change?.opacity ?? 0.9;
  });
  useEffect(() => { if (mapControllerRef) registerMap(mapControllerRef); }, [mapControllerRef]);
  if (ws.id !== "imagery" || r.phase === "idle") return null;
  const m = r.manifest;
  const editing = r.tab === "edit";
  return (
    <section aria-label="Review and edit" data-testid="review-panel" className="@container mb-3 min-w-0 space-y-3 rounded-xl border bg-card p-3 shadow-sm">
      <header className="flex items-center gap-2">
        {editing && m
          ? <Button size="icon" variant="ghost" className="h-7 w-7 shrink-0" onClick={() => { restoreDefaultView(); setReview({ tab: "layers" }); }} aria-label="Back to the result"><ArrowLeft className="h-4 w-4" /></Button>
          : <PencilRuler className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />}
        <div className="min-w-0 flex-1">
          <h2 className="truncate text-sm font-semibold" title={m?.location.name ?? undefined}>{editing ? "Fix this result" : m?.location.name ?? "Review"}</h2>
          {m && <p className="truncate text-xs text-muted-foreground">{formatDate(m.dates.before, "?")} → {formatDate(m.dates.after, "?")}{m.model.name ? ` · ${m.model.name}` : ""}</p>}
        </div>
        <Button size="icon" variant="ghost" className="h-7 w-7 shrink-0" onClick={() => void confirmLeaveReview().then((ok) => { if (ok) closeReview(); })} data-testid="review-close" aria-label="Close this result"><X className="h-4 w-4" /></Button>
      </header>
      {m && !editing && <label className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-2 border-t pt-3 text-xs text-muted-foreground" data-testid="review-overlay-opacity">
        <span className="min-w-0">Overlay opacity</span>
        <span className="shrink-0 text-end tabular-nums">{Math.round(overlayOpacity * 100)}%</span>
        <input
          type="range" min="0" max="100" step="5" value={Math.round(overlayOpacity * 100)}
          aria-label="Change and correction map opacity"
          className="col-span-2 h-2 w-full min-w-0 cursor-pointer accent-primary"
          onChange={(event) => {
            const opacity = Number(event.target.value) / 100;
            const store = useAppStore.getState();
            for (const id of [r.layers.change, r.layers.correction]) if (id) store.setLayerOpacity(id, opacity);
          }}
        />
      </label>}
      {m && <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted-foreground" aria-label="Correction class and deleted feature colors">
        {GIAS_FEEDBACK_LABELS.map((label) => <span key={label.id} className="inline-flex items-center gap-1.5">
          <i className="h-2.5 w-2.5 rounded-sm ring-1 ring-black/20" style={{ backgroundColor: label.color }} aria-hidden="true" />{label.name}
        </span>)}
        <button type="button" disabled={!ed} aria-pressed={showDeleted === true} data-testid="show-deleted"
          title={showDeleted === true ? "Hide the deleted features on the map" : "Show the deleted features on the map (they are hidden otherwise)"}
          onClick={() => setShowDeleted(showDeleted === true ? false : true)}
          className={`inline-flex items-center gap-1.5 rounded px-1 ${showDeleted !== false ? "bg-[#ff1744]/15 font-medium text-[#e6002e] dark:text-[#ff1744]" : ""} disabled:opacity-60`}>
          <i className="h-2.5 w-2.5 rounded-sm border border-white border-dashed bg-[#ff1744]" aria-hidden="true" />Deleted{ed ? ` (${deletedCount})` : ""}{ed ? (showDeleted === true ? " · shown" : showDeleted ? " · 1 shown" : " · hidden") : ""}
        </button>
</div>}
      {r.phase === "loading" && !m && <p className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />Opening the result…</p>}
      {r.phase === "error" && <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 p-2 text-sm">{r.error === "Change run not found" ? "This result is not available to you, or it no longer exists." : r.error}</p>}
      {m && (editing ? <EditTab /> : <ReviewTab onEdit={() => setReview({ tab: "edit" })} />)}
    </section>
  );
}
