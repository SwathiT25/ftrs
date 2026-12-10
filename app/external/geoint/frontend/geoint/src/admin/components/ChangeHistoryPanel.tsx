import { useState } from "react";
import { Button, Input, Label, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { Download, RefreshCw } from "lucide-react";
import { EmptyState, ErrorNote, PageLoading, TableScroll, Time, useLoad } from "../ui";
import { changeItemDownloadUrl, listChangeItems, type ChangeItem } from "../change-items";
import { PasswordDownloadLink } from "../../features/monitoring/PasswordDownloadLink";
import { openAnalysisReviewOnMap, openReviewOnMap } from "../../features/monitoring/review-link";
import { useSession } from "../../access/SessionContext";

const KEYWORDS = ["", "processing", "region", "scan", "border", "scn", "fix"];
const KIND_LABEL: Record<string, string> = { processing: "Manually processed", region: "Region work", scan: "Scan result", border: "Border scan", scn: "SCN product", fix: "Fix" };
const kindLabel = (k: string): string => KIND_LABEL[k] ?? k;

/** Every keyword-tagged result and fix, newest first, with a download for each. */
export default function ChangeHistoryPanel({ owner, onOwnerChange }: { owner: string; onOwnerChange: (value: string) => void }) {
  const { can } = useSession();
  const isAdmin = can("geoint.admin.system");
  const [keyword, setKeyword] = useState("");
  const [draftOwner, setDraftOwner] = useState(owner);
  const history = useLoad(() => listChangeItems({ keyword: keyword || undefined, owner: owner || undefined, limit: 100 }), [keyword, owner]);

  return (
    <section className="space-y-4" aria-label="Change history">
      <div className="flex flex-wrap items-end gap-3">
        <div className="w-48">
          <Label htmlFor="history-keyword">Kind of work</Label>
          <select
            id="history-keyword"
            className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm"
            value={keyword}
            onChange={(event) => setKeyword(event.target.value)}
          >
            {KEYWORDS.map((value) => <option key={value} value={value}>{value === "processing" ? "Manually processed" : value === "" ? "All kinds" : value}</option>)}
          </select>
        </div>
        {isAdmin ? (
          <div className="min-w-48 flex-1">
            <Label htmlFor="history-owner">Person (user key, e.g. user:alice@example.org)</Label>
            <Input
              id="history-owner"
              placeholder="Everyone"
              value={draftOwner}
              onChange={(event) => setDraftOwner(event.target.value)}
              onBlur={() => onOwnerChange(draftOwner.trim())}
              onKeyDown={(event) => { if (event.key === "Enter") onOwnerChange(draftOwner.trim()); }}
            />
          </div>
        ) : (
          <p className="flex-1 text-xs text-muted-foreground">Only your own results and fixes are shown here.</p>
        )}
        <Button type="button" variant="outline" onClick={() => history.reload()}><RefreshCw className="me-2 h-4 w-4" aria-hidden="true" />Refresh</Button>
      </div>

      <ErrorNote error={history.error} onRetry={() => history.reload()} />
      {!history.data && history.loading && <PageLoading label="Loading change history…" />}
      {history.data && history.data.items.length === 0 && <EmptyState title="Nothing recorded yet" hint="Completed scans, manually processed results, border and region work, and the fixes made to them appear here automatically." />}
      {history.data && history.data.items.length > 0 && (
        <TableScroll>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>When</TableHead>
                <TableHead>Kind</TableHead>
                <TableHead>Person</TableHead>
                <TableHead>Result</TableHead>
                <TableHead><span className="sr-only">Download</span></TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {history.data.items.map((item: ChangeItem) => (
                <TableRow key={item.item_id}>
                  <TableCell className="whitespace-nowrap"><Time iso={item.created_at} relative /></TableCell>
                  <TableCell><span className="rounded border px-2 py-0.5 text-xs">{kindLabel(item.keyword)}</span></TableCell>
                  <TableCell className="[overflow-wrap:anywhere]">{item.owner ?? "-"}</TableCell>
                  <TableCell>
                    <div className="font-medium">{item.title || item.keyword}</div>
                    {item.summary && <div className="text-xs text-muted-foreground">{item.summary}</div>}
                    {item.location_name && <div className="text-xs text-muted-foreground">{item.location_name}</div>}
                  </TableCell>
                  <TableCell>
                    {(() => {
                      let runId: string | null = null;
                      let analysisId: string | null = null;
                      try {
                        const p = item.payload_json ? JSON.parse(item.payload_json) as { change_run_id?: string; analysis_id?: string } : {};
                        runId = p.change_run_id ?? null;
                        analysisId = p.analysis_id ?? null;
                      } catch { /* no review id in this item */ }
                      return runId ? (
                        <button type="button" className="me-3 text-sm text-primary hover:underline" onClick={() => openReviewOnMap(runId!)}>Open review</button>
                      ) : analysisId ? (
                        <button type="button" className="me-3 text-sm text-primary hover:underline" onClick={() => openAnalysisReviewOnMap(analysisId!)}>Open before/after review</button>
                      ) : null;
                    })()}
                    <PasswordDownloadLink
                      href={changeItemDownloadUrl(item.item_id)}
                      fileName={`${item.keyword}-${item.item_id.slice(0, 8)}`}
                      className="inline-flex items-center gap-1 text-sm text-primary hover:underline"
                    ><Download className="h-4 w-4" aria-hidden="true" />Download</PasswordDownloadLink>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableScroll>
      )}
      {history.data && <p className="text-xs text-muted-foreground">Showing {history.data.items.length} of {history.data.total} items. Downloads count towards the daily limits.</p>}
    </section>
  );
}
