import { useMemo, useState } from "react";
import { Button } from "@geoint/ui";
import { History, MapPin, ScanSearch, Trash2 } from "lucide-react";
import { useOptionalSession } from "../../access/SessionContext";
import { Badge, EmptyState, ErrorNote, Spinner, useLoad } from "../../admin/ui";
import { askConfirm } from "../../lib/confirm-ask";
import { formatDate, formatDateTime } from "../../lib/date-format";
import { showAnalysisOnMap } from "./analysisMap";
import { hasAnalysisReview, openAnalysisReview, reviewable } from "./analysisReview";
import { needsPassword, type Box } from "./maptools";
import { inScope, type Scope } from "./processingHistory";
import { inThisSession } from "./sessionHistory";
import { ToolWindow } from "./ToolWindow";
import { changeText, daysText, deleteComparison, expiryText, isRunning, listComparisons, madeByText, type Analysis } from "./uploads";

const day = (v: string) => formatDate(v);

/** The Processing history: every comparison made with Processing -> Change detection. "This session" lists what was done since the page was opened and stays until the session ends;
 *  "All kept" adds the earlier ones the server still holds (a few days); an administrator can also see everyone's. Each can be opened again in the before/after review, shown on the
 *  map, or deleted. The window stays open next to the map. */
export default function ProcessingHistoryWindow({ onClose, onLocated }: { onClose: () => void; onLocated?: (box: Box) => void }) {
  const session = useOptionalSession();
  const unrestricted = !needsPassword(session?.session);
  const [scope, setScope] = useState<Scope>("session");
  const list = useLoad(() => listComparisons(scope === "everyone"), [scope], 4000);
  const rows = useMemo(() => inScope(list.data?.analyses ?? [], scope, inThisSession), [list.data, scope]);
  const [busy, setBusy] = useState<string | null>(null);

  const review = async (a: Analysis) => { setBusy(a.analysis_id); try { await openAnalysisReview(a.analysis_id); } finally { setBusy(null); } };
  const remove = async (a: Analysis) => {
    if (!(await askConfirm({ title: "Delete this comparison?", message: `${a.label ?? "Comparison"}\n\nIt is removed now instead of at its expiry time.`, confirmLabel: "Delete" }))) return;
    setBusy(a.analysis_id);
    try { await deleteComparison(a.analysis_id); list.reload(); } finally { setBusy(null); }
  };
  const tabs: { id: Scope; label: string; hint: string }[] = [
    { id: "session", label: "This session", hint: "Comparisons made since you opened the page." },
    { id: "kept", label: "All kept", hint: `Everything of yours the server still holds${list.data ? ` (${list.data.keep_days} days)` : ""}.` },
    ...(unrestricted ? [{ id: "everyone" as const, label: "Everyone's", hint: "Comparisons of every user (administrators)." }] : []),
  ];

  return (
    <ToolWindow title="Processing history" icon={<History className="me-1.5 inline h-4 w-4" aria-hidden="true" />} onClose={onClose} width="38rem" testId="history-window">
      <div className="flex flex-wrap items-center gap-1.5" role="tablist" aria-label="Show">
        {tabs.map((t) => <Button key={t.id} role="tab" aria-selected={scope === t.id} type="button" size="sm" variant={scope === t.id ? "default" : "outline"} className="h-7 px-2.5 text-xs" title={t.hint} onClick={() => setScope(t.id)}>{t.label}</Button>)}
        {list.data && <span className="ms-auto text-xs text-muted-foreground" aria-live="polite">{rows.length} shown</span>}
      </div>
      <ErrorNote error={list.error} onRetry={list.reload} />
      {list.loading && !list.data ? <Spinner /> : rows.length === 0 && !list.error ? (
        <EmptyState title={scope === "session" ? "Nothing compared in this session yet" : "Nothing is kept"} hint={scope === "session" ? "Comparisons you make with Processing → Change detection appear here until the session ends." : "Comparisons are kept for a few days, then deleted."} />
      ) : (
        <ul className="divide-y rounded-md border" aria-label="Comparisons" data-testid="history-list">
          {rows.map((a) => {
            const canReview = reviewable(a) && hasAnalysisReview();
            const stamp = formatDateTime(a.created_at, "");
            return (
              <li key={a.analysis_id} className="space-y-1.5 p-2.5 text-sm" data-testid="history-row">
                <div className="flex flex-wrap items-center gap-2">
                  <strong className="min-w-0 truncate">{a.label ?? "Comparison"}</strong>
                  {a.status === "completed" ? <Badge tone="ok">Done</Badge> : a.status === "failed" ? <Badge tone="bad">Failed</Badge> : <Badge tone="info">Running</Badge>}
                  <Badge tone="neutral">{madeByText(a)}</Badge>
                  {inThisSession(a.analysis_id) && scope !== "session" && <Badge tone="info">This session</Badge>}
                </div>
                <p className="text-xs text-muted-foreground">
                  {[daysText(a, day), stamp, scope === "everyone" && a.owner ? String(a.owner).replace(/^(user|service):/, "") : "", expiryText(a.expires_at)].filter(Boolean).join(" · ")}
                </p>
                <p className="text-xs">{a.status === "failed" ? <span className="text-destructive">{a.error ?? "The comparison failed."}</span> : isRunning(a) ? "Running…" : changeText(a)}</p>
                <div className="flex flex-wrap gap-1.5">
                  {a.status === "completed" && reviewable(a) && (canReview
                    ? <Button type="button" size="sm" className="h-7 px-2 text-xs" disabled={busy === a.analysis_id} onClick={() => void review(a)}><ScanSearch className="me-1 h-3 w-3" aria-hidden="true" />Open before/after review</Button>
                    : <Button type="button" size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => void showAnalysisOnMap(a, onLocated)}><MapPin className="me-1 h-3 w-3" aria-hidden="true" />Show on the map</Button>)}
                  {a.status === "completed" && !reviewable(a) && <span className="self-center text-xs text-muted-foreground">No position: open it from Upload past and present pictures.</span>}
                  <Button type="button" size="sm" variant="ghost" className="h-7 px-2 text-xs" disabled={busy === a.analysis_id || isRunning(a)} onClick={() => void remove(a)} aria-label={`Delete ${a.label ?? "the comparison"}`}><Trash2 className="me-1 h-3 w-3" aria-hidden="true" />Delete</Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </ToolWindow>
  );
}
