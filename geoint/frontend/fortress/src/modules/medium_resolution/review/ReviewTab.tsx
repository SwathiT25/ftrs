import { useEffect, useState } from "react";
import { Button } from "@geoint/ui";
import { Download, Loader2, PencilRuler, ThumbsUp } from "lucide-react";
import { formatDate } from "@app/lib/date-format";
import { PasswordDownloadLink } from "@app/features/monitoring/PasswordDownloadLink";
import { submitSample } from "./api";
import { initEditor } from "./editor/state";
import { markSubmitted, useSubmitted } from "./editor/store";
import { useReview } from "./store";
import { buildSample } from "./submit";
import { cloudTag } from "./tags";
import { useEditLock } from "./useEditLock";

const PART_LABEL: Record<string, string> = { change: "Change", cloud_before: "Cloud (before)", cloud_after: "Cloud (after)" };

/** What was found, in a few short lines. A part that was never stored is simply not listed (no "no data"); a part that was computed as nothing says 0%. */
export function ReviewTab({ onEdit }: { onEdit: () => void }) {
  const r = useReview();
  const submitted = useSubmitted();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [savedNow, setSavedNow] = useState<string[]>([]);
  const [lockRequested, setLockRequested] = useState(false);
  const m = r.manifest;
  const lockIdentity = m ? {
    change_run_id: m.key.change_run_id,
    file_id: m.key.file_id,
    location_id: m.location.id,
    before_date: m.dates.before,
    after_date: m.dates.after,
  } : null;
  const lock = useEditLock(lockRequested ? lockIdentity : null);

  const saveConfirmation = async () => {
    if (!m || !lock.canEdit || busy) return;
    setBusy(true); setMessage(null);
    try {
      const done: string[] = [];
      const change = m.change;
      const hasChange = change.state === "found" || change.state === "none";
      const cloudBefore = cloudTag(m.cloud.before_percent, m.cloud.state);
      const cloudAfter = cloudTag(m.cloud.after_percent, m.cloud.state);
      if (hasChange) { const out = await submitSample(buildSample(initEditor(change.geojson), "accepted", "Confirmed correct", "change", lock.token)); markSubmitted(out.sample_id, "accepted"); done.push("Change"); }
      for (const side of ["before", "after"] as const) {
        const tag = side === "before" ? cloudBefore : cloudAfter;
        if (!tag || (!m.cloud[side].features.length && m.cloud.state !== "none")) continue;
        await submitSample(buildSample(initEditor(m.cloud[side]), "accepted", "Confirmed correct", side === "before" ? "cloudBefore" : "cloudAfter", lock.token));
        done.push(`Cloud (${side})`);
      }
      setSavedNow(done);
      await lock.release();
    } catch (e) { setMessage(e instanceof Error ? e.message : "Could not save."); } finally { setBusy(false); }
  };
  useEffect(() => { if (lockRequested && lock.canEdit && !busy) void saveConfirmation(); }, [lockRequested, lock.canEdit, busy]);
  if (!m) return null;

  const change = m.change;
  const hasChange = change.state === "found" || change.state === "none";
  const cloudBefore = cloudTag(m.cloud.before_percent, m.cloud.state);
  const cloudAfter = cloudTag(m.cloud.after_percent, m.cloud.state);
  const pictures = [r.parts.before, r.parts.after];
  const loading = pictures.some((p) => p === "loading" || p === "idle");
  const missing = pictures.filter((p) => p === "missing" || p === "error").length;
  const nothingStored = !hasChange && !cloudBefore && !cloudAfter;

  /** A single click requests a lease; once granted, the confirmation is saved. */
  const accept = () => { if (!lockRequested) setLockRequested(true); else if (lock.canEdit) void saveConfirmation(); };
  const before = m.samples.mine_by_part ?? {};
  const earlier = Object.keys(before).map((k) => `${PART_LABEL[k] ?? k} (${before[k].decision.replace("_", " ")})`);

  const note = loading ? "Loading the pictures…" : nothingStored ? "Nothing is stored for this result yet. You can still draw it." : missing === 2 ? "No picture is stored for these days." : missing === 1 ? "One of the two pictures is not stored." : null;

  return (
    <div className="space-y-2.5">
      {lock.state === "readonly" && <p role="status" className="rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-200">This result is being edited by <strong>{lock.owner}</strong>. You can inspect it, but cannot save a confirmation until the lock is released.</p>}
      {lock.state === "acquiring" && <p role="status" className="rounded-md border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">Checking whether this result is available…</p>}
      {lock.state === "unavailable" && <div role="alert" className="flex flex-wrap items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs"><span className="me-auto">{lock.message ?? "Could not confirm the editing lock. Saving is disabled."}</span><Button type="button" size="sm" variant="outline" className="h-7" onClick={() => void lock.retry()}>Retry lock</Button></div>}
      {m.temporary && <p className="rounded-md border bg-muted/40 px-3 py-2 text-xs text-muted-foreground" role="note" data-testid="review-temporary">Temporary result{m.temporary.expires_at ? `, kept until ${formatDate(m.temporary.expires_at.slice(0, 10))}` : ""}. Confirming or correcting it below is kept as feedback even after the result is deleted.</p>}
      {note && <p className="flex items-center gap-1.5 text-xs text-muted-foreground" role="status">{loading && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}{note}</p>}
      {savedNow.length > 0 || submitted ? (
        <div role="status" className="rounded-md border border-emerald-500/30 bg-emerald-500/10 p-2 text-xs text-emerald-600 dark:text-emerald-400">
          <p className="flex items-center gap-1.5 font-medium"><ThumbsUp className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />Saved{savedNow.length ? `: ${savedNow.join(", ")}` : ""}.</p>
          <p className="mt-0.5 text-[11px] text-muted-foreground">Status: Awaiting review (submitted)</p>
        </div>
      ) : earlier.length > 0 ? (
        <div className="rounded-md border border-border/80 bg-muted/40 p-2 text-xs space-y-1">
          <div className="flex items-center justify-between">
            <span className="font-medium text-foreground">Your correction:</span>
            {m.correction?.state === "approved" ? (
              <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-600 dark:text-emerald-400">Approved</span>
            ) : (
              <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-700 dark:text-amber-300">To check</span>
            )}
          </div>
          <p className="text-muted-foreground">{earlier.join(", ")}</p>
        </div>
      ) : null}
      <Button className="w-full" onClick={onEdit} data-testid="review-fix"><PencilRuler className="me-1.5 h-4 w-4" aria-hidden="true" />Fix this result</Button>
      <div className="grid min-w-0 grid-cols-1 gap-2 @min-[28rem]:grid-cols-2">
        <Button variant="outline" className="px-2 text-[13px]" disabled={busy || nothingStored || savedNow.length > 0 || (lockRequested && !lock.canEdit)} onClick={accept}><ThumbsUp className="me-1 h-4 w-4 shrink-0" aria-hidden="true" />{busy ? "Saving…" : lockRequested && lock.state === "acquiring" ? "Checking lock…" : "This is correct"}</Button>
        {m.download_url ? <PasswordDownloadLink href={m.download_url} className="inline-flex items-center rounded-md border border-input px-2 py-1.5 text-[13px] hover:bg-accent"><Download className="me-1 h-4 w-4 shrink-0" aria-hidden="true" />Download this result</PasswordDownloadLink> : <Button variant="outline" className="px-2 text-[13px]" disabled><Download className="me-1 h-4 w-4 shrink-0" aria-hidden="true" />Download this result</Button>}
      </div>
      {message && <p role="alert" className="text-xs text-destructive">{message}</p>}
    </div>
  );
}
