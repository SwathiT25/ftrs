import { askConfirm } from "@app/lib/confirm-ask";
import { useEffect, useMemo, useState } from "react";
import { formatDate } from "@app/lib/date-format";
import { Button, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@geoint/ui";
import { Ban, Combine, MoreHorizontal, MousePointer2, Pencil, Pentagon, Redo2, RotateCcw, Send, Square, Trash2, Undo2 } from "lucide-react";
import { areaSqM, bounds } from "./editor/geometry";
import { diffRows, fmtDelta, headline, summarise, type ChangeKind } from "./diff";
import { attachMapEditor } from "./editor/mapEditor";
import { applyLabelToSelectionOrNew, counts, decisionOf, deleteSelected, markNoChange, mergeSelected, redo, resetToModel, restore, select, setTool, toDiffInputs, undo, type Tool } from "./editor/state";
import { dispatch, markSubmitted, refreshEditorLayers, setShowDeleted, startEditor, useEditor, useShowDeleted, useSubmitted } from "./editor/store";
import { getMapController, getReview, setReview, useReview } from "./store";
import { ensureTargetLayer, focusTarget } from "./layers";
import { refreshPrimaryFeedback } from "./loader";
import type { EditTarget } from "./types";
import { sendSample } from "./submit";
import { percentText } from "./tags";
import { GIAS_FEEDBACK_LABELS, UNLABELED_FEEDBACK_COLOR, feedbackLabelForProperties } from "./labels";
import { useEditLock } from "./useEditLock";

const BADGE: Record<ChangeKind, string> = {
  unchanged: "bg-muted text-muted-foreground", edited: "bg-amber-500/15 text-amber-700 dark:text-amber-300",
  removed: "bg-[#ff1744]/15 text-[#e6002e] dark:text-[#ff1744]", added: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
};
/** The status of each shape is read in the list (a coloured edge and a word); the map keeps the class colours. */
const ROW_EDGE: Record<ChangeKind, string> = { unchanged: "border-s-transparent", edited: "border-s-amber-500", removed: "border-s-[#ff1744]", added: "border-s-emerald-500" };
const WORD: Record<ChangeKind, string> = { unchanged: "unchanged", edited: "reshaped", removed: "deleted", added: "drawn" };
const HINT: Record<Tool, string> = {
  select: "Click to select; Ctrl/Shift-click to add features. Drag a vertex or polygon to move it. Drag empty map to move the image; hold Shift and drag to box-select.",
  draw: "Click the corners, then the first corner to finish.",
  rect: "Click two opposite corners.",
  free: "Press and drag around the area, then let go.",
};
const area = (n: number) => (n >= 1e6 ? `${(n / 1e6).toFixed(2)} km²` : `${Math.round(n).toLocaleString("en-IN")} m²`);

function Tool({ label, text, active, disabled, onClick, children, testId }: { label: string; text?: string; active?: boolean; disabled?: boolean; onClick: () => void; children: React.ReactNode; testId?: string }) {
  return (
    <Button type="button" size={text ? "sm" : "icon"} variant={active ? "default" : "outline"} className={text ? "h-8 gap-1.5 px-2.5" : "h-8 w-8"} disabled={disabled} onClick={onClick} aria-label={label} aria-pressed={active} title={label} data-testid={testId}>
      {children}{text ? <span className="text-xs">{text}</span> : null}
    </Button>
  );
}

export function EditTab() {
  const shownDeleted = useShowDeleted();       // a hook: kept above every early return
  const r = useReview();
  const ed = useEditor();
  const submitted = useSubmitted();
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const target = r.target;
  const lockIdentity = r.manifest ? {
    change_run_id: r.manifest.key.change_run_id,
    file_id: r.manifest.key.file_id,
    location_id: r.manifest.location.id,
    before_date: r.manifest.dates.before,
    after_date: r.manifest.dates.after,
  } : null;
  const lock = useEditLock(lockIdentity);
  const outline = (t: EditTarget) => (!r.manifest ? null : t === "change" ? r.manifest.change.geojson : t === "cloudBefore" ? r.manifest.cloud.before : r.manifest.cloud.after);
  useEffect(() => {
    const fc = outline(target);
    if (!fc) return;
    startEditor(fc, target);
    // The layer being corrected is shown, whatever it was before. A part with nothing stored gets its layer when the first shape is drawn.
    if (!getReview().layers[target] && fc.features.length) ensureTargetLayer(target, fc);
    focusTarget(target);                                    // this outline and its picture on; everything else off
    if (getReview().target === "change") refreshEditorLayers();   // the editable shapes replace the model's original outlines on the map
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [r.manifest, target]);
  useEffect(() => {
    if (!r.manifest) return;
    const map = getMapController()?.getMap();
    return map && lock.canEdit ? attachMapEditor(map) : undefined;
  }, [r.manifest, lock.canEdit, submitted]);
  const unsaved = Boolean(ed && ed.past.length > 0 && !submitted);
  const switchTo = (t: EditTarget) => { if (t !== target && !unsaved) setReview({ target: t }); };

  const c = useMemo(() => (ed ? counts(ed) : null), [ed]);
  if (!ed || !c || !r.manifest) return null;
  const decision = decisionOf(ed);
  const valid = r.manifest.change.valid_area_sq_m ?? r.manifest.change.total_area_sq_m;
  const pct = valid ? percentText((c.areaSqM / valid) * 100) : null;
  const live = ed.features.filter((f) => f.status !== "deleted");
  const needsLabel = live.filter((f) => !feedbackLabelForProperties(f.properties)).length;
  const rows = diffRows(toDiffInputs(ed));
  const rowOf = new Map(rows.map((r) => [r.id, r]));
  // Reshaped shapes first, then deleted ones, then the rest; a shape keeps its own number.
  const ORDER: Record<ChangeKind, number> = { edited: 0, removed: 1, added: 2, unchanged: 3 };
  const ordered = ed.features.map((f, i) => ({ f, i })).sort((a, b) => ORDER[rowOf.get(a.f.id)?.kind ?? "unchanged"] - ORDER[rowOf.get(b.f.id)?.kind ?? "unchanged"] || a.i - b.i);
  const sum = summarise(rows);

  const submit = async () => {
    setBusy(true); setError(null);
    try {
      const out = await sendSample(ed, note, undefined, lock.token);
      markSubmitted(out.sample_id, out.decision);
      await lock.release();
      try {
        await refreshPrimaryFeedback();
      } catch {
        setError("Saved, but the map could not refresh. Reopen this result to see the saved feedback.");
      }
    } catch (e) { setError(e instanceof Error ? e.message : "Could not save. Try again."); } finally { setBusy(false); }
  };
  // A deleted shape is not on the map; clicking its row shows that one shape alone (click again to hide it) and moves the map to it.
  const showOneDeleted = (id: string) => {
    const f = ed.features.find((x) => x.id === id);
    const map = getMapController()?.getMap();
    if (shownDeleted === id) { setShowDeleted(false); return; }
    setShowDeleted(id);
    if (f?.original && map) { const b = bounds(f.original); map.fitBounds([[b[0], b[1]], [b[2], b[3]]], { padding: 90, maxZoom: 18, duration: 500 }); }
  };
  const zoom = (id: string, additive = false) => {
    const f = ed.features.find((x) => x.id === id);
    const map = getMapController()?.getMap();
    if (f && map) { const b = bounds(f.geometry); map.fitBounds([[b[0], b[1]], [b[2], b[3]]], { padding: 90, maxZoom: 18, duration: 500 }); }
    dispatch((s) => select(s, [id], additive));
  };
  const deleteSelection = () => {
    const count = ed.selection.length;
    if (!count) return;
    if (count === 1) { dispatch(deleteSelected); return; }
    // The browser's confirm() is blocked inside SNSF's frame and answers "no", so the question is asked in the app.
    void askConfirm({ title: "Delete the selected annotations?", message: `Delete ${count} selected annotations?`, confirmLabel: "Delete" }).then((ok) => { if (ok) dispatch(deleteSelected); });
  };

  const parts: Array<[EditTarget, string]> = [["change", "Change outlines"], ["cloudBefore", `Cloud · before${r.manifest?.dates.before ? ` (${formatDate(r.manifest.dates.before)})` : ""}`], ["cloudAfter", `Cloud · after${r.manifest?.dates.after ? ` (${formatDate(r.manifest.dates.after)})` : ""}`]];
  const tools: Array<[Tool, string, React.ReactNode, string]> = [
    ["select", "Select and reshape", <MousePointer2 key="s" className="h-4 w-4" />, "tool-select"],
    ["draw", "Draw an area, corner by corner", <Pentagon key="d" className="h-4 w-4" />, "tool-draw"],
    ["free", "Draw freehand", <Pencil key="f" className="h-4 w-4" />, "tool-free"],
    ["rect", "Draw a rectangle", <Square key="r" className="h-4 w-4" />, "tool-rect"],
  ];
  const selectedLabels = [...new Set(ed.features.filter((feature) => ed.selection.includes(feature.id)).map((feature) => feedbackLabelForProperties(feature.properties)?.id ?? null))];
  const selectedLabel: string | "mixed" | null = selectedLabels.length === 1 ? selectedLabels[0] : selectedLabels.length > 1 ? "mixed" : ed.activeLabelId;
  const chooseLabel = (labelId: string) => { if (labelId) dispatch((current) => applyLabelToSelectionOrNew(current, labelId)); };
  const editDisabled = !lock.canEdit;
  return (
    <div className="flex min-w-0 flex-col gap-3" data-testid="edit-tab">
      {lock.state === "readonly" && <p role="status" className="rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-200">This result is being edited by <strong>{lock.owner}</strong>. You can review it, but editing is locked until they leave or the lock expires.</p>}
      {lock.state === "acquiring" && <p role="status" className="rounded-md border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">Checking whether this result is available for editing…</p>}
      {lock.state === "unavailable" && <div role="alert" className="flex flex-wrap items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs"><span className="me-auto">{lock.message ?? "Could not confirm the editing lock. Editing is disabled for safety."}</span><Button type="button" size="sm" variant="outline" className="h-7" onClick={() => void lock.retry()}>Retry lock</Button></div>}
      {lock.state === "released" && <p role="status" className="rounded-md border border-emerald-500/30 bg-emerald-500/5 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300">Your review was saved and the editing lock was released.</p>}
      <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
        <span className="shrink-0 font-medium text-foreground">Correcting</span>
        <select value={target} onChange={(e) => switchTo(e.target.value as EditTarget)} disabled={unsaved || editDisabled} data-testid="edit-target"
          title={unsaved ? "Save your review, or undo your changes, before switching." : undefined}
          className="h-8 min-w-0 max-w-[210px] rounded-md border bg-background px-2 text-xs font-medium text-foreground disabled:cursor-not-allowed disabled:opacity-60">
          {parts.map(([t, label]) => <option key={t} value={t}>{label}</option>)}
        </select>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-1.5 rounded-lg border bg-muted/20 p-1.5" role="toolbar" aria-label="Editing tools">
        <div className="inline-flex overflow-hidden rounded-md border" role="group" aria-label="Drawing tool">
          {tools.map(([t, label, icon, testId]) => (
              <button key={t} type="button" title={label} aria-label={label} aria-pressed={ed.tool === t} data-testid={testId} disabled={editDisabled} onClick={() => dispatch((x) => setTool(x, t))}
              className={`flex h-8 w-9 items-center justify-center border-e last:border-e-0 transition-colors ${ed.tool === t ? "bg-primary text-primary-foreground" : "bg-background hover:bg-accent"}`}>{icon}</button>
          ))}
        </div>
        <div className="flex items-center gap-1">
          <Tool label={`Delete ${ed.selection.length || "the selected"} annotation${ed.selection.length === 1 ? "" : "s"}`} disabled={editDisabled || !ed.selection.length} onClick={deleteSelection} testId="tool-delete"><Trash2 className="h-4 w-4" /></Tool>
          <Tool label="Undo" disabled={editDisabled || !ed.past.length} onClick={() => dispatch(undo)} testId="tool-undo"><Undo2 className="h-4 w-4" /></Tool>
          <Tool label="Redo" disabled={editDisabled || !ed.future.length} onClick={() => dispatch(redo)}><Redo2 className="h-4 w-4" /></Tool>
          <DropdownMenu>
            <DropdownMenuTrigger asChild><Button type="button" size="icon" variant="outline" className="h-8 w-8" aria-label="More editing actions" title="More" disabled={editDisabled}><MoreHorizontal className="h-4 w-4" /></Button></DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem disabled={editDisabled || ed.selection.length < 2} onSelect={() => dispatch(mergeSelected)}><Combine className="me-2 h-4 w-4" />Join the selected features</DropdownMenuItem>
              <DropdownMenuItem disabled={editDisabled || !ed.past.length} onSelect={() => dispatch(resetToModel)}><RotateCcw className="me-2 h-4 w-4" />Back to what the model drew</DropdownMenuItem>
              <DropdownMenuItem disabled={editDisabled || !live.length} onSelect={() => dispatch(markNoChange)} data-testid="tool-nochange"><Ban className="me-2 h-4 w-4" />Nothing here: remove every feature</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>
      <section className="min-w-0 space-y-1.5 rounded-lg border bg-muted/15 p-2" aria-label="Feature label controls">
        <div className="flex min-w-0 items-center justify-between gap-2">
          <label htmlFor="feedback-label" className="min-w-0 text-xs font-medium text-foreground">Feature label</label>
          <span className="shrink-0 rounded-full border bg-background px-2 py-0.5 text-[10px] text-muted-foreground">
            {ed.selection.length ? `${ed.selection.length} selected` : "For new features"}
          </span>
        </div>
        <div className="relative min-w-0">
          <span className="pointer-events-none absolute inset-y-0 start-2.5 flex items-center"><i className="h-2.5 w-2.5 rounded-full ring-1 ring-black/20" style={{ backgroundColor: selectedLabel === "mixed" ? UNLABELED_FEEDBACK_COLOR : selectedLabel ? feedbackLabelForProperties({ label_id: selectedLabel })?.color ?? UNLABELED_FEEDBACK_COLOR : UNLABELED_FEEDBACK_COLOR }} /></span>
          <select id="feedback-label" value={selectedLabel ?? ""} onChange={(event) => chooseLabel(event.target.value)} disabled={editDisabled} className="h-8 w-full rounded-md border bg-background ps-7 pe-2 text-xs text-foreground disabled:opacity-60" aria-label={ed.selection.length ? "Label selected features" : "Default label for new features"}>
            <option value="">No label (unlabeled)</option>
            {GIAS_FEEDBACK_LABELS.map((label) => <option key={label.id} value={label.id}>{label.name}</option>)}
          </select>
        </div>
        {needsLabel > 0 && <p className="text-[11px] text-muted-foreground" data-testid="unlabeled-warning">
          {needsLabel} feature{needsLabel === 1 ? "" : "s"} without label will save as unlabeled.
        </p>}
      </section>
      <p className="text-[11px] leading-tight text-muted-foreground/80">{HINT[ed.tool]}{ed.draft.length > 0 && <> <button type="button" className="underline text-primary" disabled={editDisabled} onClick={() => dispatch((x) => setTool(x, x.tool))}>Cancel</button></>}</p>
      {ed.message && <p role="alert" className="rounded-md border border-amber-500/40 bg-amber-500/10 px-2 py-1 text-xs">{ed.message}</p>}

      <div className="rounded-lg border bg-card/60 px-3 py-2 space-y-1.5" data-testid="edit-summary">
        <p className="text-xs font-medium"><strong>{live.length}</strong> feature{live.length === 1 ? "" : "s"} · {area(c.areaSqM)}{pct ? <span className="text-muted-foreground"> ({pct} of the area)</span> : null}</p>
        {sum.model + sum.added > 0 && (
          <div className="space-y-1" data-testid="change-summary">
            <div className="flex flex-wrap gap-1 text-[11px]">
              {(["unchanged", "edited", "removed", "added"] as ChangeKind[]).map((k) => {
                const n = sum[k];
                return <span key={k} className={`rounded px-1.5 py-0.5 ${n ? BADGE[k] : "bg-muted/40 text-muted-foreground/60"}`}><strong>{n}</strong> {WORD[k]}</span>;
              })}
            </div>
            <p className="text-xs text-muted-foreground">{headline(sum)}</p>
            {!sum.untouched && <p className="text-[11px] text-muted-foreground">Area: model {area(sum.areaBefore)} → now {area(sum.areaAfter)} ({fmtDelta(sum.delta)}{sum.deltaPct != null ? `, ${sum.deltaPct > 0 ? "+" : ""}${Math.round(sum.deltaPct)}%` : ""})</p>}
          </div>
        )}
        {ed.features.length > 0 && (
          <details className="mt-1.5 text-xs">
            <summary className="cursor-pointer select-none text-muted-foreground hover:text-foreground">Features ({ed.features.length})</summary>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <span className="me-auto text-muted-foreground">{ed.selection.length ? `${ed.selection.length} features selected` : "Select several to edit or delete together"}</span>
              <Button type="button" size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => dispatch((s) => select(s, live.map((f) => f.id)))} disabled={editDisabled || live.length === 0}>Select all visible</Button>
              <Button type="button" size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => dispatch((s) => select(s, []))} disabled={editDisabled || !ed.selection.length}>Deselect all</Button>
              <Button type="button" size="sm" variant="destructive" className="h-7 px-2 text-xs" onClick={deleteSelection} disabled={editDisabled || !ed.selection.length}><Trash2 className="me-1 h-3.5 w-3.5" />Delete selected</Button>
            </div>
            <ul className="mt-1.5 max-h-44 space-y-1 overflow-y-auto pe-1" data-testid="shape-list">
              {ordered.map(({ f, i }) => (
                <li key={f.id} className={`flex items-center gap-2 rounded-md border border-s-4 px-2 py-1 ${ed.selection.includes(f.id) ? "border-yellow-400 bg-yellow-400/10" : "bg-background"} ${ROW_EDGE[rowOf.get(f.id)?.kind ?? "unchanged"]} ${f.status === "deleted" ? "opacity-80" : ""}`}>
                  {f.status !== "deleted" && <input type="checkbox" aria-label={`Select feature ${i + 1}`} checked={ed.selection.includes(f.id)} disabled={editDisabled} onChange={() => dispatch((s) => select(s, [f.id], true))} className="h-4 w-4 shrink-0 accent-primary" />}
                  {f.status === "deleted"
                    ? <span className="shrink-0 text-[#ff1744]" role="img" aria-label="Deleted feature" title="Deleted feature"><Trash2 className="h-3.5 w-3.5" aria-hidden="true" /></span>
                    : <i className="h-2.5 w-2.5 shrink-0 rounded-full ring-1 ring-black/20" style={{ backgroundColor: feedbackLabelForProperties(f.properties)?.color ?? UNLABELED_FEEDBACK_COLOR }} aria-label={feedbackLabelForProperties(f.properties)?.name ?? "Label needed"} title={feedbackLabelForProperties(f.properties)?.name ?? "Label needed"} />}
                  <button type="button" className="min-w-0 flex-1 text-start disabled:opacity-60" onClick={(event) => f.status === "deleted" ? showOneDeleted(f.id) : zoom(f.id, event.ctrlKey || event.metaKey || event.shiftKey)} disabled={editDisabled} title={f.status === "deleted" ? (shownDeleted === f.id ? "Hide this deleted feature on the map" : "Show this deleted feature alone on the map") : rowOf.get(f.id)?.text}>
                    <span className="block truncate">Feature {i + 1} · <strong className={`font-medium ${f.status === "deleted" ? "line-through" : ""}`}>{feedbackLabelForProperties(f.properties)?.name ?? "Unlabeled"}</strong></span>
                    <span className="block truncate text-muted-foreground">{rowOf.get(f.id)?.text ?? area(areaSqM(f.geometry))}</span>
                  </button>
                  <span className={`shrink-0 rounded px-1.5 py-0.5 ${BADGE[rowOf.get(f.id)?.kind ?? "unchanged"]}`}>{WORD[rowOf.get(f.id)?.kind ?? "unchanged"]}</span>
                  {f.status === "deleted" && <Button size="sm" variant="ghost" className="h-6 shrink-0 px-1.5 text-xs" onClick={() => dispatch((x) => restore(x, f.id))} disabled={editDisabled}>Restore</Button>}
                </li>
              ))}
            </ul>
          </details>
        )}
        {ed.features.length === 0 && <p className="mt-1 text-xs text-muted-foreground">Nothing is drawn here. Draw an area, or save it as it is.</p>}
      </div>

      <section aria-label="Save" className="sticky bottom-0 z-10 space-y-2 border-t bg-card pb-1 pt-3">
        <details className="text-sm">
          <summary className="cursor-pointer select-none text-xs text-muted-foreground hover:text-foreground">Add a note (optional)</summary>
          <textarea id="review-note" aria-label="Note (optional)" rows={2} maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} placeholder="Why is it wrong?" disabled={editDisabled} className="mt-1.5 w-full resize-none rounded-md border bg-background px-2 py-1.5 text-sm disabled:opacity-60" />
        </details>
        {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
        {submitted && <p role="status" className="text-xs text-emerald-600 dark:text-emerald-400" data-testid="saved">Saved as this result’s latest feedback. It will be the starting point when the result is opened again.</p>}
        <Button className="w-full" disabled={busy || editDisabled} onClick={() => void submit()} data-testid="submit-sample"><Send className="me-1.5 h-4 w-4" aria-hidden="true" />{busy ? "Saving…" : submitted ? "Saved" : decision === "accepted" ? "Save as correct" : decision === "no_change" ? "Save: nothing here" : "Save my correction"}</Button>
      </section>
    </div>
  );
}
