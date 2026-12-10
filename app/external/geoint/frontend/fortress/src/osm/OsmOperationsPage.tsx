/**
 * OSM operations (Administration): is the OpenStreetMap monitor running, when does it run, how much does it keep. Everything about LOOKING at the changes (map, tables, changesets,
 * editors, past against now, alerts, watched areas) lives on the map, in the OSM monitor panel next to Border scan; this page has only the plumbing and one button to get there.
 */
import { useEffect, useState, type ReactNode } from "react";
import { Button } from "@geoint/ui";
import { AlertTriangle, FlaskConical, History, Map as MapIcon, OctagonX, RefreshCw, ScanSearch, Trash2 } from "lucide-react";
import { Badge, Card, ConfirmDialog, ErrorNote, PageHeader, Section, Tabs, Time, useAction, useLoad, useNotice } from "@app/admin/ui";
import { backfill, clearAlerts, fetchHealth, fetchSettings, runScan, seedSample, stopScan, testAlert } from "./monitor/api";
import { bytesText, verdict } from "./monitor/logic";
import HealthTab from "./monitor/HealthTab";
import SettingsTab from "./monitor/SettingsTab";
import { openOnMap } from "./monitor/handoff";

type Tab = "health" | "schedule" | "tools";
const TONE = { ok: "text-emerald-600 dark:text-emerald-400", warn: "text-amber-600 dark:text-amber-400", bad: "text-destructive", neutral: "", info: "text-primary" } as const;

function Kpi({ label, value, sub, cls = "" }: { label: string; value: ReactNode; sub: string; cls?: string }) {
  return <Card><div className="p-4"><p className="text-xs uppercase tracking-wide text-muted-foreground">{label}</p><p className={`mt-1 text-2xl font-semibold tabular-nums ${cls}`}>{value}</p><p className="mt-0.5 text-xs text-muted-foreground">{sub}</p></div></Card>;
}

export default function OsmOperationsPage() {
  const notice = useNotice();
  const act = useAction();
  const [tab, setTab] = useState<Tab>("health");
  const [clearing, setClearing] = useState(false);
  const [fastPoll, setFastPoll] = useState(false);
  const health = useLoad(fetchHealth, [], fastPoll ? 4_000 : 30_000);
  const settings = useLoad(fetchSettings, [], 60_000);
  const h = health.data ?? null, pv = verdict(h), col = h?.collector, st = settings.data?.storage ?? null;
  useEffect(() => { setFastPoll(Boolean(col?.running)); }, [col?.running]);
  const say = (m: string) => notice.show(m);

  const reload = () => { health.reload(); settings.reload(); };
  const scan = async () => { const r = await act.run(() => runScan()); if (r.ok) { say(r.value.already_running ? "A check is already queued or running." : "A check was started. The Health tab shows its progress."); window.setTimeout(reload, 3000); } };
  const stop = async () => { const r = await act.run(stopScan); if (r.ok) { say(r.value.result === "nothing is running" ? "Nothing is running." : r.value.result === "stopping" ? "Asked the running check to stop; it ends at its next step." : "The queued check was cancelled."); window.setTimeout(reload, 2500); } };
  const load30 = async () => { const r = await act.run(() => backfill(30)); if (r.ok) say("Loading the last 30 days of every watched area (quietly, no alerts). It can take a while."); };
  const test = async () => { const r = await act.run(testAlert); if (r.ok) say(r.value.email_sent ? "Test alert logged and e-mailed to the alert recipients." : `Test alert logged. E-mail was not sent: ${r.value.email_error || "not set up"}.`); };
  const demo = async () => { const r = await act.run(seedSample); if (r.ok) say(`Demo data loaded (${r.value.seeded} sample changes) for ${r.value.minutes} minutes on the map, marked [DEMO] and never stored with the real data.`); };
  const clear = async () => { setClearing(false); const r = await act.run(clearAlerts); if (r.ok) say("The alert list was cleared. The bell and the stored edits are kept."); };

  return (
    <div className="space-y-5">
      <PageHeader
        title="OSM operations"
        description="Is the OpenStreetMap monitor running, when does it run, and how much does it keep. To look at the changes, open the monitor on the map."
        actions={<>
          <Button onClick={() => openOnMap()}><MapIcon className="me-2 h-4 w-4" aria-hidden="true" />Open the monitor on the map</Button>
          <Button variant="outline" onClick={reload}><RefreshCw className="me-2 h-4 w-4" aria-hidden="true" />Refresh</Button>
          <Button variant="outline" onClick={() => void scan()} disabled={act.busy}><ScanSearch className="me-2 h-4 w-4" aria-hidden="true" />Scan now</Button>
          {col?.running && <Button variant="outline" onClick={() => void stop()} disabled={act.busy}><OctagonX className="me-2 h-4 w-4" aria-hidden="true" />Stop</Button>}
        </>}
      />
      {notice.node}
      <ErrorNote error={act.error ?? health.error} onRetry={reload} />

      <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
        <Kpi label="Pipeline" value={pv.label} sub={pv.sub} cls={TONE[pv.tone]} />
        <Kpi label="Last good check" value={<span className="text-xl"><Time iso={col?.last_success} relative fallback="never" /></span>} sub={col?.running ? "A check is running now" : col?.schedule ?? "-"} />
        <Kpi label="Next check" value={col?.next_run && !["due now", "on request"].includes(col.next_run) ? <span className="text-xl"><Time iso={col.next_run} relative /></span> : col?.next_run ?? "-"} sub={col?.paused ? "The schedule is paused" : "by the schedule"} />
        <Kpi label="Stored" value={st ? st.edits.toLocaleString() : "-"} sub={st ? `${bytesText(st.est_bytes)} · ${st.edits_per_day_30.toLocaleString()} edits a day lately` : "edits"} />
      </div>

      <Tabs<Tab> label="OSM operations" value={tab} onChange={setTab} tabs={[{ id: "health", label: "Health" }, { id: "schedule", label: "Schedule & storage" }, { id: "tools", label: "Tools" }]} />
      {tab === "health" && <HealthTab health={health.data} onStop={() => void stop()} busy={act.busy} />}
      {tab === "schedule" && <SettingsTab health={h} canEdit />}
      {tab === "tools" && (
        <div className="grid gap-4 lg:grid-cols-2">
          <Section title="Read more history" description="A newly added area loads its own last 30 days by itself. Use this to re-read every watched area.">
            <Button variant="outline" onClick={() => void load30()} disabled={act.busy}><History className="me-2 h-4 w-4" aria-hidden="true" />Load 30 days of history (all areas)</Button>
          </Section>
          <Section title="Alerts" description="Check that alerts reach people, or empty the list shown on the map.">
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" onClick={() => void test()} disabled={act.busy}><AlertTriangle className="me-2 h-4 w-4" aria-hidden="true" />Send a test alert</Button>
              <Button variant="outline" onClick={() => setClearing(true)} disabled={act.busy}><Trash2 className="me-2 h-4 w-4" aria-hidden="true" />Clear the alert list</Button>
            </div>
          </Section>
          <Section title="Demo data" description="Seven sample edits shown on the map for 30 minutes, marked [DEMO], never stored with the real data, never exported or alerted.">
            <Button variant="outline" onClick={() => void demo()} disabled={act.busy}><FlaskConical className="me-2 h-4 w-4" aria-hidden="true" />Show demo data (30 min)</Button>
            <Badge tone="neutral" icon={false} className="ms-3">Safe to use</Badge>
          </Section>
        </div>
      )}
      <ConfirmDialog open={clearing} onOpenChange={setClearing} title="Clear the alert list?" description="The list on the map is emptied from now on. The alerts in GeoInt's bell and the stored edits are kept." confirmLabel="Clear list" destructive onConfirm={clear} />
    </div>
  );
}
