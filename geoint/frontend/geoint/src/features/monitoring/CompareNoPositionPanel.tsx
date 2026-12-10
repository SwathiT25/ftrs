import { useEffect, useRef, useState } from "react";
import { formatDateTime } from "../../lib/date-format";
import { askConfirm } from "../../lib/confirm-ask";
import { Button, Input } from "@geoint/ui";
import { ToolWindow } from "./ToolWindow";
import { GitCompare, MapPin, ScanSearch, Trash2 } from "lucide-react";
import { Badge, ErrorNote, Field, useAction, useLoad } from "../../admin/ui";
import { showAnalysisOnMap } from "./analysisMap";
import { hasAnalysisReview, openAnalysisReview, reviewable } from "./analysisReview";
import { offerLayerCleanup } from "./layerCleanup";
import { rememberComparison } from "./sessionHistory";
import { PasswordConfirmDialog } from "./PasswordConfirmDialog";
import { ApiError } from "./api";
import { PastPresentDates } from "./PastPresentDates";
import {
  PICTURE_ACCEPT, analysisFileUrl, changeText, deleteComparison, expiryText, getComparison, isRunning, listComparisons, overlayKind, pickSide, startPictureComparison, type Analysis,
  type PictureSide,
} from "./uploads";
import type { Box } from "./maptools";

const POLL_MS = 2000;
/** The picture view is a frame about 600 px wide: pictures are fetched as smaller copies (longer side), not at their full size. */
const VIEW_MAX = 1400;
/** The two preprocess models and the picture each applies to; the checkboxes of the picture view follow this order. */
const PREPROCESS_PARTS = [["cloud", "before", "Cloud"], ["cloud", "after", "Cloud"], ["snow", "before", "Snow"], ["snow", "after", "Snow"]] as const;

function preprocessPercent(stats: Analysis["stats"], kind: "cloud" | "snow", side: "before" | "after"): number | null {
  const block = stats[kind];
  return (side === "before" ? block?.before_percent : block?.after_percent) ?? null;
}

/** Change detection on two pictures of your own (Processing -> Change detection -> Upload past and present pictures), with the same engine as every scan. A GeoTIFF, or a PNG/JPG sent
 *  with its world file (.pgw, .tfw, .jgw), has a position: the result is then placed on the map as layers. Pictures with none are compared as pictures only. Nothing here raises an
 *  alert, adds a place marker or enters a place's scan history; the result stays in your own list for a few days. */
export function CompareNoPositionPanel({ preload, onClose, onLocated }: { preload?: File[]; onClose: () => void; onLocated?: (box: Box) => void }) {
  const first = preload?.find((f) => /\.(png|jpe?g|tiff?)$/i.test(f.name)) ?? null;
  const [beforeFiles, setBeforeFiles] = useState<File[]>(first ? [first] : []);
  const [afterFiles, setAfterFiles] = useState<File[]>([]);
  const [label, setLabel] = useState(first ? first.name.replace(/\.[^.]+$/, "") : "");
  const [past, setPast] = useState("");
  const [present, setPresent] = useState("");
  const [crs, setCrs] = useState("");
  const [needsCrs, setNeedsCrs] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [current, setCurrent] = useState<Analysis | null>(null);
  const [opacity, setOpacity] = useState(60);
  const [showChanges, setShowChanges] = useState(true);
  // The Preprocess layers (cloud and snow of each picture), all off at first.
  const [showPre, setShowPre] = useState({ cloud_before: false, cloud_after: false, snow_before: false, snow_after: false });
  const { busy, error, run } = useAction();
  const list = useLoad(() => listComparisons(), []);
  const timer = useRef<number | null>(null);
  const placed = useRef<string | null>(null);
  const beforeSide = pickSide(beforeFiles);
  const afterSide = pickSide(afterFiles);
  const sideProblem = beforeSide.problem || afterSide.problem;
  const dateNote = past && present && past >= present ? "The past date must be earlier than the present date." : "";
  const ready = Boolean(beforeSide.side && afterSide.side) && !dateNote && !busy && !isRunning(current);

  // poll the running comparison every 2 s until it is no longer running
  useEffect(() => {
    if (!current || !isRunning(current)) return;
    const id = current.analysis_id;
    timer.current = window.setInterval(() => {
      void getComparison(id).then((a) => { setCurrent(a); if (!isRunning(a)) list.reload(); }).catch(() => undefined);
    }, POLL_MS);
    return () => { if (timer.current) window.clearInterval(timer.current); };
  }, [current?.analysis_id, current?.status]);   // eslint-disable-line react-hooks/exhaustive-deps

  const showOnMap = (a: Analysis) => showAnalysisOnMap(a, onLocated);
  const review = async (a: Analysis) => { await openAnalysisReview(a.analysis_id); };      // the window stays open: fold it to see the map
  useEffect(() => {
    if (current && reviewable(current) && placed.current !== current.analysis_id) {
      placed.current = current.analysis_id;
      // positioned pictures open in the before/after review viewer (with corrections and feedback), after asking whether to clear the map
      void offerLayerCleanup().then(async () => { if (hasAnalysisReview()) await review(current); else await showOnMap(current); });
    }
  }, [current?.analysis_id, current?.status]);   // eslint-disable-line react-hooks/exhaustive-deps

  const start = async (password: string) => {
    if (!beforeSide.side || !afterSide.side) return;
    const side = (files: File[], picked: NonNullable<typeof beforeSide.side>): PictureSide => ({ picture: files[picked.picture], world: picked.world == null ? null : files[picked.world], prj: picked.prj == null ? null : files[picked.prj] });
    try {
      const a = await startPictureComparison(side(beforeFiles, beforeSide.side), side(afterFiles, afterSide.side), { label, password, crs, beforeDate: past, afterDate: present });
      setConfirming(false);
      setNeedsCrs("");
      rememberComparison(a.analysis_id);
      setCurrent(a);
      list.reload();
    } catch (e) {
      if (e instanceof ApiError && e.code === "needs_crs") { setConfirming(false); setNeedsCrs(e.message); return; }
      throw e;
    }
  };
  const open = async (id: string) => { const r = await run(() => getComparison(id)); if (r.ok) setCurrent(r.value); };
  const remove = async (a: Analysis) => {
    if (!(await askConfirm({ title: "Delete this comparison?", message: `${a.label ?? "Comparison"}\n\nIt is removed now instead of at its expiry time.`, confirmLabel: "Delete" }))) return;
    const r = await run(() => deleteComparison(a.analysis_id));
    if (r.ok) { if (current?.analysis_id === a.analysis_id) setCurrent(null); list.reload(); }
  };
  const overlay = current && current.status === "completed" ? overlayKind(current) : null;

  return (
    <>
    <ToolWindow title="Change detection · past and present pictures" icon={<GitCompare className="me-1.5 inline h-4 w-4" aria-hidden="true" />} onClose={() => { if (!busy) onClose(); }} width="42rem" testId="compare-window">

        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (ready) setConfirming(true); }}>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Past picture" hint={beforeFiles.length ? beforeFiles.map((f) => f.name).join(", ") : "Picture and, if it has one, its world file (.pgw)."} error={beforeSide.problem || undefined}>{(id) => <Input id={id} type="file" multiple accept={PICTURE_ACCEPT} onChange={(e) => setBeforeFiles(Array.from(e.target.files ?? []))} disabled={busy} data-testid="compare-before" />}</Field>
            <Field label="Present picture" hint={afterFiles.length ? afterFiles.map((f) => f.name).join(", ") : "Picture and, if it has one, its world file (.pgw)."} error={afterSide.problem || undefined}>{(id) => <Input id={id} type="file" multiple accept={PICTURE_ACCEPT} onChange={(e) => setAfterFiles(Array.from(e.target.files ?? []))} disabled={busy} data-testid="compare-after" />}</Field>
          </div>
          <PastPresentDates past={past} present={present} onPast={setPast} onPresent={setPresent} disabled={busy} />
          <p className="-mt-1 text-xs text-muted-foreground">The dates are optional here: they only name the pictures in your list.</p>
          {dateNote && <p role="alert" className="text-xs text-destructive">{dateNote}</p>}
          {needsCrs && (
            <div className="space-y-2 rounded-md border p-3" data-testid="compare-crs-step">
              <p className="text-sm">{needsCrs}</p>
              <Field label="Coordinate system (EPSG code)">{(id) => <Input id={id} value={crs} onChange={(e) => setCrs(e.target.value)} placeholder="EPSG:32643" disabled={busy} />}</Field>
            </div>
          )}
          <Field label="Name for this comparison" hint="Shown in your list.">{(id) => <Input id={id} value={label} onChange={(e) => setLabel(e.target.value)} maxLength={120} disabled={busy} placeholder="Runway, March vs June" />}</Field>
          <ErrorNote error={error} />
          <div className="flex justify-end"><Button type="submit" disabled={!ready} data-testid="compare-run">{isRunning(current) ? "Comparing…" : "Detect changes"}</Button></div>
        </form>

        {current && (
          <div className="space-y-3 rounded-xl border border-border p-3" data-testid="compare-result" aria-live="polite">
            <div className="flex flex-wrap items-center gap-2">
              <strong className="text-sm">{current.label ?? "Comparison"}</strong>
              {current.status === "completed" ? <Badge tone="ok">Done</Badge> : current.status === "failed" ? <Badge tone="bad">Failed</Badge> : <Badge tone="info">Running</Badge>}
              <span className="text-sm text-muted-foreground">{changeText(current)}</span>
            </div>
            {(current.stats.warnings ?? []).map((w) => <p key={w} role="note" className="text-xs text-amber-700 dark:text-amber-400">{w}</p>)}
            {current.status === "completed" && (
              <>
                {reviewable(current) && (hasAnalysisReview()
                  ? <Button type="button" size="sm" onClick={() => void review(current)} data-testid="compare-open-review"><ScanSearch className="me-1 h-3.5 w-3.5" aria-hidden="true" />Open before/after review</Button>
                  : <Button type="button" size="sm" variant="outline" onClick={() => void showOnMap(current)}><MapPin className="me-1 h-3.5 w-3.5" aria-hidden="true" />Show on the map again</Button>)}
                <div className="relative mx-auto w-full max-w-xl overflow-hidden rounded-md border bg-muted">
                  <img src={analysisFileUrl(current.analysis_id, "before", VIEW_MAX)} alt="Before picture" className="block w-full" />
                  <img src={analysisFileUrl(current.analysis_id, "after", VIEW_MAX)} alt="After picture" className="absolute inset-0 h-full w-full" style={{ opacity: opacity / 100 }} />
                  {PREPROCESS_PARTS.map(([kind, side, label]) => showPre[`${kind}_${side}`] && current.stats.files?.[`${kind}_${side}`] && <img key={`${kind}_${side}`} src={analysisFileUrl(current.analysis_id, `${kind}_${side}`, VIEW_MAX)} alt={`${label} on the ${side} picture`} className="absolute inset-0 h-full w-full" />)}
                  {overlay && showChanges && <img src={analysisFileUrl(current.analysis_id, overlay, VIEW_MAX)} alt="Changed areas" className="absolute inset-0 h-full w-full" style={{ mixBlendMode: "normal" }} />}
                </div>
                <div className="flex flex-wrap items-center gap-4">
                  <label className="flex min-w-[12rem] flex-1 items-center gap-2 text-sm">After picture opacity
                    <input type="range" min={0} max={100} value={opacity} onChange={(e) => setOpacity(Number(e.target.value))} className="flex-1 accent-[hsl(var(--primary))]" aria-label="After picture opacity" />
                    <span className="w-10 text-right tabular-nums text-xs">{opacity}%</span>
                  </label>
                  {overlay && <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={showChanges} onChange={(e) => setShowChanges(e.target.checked)} className="h-4 w-4 accent-[hsl(var(--primary))]" />Show changed areas</label>}
                  {PREPROCESS_PARTS.some(([kind, side]) => current.stats.files?.[`${kind}_${side}`]) && (
                    <fieldset className="flex w-full flex-wrap items-center gap-x-4 gap-y-1 rounded-md border px-3 py-2" data-testid="compare-preprocess">
                      <legend className="px-1 text-xs font-medium text-muted-foreground">Preprocess (taken out of the change result)</legend>
                      {PREPROCESS_PARTS.map(([kind, side, label]) => current.stats.files?.[`${kind}_${side}`] ? (
                        <label key={`${kind}_${side}`} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={showPre[`${kind}_${side}`]} onChange={(e) => setShowPre((c) => ({ ...c, [`${kind}_${side}`]: e.target.checked }))} className="h-4 w-4 accent-[hsl(var(--primary))]" />{label} ({side}){preprocessPercent(current.stats, kind, side) != null ? ` ${Number(preprocessPercent(current.stats, kind, side)).toFixed(0)}%` : ""}</label>
                      ) : null)}
                    </fieldset>
                  )}
                </div>
                {!current.stats.located && <p className="text-xs text-muted-foreground">Add a position (a GeoTIFF, or a world file for each picture) to review and correct this result on the map.</p>}
              </>
            )}
          </div>
        )}

        <section aria-labelledby="my-comparisons" className="space-y-2 border-t pt-3">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h3 id="my-comparisons" className="text-sm font-semibold">My comparisons</h3>
            {list.data && <p className="text-xs text-muted-foreground">Kept for {list.data.keep_days} days</p>}
          </div>
          {list.data && list.data.analyses.length === 0 ? <p className="text-sm text-muted-foreground">No comparisons yet.</p> : (
            <ul className="divide-y rounded-md border">
              {(list.data?.analyses ?? []).map((a) => (
                <li key={a.analysis_id} className="flex flex-wrap items-center gap-2 p-2">
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium">{a.label ?? "Comparison"}</p>
                    <p className="text-xs text-muted-foreground">{formatDateTime(a.created_at, "")} · {changeText(a)}{expiryText(a.expires_at) ? ` · ${expiryText(a.expires_at)}` : ""}</p>
                  </div>
                  <Button size="sm" variant="outline" onClick={() => void open(a.analysis_id)} disabled={busy}>Open</Button>
                  <Button size="sm" variant="ghost" onClick={() => void remove(a)} disabled={busy} aria-label={`Delete the comparison ${a.label ?? ""}`}><Trash2 className="h-4 w-4" /></Button>
                </li>
              ))}
            </ul>
          )}
        </section>
        <div className="flex justify-end"><Button type="button" variant="outline" onClick={onClose}>Close</Button></div>
    </ToolWindow>
      {confirming && (
        <PasswordConfirmDialog
          open
          title="Confirm the change detection"
          description="The two pictures are compared with the model. Enter your password to confirm."
          confirmLabel="Detect changes"
          onCancel={() => setConfirming(false)}
          onConfirm={start}
        />
      )}
    </>
  );
}
