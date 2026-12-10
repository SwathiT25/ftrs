import { useCallback, useEffect, useState } from "react";
import { Button, Input, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { ExternalLink, Search } from "lucide-react";
import { DateInput } from "../../components/DateInput";
import { formatDate, formatDateTime } from "../../lib/date-format";
import { getActiveCustomer } from "../../modules/registry";
import { Badge, Card, EmptyState, ErrorNote, PageHeader, Spinner, TableScroll, useDebounced } from "../../admin/ui";
import {
  CATEGORY_TABS, OUTCOME_TABS, areaUsedText, emptyText, fetchProcessingHistory, fetchScansOverview, foundText, kindText, pictureText, scanReason, shownText, statusChip, type Outcome, type ProcessingItem, type ScanCategory, type ScanHistoryRow, type ScansOverview,
} from "./scanhistory";
import { PasswordDownloadLink } from "./PasswordDownloadLink";
import { openAnalysisReviewOnMap, openReviewOnMap } from "./review-link";

const PAGE = 50;
const day = (v: string) => formatDate(v);

/** Administration page "Scan history": EVERY scan of every place the person may see, newest first, in one table (place, scan date, what ran, how it ended, which pictures it used, what
 *  it found), with filters for the outcome, the place name and the scan dates. Nothing needs to be chosen first. A customer adds it to its `adminPages`. */
export default function ScanHistoryPage() {
  const [outcome, setOutcome] = useState<Outcome>("all");
  const [category, setCategory] = useState<ScanCategory>("all");
  const [region, setRegion] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const query = useDebounced(text, 350);
  const [data, setData] = useState<ScansOverview | null>(null);
  const [rows, setRows] = useState<ScanHistoryRow[]>([]);
  const [processing, setProcessing] = useState<ProcessingItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const hook = getActiveCustomer()?.featureHooks?.openReview;

  const load = useCallback(async (offset: number, replace: boolean) => {
    setLoading(true); setError(null);
    try {
      const page = await fetchScansOverview({ outcome, query, since, until, category, region, limit: PAGE, offset });
      setData(page);
      setRows((cur) => (replace ? page.scans : [...cur, ...page.scans]));
    } catch (e) { setError(e); } finally { setLoading(false); }
  }, [outcome, query, since, until, category, region]);
  useEffect(() => { void load(0, true); }, [load]);
  useEffect(() => {
    if (category !== "manual") return;
    let live = true;
    void fetchProcessingHistory().then((p) => { if (live) setProcessing(p.items); }).catch(() => { if (live) setProcessing([]); });
    return () => { live = false; };
  }, [category]);

  const total = data?.total ?? 0;
  const filter = { outcome, query, since, until };
  const openReview = async (r: ScanHistoryRow) => {
    if (!r.change || !hook) return;
    setNotice(null);
    openReviewOnMap(r.change.change_run_id);                   // the map's deep-link loader opens it with before/after imagery
  };
  return (
    <div className="space-y-4">
      <PageHeader title="Scan history" description="A complete record of the work: places, regions, borders and manual processing — when it ran, which pictures it used and what it found." />
      {notice && <p role="status" className="rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-sm">{notice}</p>}
      <Card className="space-y-3 p-3">
        <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="Kind of work">
          {CATEGORY_TABS.map((t) => (
            <Button key={t.id} role="tab" aria-selected={category === t.id} type="button" size="sm" variant={category === t.id ? "default" : "outline"} title={t.hint} onClick={() => setCategory(t.id)}>{t.label}</Button>
          ))}
        </div>
        <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="Show">
          {OUTCOME_TABS.map((t) => (
            <Button key={t.id} role="tab" aria-selected={outcome === t.id} type="button" size="sm" variant={outcome === t.id ? "default" : "outline"} title={t.hint} onClick={() => setOutcome(t.id)}>
              {t.label}{data ? <span className="ms-1.5 rounded-full bg-background/20 px-1.5 text-xs tabular-nums">{data.counts[t.id].toLocaleString("en-US")}</span> : null}
            </Button>
          ))}
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <label className="flex min-w-[14rem] flex-1 flex-col gap-1 text-xs font-medium">Place
            <span className="relative"><Search className="pointer-events-none absolute start-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
              <Input className="ps-7" value={text} onChange={(e) => setText(e.target.value)} placeholder="Search by place name…" aria-label="Search scans by place name" /></span>
          </label>
          <label className="flex flex-col gap-1 text-xs font-medium">Scan date from<DateInput value={since} onChange={setSince} aria-label="Scan date from" /></label>
          <label className="flex flex-col gap-1 text-xs font-medium">to<DateInput value={until} onChange={setUntil} aria-label="Scan date to" /></label>
          <label className="flex min-w-[12rem] flex-col gap-1 text-xs font-medium">Region group
            <Input value={region} onChange={(e) => setRegion(e.target.value)} placeholder="Assigned region" aria-label="Filter by region group" /></label>
          {(text || since || until || region) && <Button type="button" variant="ghost" size="sm" onClick={() => { setText(""); setSince(""); setUntil(""); setRegion(""); }}>Clear filters</Button>}
        </div>
      </Card>

      <ErrorNote error={error} onRetry={() => void load(0, true)} />
      {loading && rows.length === 0 ? <Spinner /> : !error && rows.length === 0 ? (
        <EmptyState title={emptyText(filter)} hint={filter.outcome === "all" && !query && !since && !until ? "Scans appear here once places have been scanned." : "Try another filter, or clear them."} />
      ) : category === "manual" ? (
        <Card className="p-0">
          <TableScroll>
            <Table>
              <TableHeader><TableRow><TableHead>When</TableHead><TableHead>Result</TableHead><TableHead className="text-end">Actions</TableHead></TableRow></TableHeader>
              <TableBody>
                {processing.map((item) => {
                  let runId: string | null = null;
                  let analysisId: string | null = null;
                  try {
                    const p = item.payload_json ? JSON.parse(item.payload_json) as { change_run_id?: string; analysis_id?: string } : {};
                    runId = p.change_run_id ?? null;
                    analysisId = p.analysis_id ?? null;
                  } catch { /* no review id in this item */ }
                  return (
                    <TableRow key={item.item_id}>
                      <TableCell className="whitespace-nowrap text-xs text-muted-foreground">{formatDateTime(item.created_at, "")}</TableCell>
                      <TableCell><div className="font-medium">{item.title}</div><div className="text-xs text-muted-foreground">{item.summary}</div></TableCell>
                      <TableCell className="text-end">
                        {runId && <Button type="button" size="sm" variant="outline" onClick={() => openReviewOnMap(runId!)}>Open review</Button>}
                        {analysisId && <Button type="button" size="sm" variant="outline" onClick={() => openAnalysisReviewOnMap(analysisId!)}>Open before/after review</Button>}
                        <PasswordDownloadLink href={`/fortress/change-items/${encodeURIComponent(item.item_id)}/download`} className="ms-2 text-xs text-primary hover:underline">Download result</PasswordDownloadLink>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </TableScroll>
          {processing.length === 0 && <p className="p-5 text-sm text-muted-foreground">No processing results yet. Make a comparison in the Processing window and it appears here.</p>}
        </Card>
      ) : rows.length > 0 ? (
        <Card className="p-0">
          <TableScroll>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Place</TableHead><TableHead>Scan date</TableHead><TableHead>Status</TableHead><TableHead>Pictures used</TableHead><TableHead>Found</TableHead><TableHead>Area used</TableHead><TableHead className="text-end">Result</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.map((r) => {
                  const chip = statusChip(r.status);
                  const reason = scanReason(r);
                  return (
                    <TableRow key={r.scan_item_id} data-testid="scan-row">
                      <TableCell className="min-w-40 font-medium">
                        {r.location_name ?? `Place ${r.location_id ?? ""}`}
                        <div className="text-xs text-muted-foreground">{[r.category === "border" ? "Border" : r.category === "region" ? "Region" : r.category === "manual" ? "Manual scan" : "Place", r.region_group].filter(Boolean).join(" · ")}</div>
                      </TableCell>
                      <TableCell className="whitespace-nowrap">
                        {r.scan_date ? day(r.scan_date) : "-"}
                        <div className="text-xs text-muted-foreground">{kindText(r.kind)}{r.compared_two_dates ? " · two chosen dates" : ""}</div>
                      </TableCell>
                      <TableCell className="min-w-36">
                        <Badge tone={chip.tone}>{chip.label}</Badge>
                        {r.finished_at && <div className="mt-1 text-xs text-muted-foreground">{formatDateTime(r.finished_at, "")}</div>}
                        {reason && <div className="mt-1 max-w-56 text-xs text-destructive">{reason}</div>}
                      </TableCell>
                      <TableCell className="min-w-48 text-xs">
                        {r.before_picture ? <div><span className="text-muted-foreground">Before: </span>{pictureText(r.before_picture, day)}</div> : null}
                        <div><span className="text-muted-foreground">After: </span>{pictureText(r.after_picture, day)}</div>
                      </TableCell>
                      <TableCell className="min-w-44 text-sm">{r.change ? foundText(r.change) : <span className="text-xs text-muted-foreground">Nothing was compared</span>}</TableCell>
                      <TableCell className="min-w-40 text-xs text-muted-foreground">{areaUsedText(r.aoi)}</TableCell>
                      <TableCell className="text-end">
                        {r.change && hook ? <Button type="button" size="sm" variant="outline" onClick={() => void openReview(r)}><ExternalLink className="me-1 h-3.5 w-3.5" aria-hidden="true" />Open review</Button> : null}
                        {r.change ? (
                          <PasswordDownloadLink
                            href={`/fortress/change-runs/${encodeURIComponent(r.change.change_run_id)}/download`}
                            fileName={`result-${r.change.change_run_id.slice(0, 8)}`}
                            className="ms-2 text-xs text-primary hover:underline"
                          >Download result</PasswordDownloadLink>
                        ) : null}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </TableScroll>
          <div className="flex flex-wrap items-center justify-between gap-2 border-t p-3 text-sm">
            <span className="text-muted-foreground" aria-live="polite">{shownText(rows.length, total)}</span>
            {rows.length < total && <Button type="button" variant="outline" size="sm" disabled={loading} onClick={() => void load(rows.length, false)}>{loading ? "Loading…" : `Show ${Math.min(PAGE, total - rows.length)} more`}</Button>}
          </div>
        </Card>
      ) : null}
    </div>
  );
}
