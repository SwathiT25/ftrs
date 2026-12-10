/**
 * Night-light Intelligence Hub (Change Detection Dashboard):
 * KPIs by threat level (INFO / AVERAGE / HIGH / BLACKOUT / FLOOD + Resolved Baseline), Spike-Radar telemetry,
 * log-log Usual vs Peak scatter plot, Region Ranking bars, Per-Night Activity chart, and sortable Active Anomaly Register /
 * Resolved Baseline Log with Focus Map and CSV export. Styled in the medium-resolution Administration pattern.
 */
import { Fragment, useMemo, useState } from "react";
import { ArrowDownUp, Check, Crosshair, Download, Map as MapIcon, Radar, RefreshCw, RotateCcw, Search, X } from "lucide-react";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input, Select, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { Badge, Card, EmptyState, ErrorNote, Field, PageHeader, Section, Spinner, TableScroll, Tabs, useAction, useDebounced, useLoad, useNotice } from "@app/admin/ui";
import { useCan } from "@app/access/SessionContext";
import { setWorkspaceMode } from "@app/lib/workspace-mode";
import { requestRailPanel } from "@app/lib/rail-panel-signal";
import { changeHubExportUrl, fetchChangeHub, submitEventFeedback, type HubAlertRow, type ThreatLevel } from "./api";
import { FEEDBACK_REASON_LABEL, LEVEL_META, RADAR_META, THREAT_LEVELS, focusMapUrl, reasonText, sortAlerts, type SortDir, type SortKey } from "./dashboard-logic";
import { changeText, dayText, radianceText } from "./logic";
import { NightCalibrationPanel } from "./NightCalibrationPanel";
import { NightActivityChart, RegionRankingChart, UsualVsPeakScatterChart } from "./NightHubCharts";

type RegisterTab = "active" | "resolved" | "calibration";
const TABS: { id: RegisterTab; label: string }[] = [
  { id: "active", label: "Active anomaly register" },
  { id: "resolved", label: "Resolved baseline log" },
  { id: "calibration", label: "Calibration & accuracy review" },
];

function KpiCard({
  label,
  value,
  sub,
  color,
  active,
  onClick,
}: {
  label: string;
  value: number;
  sub: string;
  color?: string;
  active?: boolean;
  onClick?: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`rounded-xl border bg-card p-3.5 text-start shadow-sm transition-all hover:shadow-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${active ? "border-primary ring-1 ring-primary" : "border-border"}`}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{label}</span>
        {color && <span className="h-2.5 w-2.5 rounded-full" style={{ background: color }} aria-hidden="true" />}
      </div>
      <p className="mt-1 text-2xl font-semibold tabular-nums">{value}</p>
      <p className="mt-0.5 truncate text-[11px] text-muted-foreground">{sub}</p>
    </button>
  );
}

function SortHead({
  label,
  sortKey,
  currentKey,
  dir,
  onSort,
  align = "start",
}: {
  label: string;
  sortKey: SortKey;
  currentKey: SortKey;
  dir: SortDir;
  onSort: (k: SortKey) => void;
  align?: "start" | "end";
}) {
  const on = currentKey === sortKey;
  return (
    <TableHead className={align === "end" ? "text-right" : ""}>
      <button
        type="button"
        onClick={() => onSort(sortKey)}
        className={`inline-flex items-center gap-1 hover:text-foreground ${on ? "text-foreground" : ""}`}
      >
        <span>{label}</span>
        <ArrowDownUp className={`h-3 w-3 ${on ? "opacity-100" : "opacity-40"}`} aria-hidden="true" />
        {on && <span className="sr-only">{dir === "asc" ? "ascending" : "descending"}</span>}
      </button>
    </TableHead>
  );
}

export default function NightChangeDashboardPage() {
  const canManage = useCan("fortress_sicd.nightlight.manage");
  const notice = useNotice();
  const act = useAction();
  const initialTab = new URLSearchParams(window.location.search).get("tab");
  const [tab, setTab] = useState<RegisterTab>(initialTab === "calibration" ? "calibration" : initialTab === "resolved" ? "resolved" : "active");
  const [level, setLevel] = useState<ThreatLevel | "">("");
  const [regionId, setRegionId] = useState<number | null>(null);
  const [nightFilter, setNightFilter] = useState<string | null>(null);
  const [includeResolved, setIncludeResolved] = useState(true);
  const [search, setSearch] = useState("");
  const debouncedSearch = useDebounced(search, 250);
  const [sortKey, setSortKey] = useState<SortKey>("date");
  const [sortDir, setSortDir] = useState<SortDir>("desc");
  const [expandedRow, setExpandedRow] = useState<string | null>(null);
  const [rejecting, setRejecting] = useState<HubAlertRow | null>(null);
  const [rejectReason, setRejectReason] = useState("cloud_artifact");
  const [rejectNote, setRejectNote] = useState("");

  const hub = useLoad(
    () => fetchChangeHub({ includeResolved, level, regionId, search: debouncedSearch, days: 180 }),
    [includeResolved, level, regionId, debouncedSearch],
    60_000,
  );

  const d = hub.data;
  const radar = d?.spike_radar;
  const radarMeta = radar ? RADAR_META[radar.status] : null;

  const rawRows = tab === "active" ? (d?.active_alerts ?? []) : (d?.resolved_alerts ?? []);
  const rows = useMemo(() => {
    const filtered = nightFilter ? rawRows.filter((r) => r.date === nightFilter || r.resolved_date === nightFilter) : rawRows;
    return sortAlerts(filtered, sortKey, sortDir);
  }, [rawRows, nightFilter, sortKey, sortDir]);

  const toggleSort = (k: SortKey) => {
    if (sortKey === k) setSortDir((cur) => (cur === "asc" ? "desc" : "asc"));
    else { setSortKey(k); setSortDir(k === "region" ? "asc" : "desc"); }
  };

  const focusOnMap = (rid: number, date?: string | null) => {
    setWorkspaceMode("nightlight");
    requestRailPanel("nl-regions");
    window.location.assign(focusMapUrl(rid, date));
  };

  const reviewAlert = async (row: HubAlertRow, verdict: "confirmed" | "rejected" | "", reason?: string, note = "") => {
    const res = await act.run(() => submitEventFeedback(row.event_id, {
      label: verdict,
      reason: verdict === "confirmed" ? (row.rule === "outage" ? "true_outage" : "true_surge") : verdict === "rejected" ? (reason || "other") : null,
      note,
    }));
    if (res.ok) {
      notice.show(verdict === "confirmed" ? `Confirmed alert for ${row.region}.` : verdict === "rejected" ? `Marked ${row.region} alert as false alarm.` : `Cleared analyst label for ${row.region}.`);
      setRejecting(null);
      setRejectNote("");
      hub.reload();
    }
  };

  const selectedRegionName = useMemo(() => {
    if (!regionId || !d) return null;
    return d.scatter.find((s) => s.region_id === regionId)?.name
      ?? d.ranking.find((r) => r.region_id === regionId)?.name
      ?? `#${regionId}`;
  }, [regionId, d]);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Night-light Intelligence Hub"
        description="Intensity change detection, usual-vs-peak anomaly scatter, sector ranking, per-night activity, and the live alert register across monitored regions."
        actions={<>
          <Button variant="outline" onClick={() => { setWorkspaceMode("nightlight"); requestRailPanel("nl-timeline"); window.location.assign("/"); }}>
            <MapIcon className="me-2 h-4 w-4" aria-hidden="true" />Open on the map
          </Button>
          <Button variant="outline" asChild>
            <a href={changeHubExportUrl({ tab: tab === "resolved" ? "resolved" : "active", level, regionId, search: debouncedSearch, days: 180 })} download>
              <Download className="me-2 h-4 w-4" aria-hidden="true" />Export CSV
            </a>
          </Button>
          <Button variant="outline" onClick={hub.reload} disabled={hub.loading}>
            <RefreshCw className={`me-2 h-4 w-4 ${hub.loading ? "animate-spin" : ""}`} aria-hidden="true" />Refresh
          </Button>
        </>}
      />

      {notice.node}
      <ErrorNote error={act.error ?? hub.error} onRetry={hub.reload} />
      {!d && hub.loading && <Spinner />}

      {d && (
        <>
          {/* Spike-Radar telemetry banner */}
          {radar && radarMeta && (
            <Card className="flex flex-wrap items-center justify-between gap-4 border-border/90 bg-card/95 p-4">
              <div className="flex min-w-0 items-start gap-3">
                <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary">
                  <Radar className="h-5 w-5" aria-hidden="true" />
                </span>
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="text-sm font-semibold">Spike-Radar telemetry</h2>
                    <Badge tone={radarMeta.tone}>{radarMeta.label}</Badge>
                    {radar.latest_night && <span className="text-xs text-muted-foreground">Latest night: <b className="tabular-nums text-foreground">{dayText(radar.latest_night)}</b></span>}
                  </div>
                  <p className="mt-1 text-xs text-muted-foreground">
                    {radarMeta.summary} {radar.regions_scanned} region{radar.regions_scanned === 1 ? "" : "s"} measured · {radar.watched_regions} watched for alerts.
                  </p>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="rounded-full border border-border bg-background px-2.5 py-1 font-medium tabular-nums">Active: {radar.counts.active}</span>
                <span className="rounded-full border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 font-medium tabular-nums text-amber-600 dark:text-amber-400">Moderate: {radar.counts.moderate}</span>
                <span className="rounded-full border border-red-500/40 bg-red-500/10 px-2.5 py-1 font-medium tabular-nums text-red-600 dark:text-red-400">Critical surge: {radar.counts.critical_surge}</span>
                <span className="rounded-full border border-purple-500/40 bg-purple-500/10 px-2.5 py-1 font-medium tabular-nums text-purple-600 dark:text-purple-400">Blackout: {radar.counts.blackout}</span>
              </div>
            </Card>
          )}

          {/* KPI cards by level + Resolved Baseline */}
          <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-7">
            <KpiCard label="Active alerts" value={d.kpis.active_total} sub={`${d.kpis.watched_regions} watched regions`} active={level === ""} onClick={() => { setTab("active"); setLevel(""); }} />
            <KpiCard label="INFO" value={d.kpis.info} sub="Initial anomalies" color={LEVEL_META.INFO.color} active={level === "INFO"} onClick={() => { setTab("active"); setLevel((l) => (l === "INFO" ? "" : "INFO")); }} />
            <KpiCard label="AVERAGE" value={d.kpis.average} sub="1.5×–3× / ≥55% drop" color={LEVEL_META.AVERAGE.color} active={level === "AVERAGE"} onClick={() => { setTab("active"); setLevel((l) => (l === "AVERAGE" ? "" : "AVERAGE")); }} />
            <KpiCard label="HIGH" value={d.kpis.high} sub="Peak ≥3× normal" color={LEVEL_META.HIGH.color} active={level === "HIGH"} onClick={() => { setTab("active"); setLevel((l) => (l === "HIGH" ? "" : "HIGH")); }} />
            <KpiCard label="BLACKOUT" value={d.kpis.blackout} sub="Drop ≥75%" color={LEVEL_META.BLACKOUT.color} active={level === "BLACKOUT"} onClick={() => { setTab("active"); setLevel((l) => (l === "BLACKOUT" ? "" : "BLACKOUT")); }} />
            <KpiCard label="FLOOD" value={d.kpis.flood} sub="Region ≥3× normal" color={LEVEL_META.FLOOD.color} active={level === "FLOOD"} onClick={() => { setTab("active"); setLevel((l) => (l === "FLOOD" ? "" : "FLOOD")); }} />
            <KpiCard label="Resolved" value={d.kpis.resolved} sub="Returned to baseline" color="#10b981" active={tab === "resolved"} onClick={() => { setTab("resolved"); setLevel(""); }} />
          </div>

          {/* Active filters strip */}
          {(level || regionId || nightFilter || search) && (
            <div className="flex flex-wrap items-center gap-2 rounded-lg border border-border bg-muted/30 px-3 py-2 text-xs">
              <span className="font-medium text-muted-foreground">Active filters:</span>
              {level && <Badge tone={LEVEL_META[level].tone} icon={false}>{level}<button type="button" className="ms-1 hover:opacity-70" onClick={() => setLevel("")} aria-label="Clear level filter">×</button></Badge>}
              {selectedRegionName && <Badge tone="info" icon={false}>Region: {selectedRegionName}<button type="button" className="ms-1 hover:opacity-70" onClick={() => setRegionId(null)} aria-label="Clear region filter">×</button></Badge>}
              {nightFilter && <Badge tone="info" icon={false}>Night: {dayText(nightFilter)}<button type="button" className="ms-1 hover:opacity-70" onClick={() => setNightFilter(null)} aria-label="Clear night filter">×</button></Badge>}
              {search && <Badge tone="neutral" icon={false}>Search: "{search}"<button type="button" className="ms-1 hover:opacity-70" onClick={() => setSearch("")} aria-label="Clear search">×</button></Badge>}
              <button type="button" onClick={() => { setLevel(""); setRegionId(null); setNightFilter(null); setSearch(""); }} className="ms-auto text-xs font-medium text-primary hover:underline">Reset all</button>
            </div>
          )}

          {/* Charts */}
          <Section title="Spatial & temporal analytics" description="Usual baseline vs detected peak radiance (log-log), region ranking by alert severity, and per-night alert activity.">
            <div className="grid gap-4 xl:grid-cols-12">
              <div className="xl:col-span-6">
                <UsualVsPeakScatterChart points={d.scatter} selectedRegionId={regionId} onSelectRegion={setRegionId} />
              </div>
              <div className="xl:col-span-6">
                <RegionRankingChart rows={d.ranking} selectedRegionId={regionId} onSelectRegion={setRegionId} />
              </div>
              <div className="xl:col-span-12">
                <NightActivityChart rows={d.activity} selectedNight={nightFilter} onSelectNight={setNightFilter} />
              </div>
            </div>
          </Section>

          {/* Alert Register, Resolved Baseline Log & Calibration Review */}
          <Section
            title={tab === "calibration" ? "Calibration & accuracy review" : "Alert register"}
            description={tab === "calibration"
              ? "Precision, false-alarm causes, and threshold calibration driven by analyst confirm/reject labels."
              : "Every outage or surge recorded for watched regions. Confirm or reject alerts to calibrate thresholds, or Focus Map to jump straight to the region and night."}
            actions={<Tabs<RegisterTab> label="Register view" value={tab} onChange={setTab} tabs={TABS} />}
          >
            {tab === "calibration" ? (
              <NightCalibrationPanel onCalibrated={hub.reload} />
            ) : (
            <Card className="space-y-3 p-3">
              <div className="flex flex-wrap items-center gap-2">
                <div className="flex flex-wrap gap-1 text-xs" role="group" aria-label="Threat level filter">
                  <button type="button" aria-pressed={level === ""} onClick={() => setLevel("")} className={`rounded-full border px-2.5 py-1 ${level === "" ? "bg-primary text-primary-foreground" : "hover:bg-accent"}`}>All</button>
                  {THREAT_LEVELS.map((lvl) => (
                    <button key={lvl} type="button" aria-pressed={level === lvl} onClick={() => setLevel(level === lvl ? "" : lvl)}
                      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 ${level === lvl ? "bg-primary text-primary-foreground" : "hover:bg-accent"}`}>
                      <span className="h-2 w-2 rounded-full" style={{ background: LEVEL_META[lvl].color }} aria-hidden="true" />
                      {lvl}
                    </button>
                  ))}
                </div>
                <label className="ms-1 flex items-center gap-1.5 text-xs text-muted-foreground">
                  <input type="checkbox" checked={includeResolved} onChange={(e) => setIncludeResolved(e.target.checked)} />
                  Include resolved in ranking
                </label>
                <div className="relative ms-auto min-w-[14rem] flex-1 sm:max-w-xs">
                  <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-muted-foreground" aria-hidden="true" />
                  <Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Filter by region, date or cause…" aria-label="Filter alert register" className="h-8 ps-8 pe-7 text-xs" />
                  {search && <button type="button" aria-label="Clear search" onClick={() => setSearch("")} className="absolute right-2 top-2 text-muted-foreground hover:text-foreground"><X className="h-3.5 w-3.5" /></button>}
                </div>
              </div>

              {rows.length === 0 ? (
                <EmptyState
                  title={tab === "active" ? "No active night-light alerts" : "No resolved anomalies yet"}
                  hint={d.kpis.watched_regions === 0
                    ? "Switch on Watching for one or more regions in Administration › Regions to evaluate nights automatically."
                    : "Adjust the filters above or check again after the next night is processed."}
                />
              ) : (
                <TableScroll>
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <SortHead label="Date" sortKey="date" currentKey={sortKey} dir={sortDir} onSort={toggleSort} />
                        <SortHead label="Region" sortKey="region" currentKey={sortKey} dir={sortDir} onSort={toggleSort} />
                        <SortHead label="Threat level" sortKey="level" currentKey={sortKey} dir={sortDir} onSort={toggleSort} />
                        <SortHead label="Status" sortKey="status" currentKey={sortKey} dir={sortDir} onSort={toggleSort} />
                        <SortHead label="Observed peak" sortKey="observed_peak_nw" currentKey={sortKey} dir={sortDir} onSort={toggleSort} align="end" />
                        <SortHead label="Normal baseline" sortKey="normal_baseline_nw" currentKey={sortKey} dir={sortDir} onSort={toggleSort} align="end" />
                        <SortHead label="Multiplier" sortKey="multiplier" currentKey={sortKey} dir={sortDir} onSort={toggleSort} align="end" />
                        <SortHead label="Seen" sortKey="observed_percent" currentKey={sortKey} dir={sortDir} onSort={toggleSort} align="end" />
                        <TableHead>Review</TableHead>
                        <TableHead className="text-right">Action</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {rows.map((r: HubAlertRow) => {
                        const open = expandedRow === r.event_id;
                        const meta = LEVEL_META[r.level];
                        const fb = r.feedback;
                        return (
                          <Fragment key={r.event_id}>
                            <TableRow className="cursor-pointer" onClick={() => setExpandedRow(open ? null : r.event_id)}>
                              <TableCell className="whitespace-nowrap tabular-nums text-xs">{dayText(r.date)}</TableCell>
                              <TableCell className="min-w-[10rem] font-medium">{r.region}</TableCell>
                              <TableCell>
                                <span className="inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] font-semibold" style={{ borderColor: meta.color, color: meta.color }}>
                                  <span className="h-1.5 w-1.5 rounded-full" style={{ background: meta.color }} aria-hidden="true" />
                                  {r.level}
                                </span>
                              </TableCell>
                              <TableCell>
                                <Badge tone={r.status === "RESOLVED" ? "ok" : r.status === "ESCALATED" ? "bad" : r.status === "NEW" ? "warn" : "neutral"} icon={false}>
                                  {r.status}
                                </Badge>
                              </TableCell>
                              <TableCell className="text-right tabular-nums text-xs">{radianceText(r.observed_peak_nw)} nW</TableCell>
                              <TableCell className="text-right tabular-nums text-xs">{radianceText(r.normal_baseline_nw)} nW</TableCell>
                              <TableCell className="text-right tabular-nums text-xs">
                                {r.multiplier !== null ? `${r.multiplier.toFixed(2)}×` : "-"}
                                <span className="ms-1 text-[11px] text-muted-foreground">({changeText(r.change_percent)})</span>
                              </TableCell>
                              <TableCell className="text-right tabular-nums text-xs">{r.observed_percent !== null ? `${r.observed_percent.toFixed(0)}%` : "-"}</TableCell>
                              <TableCell onClick={(e) => e.stopPropagation()}>
                                <div className="flex items-center gap-1">
                                  {fb ? (
                                    <Badge tone={fb.label === "confirmed" ? "ok" : "bad"} icon={false}>{fb.label === "confirmed" ? "Confirmed" : "False alarm"}</Badge>
                                  ) : (
                                    <Badge tone="neutral" icon={false}>Unreviewed</Badge>
                                  )}
                                  {canManage && (
                                    <>
                                      <Button size="icon" variant="ghost" className="h-7 w-7 text-emerald-600 dark:text-emerald-400" title="Confirm anomaly" aria-label={`Confirm ${r.region}`} disabled={act.busy || fb?.label === "confirmed"} onClick={() => void reviewAlert(r, "confirmed")}>
                                        <Check className="h-3.5 w-3.5" aria-hidden="true" />
                                      </Button>
                                      <Button size="icon" variant="ghost" className="h-7 w-7 text-red-600 dark:text-red-400" title="Reject as false alarm" aria-label={`Reject ${r.region}`} disabled={act.busy || fb?.label === "rejected"} onClick={() => { setRejecting(r); setRejectReason("cloud_artifact"); setRejectNote(""); }}>
                                        <X className="h-3.5 w-3.5" aria-hidden="true" />
                                      </Button>
                                      {fb && (
                                        <Button size="icon" variant="ghost" className="h-7 w-7" title="Undo review label" aria-label={`Undo review for ${r.region}`} disabled={act.busy} onClick={() => void reviewAlert(r, "")}>
                                          <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                                        </Button>
                                      )}
                                    </>
                                  )}
                                </div>
                              </TableCell>
                              <TableCell className="text-right" onClick={(e) => e.stopPropagation()}>
                                <Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => focusOnMap(r.region_id, r.date)}>
                                  <Crosshair className="me-1 h-3.5 w-3.5" aria-hidden="true" />Focus map
                                </Button>
                              </TableCell>
                            </TableRow>
                            {open && (
                              <TableRow className="bg-muted/25 hover:bg-muted/25">
                                <TableCell colSpan={10} className="py-2.5 text-xs">
                                  <div className="flex flex-wrap items-center gap-x-6 gap-y-1">
                                    <span><b>Cause:</b> {r.cause}</span>
                                    <span><b>Confidence:</b> {r.confidence}</span>
                                    <span><b>Mean radiance:</b> {radianceText(r.observed_mean_nw)} nW/cm²/sr</span>
                                    <span><b>Footprint:</b> {r.observed_cells}/{r.total_cells} cells</span>
                                    {fb && <span><b>Analyst verdict:</b> {fb.label === "confirmed" ? "Confirmed" : "False alarm"} ({reasonText(fb.reason)}){fb.note ? ` · “${fb.note}”` : ""}</span>}
                                    {r.resolved && r.resolved_date && (
                                      <span><b>Resolved on:</b> {dayText(r.resolved_date)} ({radianceText(r.resolved_mean_nw)} nW)</span>
                                    )}
                                  </div>
                                </TableCell>
                              </TableRow>
                            )}
                          </Fragment>
                        );
                      })}
                    </TableBody>
                  </Table>
                </TableScroll>
              )}
            </Card>
            )}
          </Section>

          {rejecting && (
            <Dialog open onOpenChange={(o) => !o && !act.busy && setRejecting(null)}>
              <DialogContent>
                <DialogHeader>
                  <DialogTitle>Reject alert as false alarm</DialogTitle>
                  <DialogDescription>{rejecting.region} on {dayText(rejecting.date)} ({changeText(rejecting.change_percent)}). Stored labels calibrate future detection thresholds.</DialogDescription>
                </DialogHeader>
                <div className="space-y-3">
                  <Field label="Cause of false alarm">
                    {(id) => (
                      <Select id={id} value={rejectReason} onChange={(e) => setRejectReason(e.target.value)}>
                        {(["cloud_artifact", "moonlight_glare", "festival_lights", "sensor_noise", "other"] as const).map((k) => (
                          <option key={k} value={k}>{FEEDBACK_REASON_LABEL[k]}</option>
                        ))}
                      </Select>
                    )}
                  </Field>
                  <Field label="Analyst note (optional)">
                    {(id) => <Input id={id} value={rejectNote} onChange={(e) => setRejectNote(e.target.value)} placeholder="e.g. Thin cloud edge lowered mean radiance" />}
                  </Field>
                  <div className="flex justify-end gap-2">
                    <Button variant="outline" onClick={() => setRejecting(null)} disabled={act.busy}>Cancel</Button>
                    <Button variant="destructive" onClick={() => void reviewAlert(rejecting, "rejected", rejectReason, rejectNote)} disabled={act.busy}>
                      <X className="me-1.5 h-4 w-4" aria-hidden="true" />Mark false alarm
                    </Button>
                  </div>
                </div>
              </DialogContent>
            </Dialog>
          )}
        </>
      )}
    </div>
  );
}
