/** Night-light operations (Administration): is the data arriving, when does the collector look, the alert rules, and the runs. Looking at the light is on the map, in the Night lights panel. */
import { useState } from "react";
import { Button, Input } from "@geoint/ui";
import { Map as MapIcon, Play, RefreshCw, TestTube2 } from "lucide-react";
import { Badge, Card, ErrorNote, PageHeader, Section, Spinner, TableScroll, Time, useAction, useLoad, useNotice } from "@app/admin/ui";
import { requestRailPanel } from "@app/lib/rail-panel-signal";
import { setWorkspaceMode } from "@app/lib/workspace-mode";
import { stateOf } from "../feeds/feeds";
import { fetchCollector, fetchHealth, runCollector, fetchSettings, fetchStorage, reprocess, saveSettings, type Settings } from "./api";
import { bytesText, dayText, radianceText, satLabel } from "./logic";

const FIELDS: { key: string; label: string; help: string; step?: number }[] = [
  { key: "drop_percent", label: "Outage (% below normal)", help: "Alert when a place's light is at least this far below its own recent normal. 0 turns it off." },
  { key: "surge_percent", label: "Surge (% above normal)", help: "Alert when it is at least this far above. 0 turns it off." },
  { key: "min_observed_percent", label: "Minimum seen (%)", help: "A night where less of the place carried usable light than this is not trusted (cloud, moon): no verdict, never an alert." },
  { key: "baseline_days", label: "Normal = last N days", help: "The normal is the median of the place's observed nights in this many earlier days." },
  { key: "min_baseline_nights", label: "Nights needed", help: "Fewer earlier nights than this means no normal yet and no verdict." },
  { key: "min_baseline_radiance", label: "Dimmest normal (nW/cm2/sr)", help: "Under this a percentage means nothing, so no verdict.", step: 0.1 },
  { key: "alert_recent_days", label: "Alert only for the last N days", help: "Older nights (a back-fill or a late delivery) are stored but stay quiet." },
];

function Kpi({ label, value, sub }: { label: string; value: string; sub: string }) {
  return <Card><p className="text-xs uppercase tracking-wide text-muted-foreground">{label}</p><p className="mt-1 text-2xl font-semibold tabular-nums">{value}</p><p className="mt-0.5 text-xs text-muted-foreground">{sub}</p></Card>;
}

export default function NightLightOpsPage() {
  const notice = useNotice();
  const act = useAction();
  const health = useLoad(fetchHealth, [], 30_000);
  const settings = useLoad(fetchSettings, [], 0);
  const feeds = useLoad(fetchCollector, [], 15_000);
  const storage = useLoad(fetchStorage, [], 120_000);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [limit, setLimit] = useState("");
  const h = health.data;
  const feed = feeds.data?.feed ?? undefined;
  const st = feed ? stateOf(feed) : null;
  const cfg = settings.data;
  const reload = () => { health.reload(); feeds.reload(); settings.reload(); };

  const run = async (dry: boolean) => {
    if (!feed) return;
    const options: Record<string, unknown> = {};
    if (dry) options.dry_run = true;
    if (Number(limit) > 0) options.limit = Number(limit);
    const r = await act.run(() => runCollector(options));
    if (r.ok) { notice.show(dry ? "A dry run was queued: it lists the nights it would deliver and delivers none." : "A catalog run was queued. It delivers the nights GeoInt does not have yet."); window.setTimeout(reload, 4000); }
  };
  const save = async () => {
    const patch: Record<string, number> = {};
    for (const [k, v] of Object.entries(draft)) if (v.trim() !== "") patch[k] = Number(v);
    const r = await act.run(() => saveSettings(patch as Partial<Settings>));
    if (r.ok) { setDraft({}); settings.reload(); notice.show("Saved."); }
  };
  const again = async () => {
    const days = (h?.runs ?? []).slice(0, 5).map((x) => x.date);
    if (!days.length) return;
    const r = await act.run(() => reprocess([...new Set(days)], true));
    if (r.ok) { notice.show("Measured the latest nights again (quietly: no alerts, no e-mail)."); window.setTimeout(reload, 2000); }
  };

  return (
    <div className="space-y-6">
      <PageHeader title="Night-light operations" description="Is the night-light data arriving, when does the collector look for it, and how are changes judged. The light itself is on the map, in the Night lights panel."
        actions={<><Button variant="outline" onClick={() => { setWorkspaceMode("nightlight"); requestRailPanel("nl-timeline"); window.location.assign("/"); }}><MapIcon className="me-2 h-4 w-4" aria-hidden="true" />Open on the map</Button><Button variant="outline" onClick={reload}><RefreshCw className="me-2 h-4 w-4" aria-hidden="true" />Refresh</Button></>} />
      {notice.node}
      <ErrorNote error={health.error ?? feeds.error ?? settings.error ?? act.error} />
      {!h && health.loading && <Spinner />}
      {h && (
        <>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Kpi label="Health" value={h.verdict === "healthy" ? "Healthy" : h.verdict === "degraded" ? "Out of date" : "No data"} sub={h.checks.find((c) => !c.ok)?.text ?? "every check passes"} />
            <Kpi label="Nights" value={String(h.nights)} sub={h.latest ? `latest ${h.latest}` : "none registered"} />
            <Kpi label="Age of the latest" value={h.age_days === null || h.age_days === undefined ? "-" : `${h.age_days} d`} sub="older than 5 days is flagged" />
            <Kpi label="Last runs" value={String((h.runs ?? []).filter((r) => r.status === "failed").length)} sub="failed of the last 10" />
          </div>
          <Section title="Checks">
            <ul className="space-y-1.5 text-sm">{h.checks.map((c) => <li key={c.name} className="flex items-center gap-2"><Badge tone={c.ok ? "ok" : "bad"}>{c.ok ? "OK" : "Problem"}</Badge>{c.text}</li>)}</ul>
          </Section>
        </>
      )}

      <Section title="Collector" description="The ingestion service looks in the night-light folder and hands GeoInt the nights it does not have. It never downloads from NASA unless a download source is set up and asked for.">
        {!feed && feeds.data && <p className="text-sm text-muted-foreground">{feeds.data.reason ?? "The ingestion service is not reachable."}</p>}
        {feed && (
          <Card><div className="space-y-3">
            <div className="flex flex-wrap items-center gap-2"><Badge tone={st?.tone ?? "neutral"}>{feed.title}</Badge><span className="text-sm">{st?.text}</span></div>
            <p className="text-xs text-muted-foreground">Schedule: {feed.schedule}. Next run: <Time iso={feed.next_run} relative /></p>
            <div className="flex flex-wrap items-end gap-2">
              <label className="text-xs">Newest nights only<Input className="mt-1 h-8 w-28" inputMode="numeric" value={limit} onChange={(e) => setLimit(e.target.value.replace(/\D/g, ""))} placeholder="all" aria-label="Deliver at most this many nights" /></label>
              <Button onClick={() => void run(false)} disabled={act.busy || !feed.configured}><Play className="me-2 h-4 w-4" aria-hidden="true" />Run now</Button>
              <Button variant="outline" onClick={() => void run(true)} disabled={act.busy || !feed.configured}><TestTube2 className="me-2 h-4 w-4" aria-hidden="true" />Dry run</Button>
              <Button variant="outline" onClick={() => void again()} disabled={act.busy || !(h?.runs ?? []).length}>Measure the latest nights again</Button>
            </div>
          </div></Card>)}
      </Section>

      <Section title="How a change is judged" description="Each watched place is compared with its own recent normal. A night where too little of the place was seen is never judged."
        actions={<Button variant="outline" size="sm" onClick={() => window.location.assign("/admin/nl-dashboard?tab=calibration")}>Calibration & accuracy review</Button>}>
        {cfg ? (
          <Card><div className="grid gap-3 sm:grid-cols-2">
            {FIELDS.map((f) => (
              <label key={f.key} className="text-sm">{f.label}
                <Input className="mt-1 h-8" inputMode="decimal" value={draft[f.key] ?? String(cfg.settings[f.key])} onChange={(e) => setDraft((d) => ({ ...d, [f.key]: e.target.value }))} aria-label={f.label} />
                <span className="mt-0.5 block text-xs text-muted-foreground">{f.help} Default {String(cfg.defaults[f.key])}.</span></label>))}
            <div className="flex items-end gap-3 sm:col-span-2">
              <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={Boolean(cfg.settings.alert_enabled)} onChange={(e) => { void act.run(() => saveSettings({ alert_enabled: e.target.checked })).then(() => settings.reload()); }} />Raise alerts and send the e-mail</label>
              <span className="grow" /><Button onClick={() => void save()} disabled={act.busy || Object.keys(draft).length === 0}>Save</Button>
            </div>
          </div></Card>) : <Spinner />}
      </Section>

      <Section title="Data hub: what the night-light volume holds" description="Read-only view of registered products. Keeping or deleting raw granules older than 90 days is done explicitly in Data hub -> Retention."
        actions={<Button variant="outline" size="sm" onClick={() => window.location.assign("/admin/nl-hub?tab=retention")}>Manage 90-day retention</Button>}>
        <ErrorNote error={storage.error} />
        {storage.loading && !storage.data && <Spinner />}
        {storage.data && (
          <>
            <div className="grid gap-3 sm:grid-cols-3">
              <Kpi label="Total size" value={bytesText(storage.data.total_bytes)} sub={`${storage.data.total_files.toLocaleString("en-US")} files`} />
              <Kpi label="Nights" value={String(storage.data.nights.length)} sub={storage.data.oldest ? `${dayText(storage.data.oldest)} to ${dayText(storage.data.newest ?? "")}` : "none"} />
              <Kpi label="Missing files" value={String(storage.data.missing_files)} sub={storage.data.missing_files ? "registered but not on the volume" : "every registered file is there"} />
            </div>
            <TableScroll><table className="w-full text-sm"><thead><tr><th className="px-3 text-start">Night</th><th className="px-3 text-start">Satellites</th><th className="px-3 text-end">Size</th><th className="px-3 text-end">Age</th><th className="px-3 text-start">Notes</th></tr></thead>
              <tbody>{storage.data.nights.map((n) => <tr key={n.date}><td className="px-3 py-1.5">{dayText(n.date)}</td><td className="px-3 py-1.5">{n.satellites.map(satLabel).join(" + ")}</td><td className="px-3 py-1.5 text-end tabular-nums">{bytesText(n.bytes)}</td><td className="px-3 py-1.5 text-end tabular-nums">{n.age_days} d</td>
                <td className="px-3 py-1.5 text-xs">{n.state === "no_light" && <Badge tone="neutral">no accepted light</Badge>}{n.missing > 0 && <Badge tone="bad">{n.missing} file{n.missing === 1 ? "" : "s"} missing</Badge>}</td></tr>)}</tbody></table></TableScroll>
          </>)}
        <Card><div className="space-y-1 text-sm"><p className="font-medium">Downloading new nights from NASA</p>
          <p className="text-xs text-muted-foreground">Not set up. It needs an Earthdata login for the collector, the NASA download source ported into it, and your go for one live download on dev. Until then the collector only registers the nights that are already on the volume (Collector, above).</p></div></Card>
      </Section>

      <Section title="Recent runs">
        {(h?.runs ?? []).length === 0 ? <p className="text-sm text-muted-foreground">No night has been processed yet.</p> : (
          <TableScroll><table className="w-full text-sm"><thead><tr><th className="px-3 text-start">Night</th><th className="px-3 text-start">Status</th><th className="px-3 text-end">Regions</th><th className="px-3 text-end">Alerts</th><th className="px-3 text-start">Started</th></tr></thead>
            <tbody>{(h?.runs ?? []).map((r) => (
              <tr key={r.run_id}><td className="px-3 py-1.5">{r.date}</td>
                <td className="px-3 py-1.5"><Badge tone={r.status === "completed" ? "ok" : r.status === "failed" ? "bad" : "info"}>{r.status}</Badge>{r.quiet && <span className="ms-2 text-xs text-muted-foreground">quiet</span>}{r.error && <span className="ms-2 text-xs text-destructive">{r.error}</span>}</td>
                <td className="px-3 py-1.5 text-end tabular-nums">{r.places_checked}</td><td className="px-3 py-1.5 text-end tabular-nums">{r.alerts_raised}</td><td className="px-3 py-1.5"><Time iso={r.started_at} relative /></td></tr>))}</tbody></table></TableScroll>)}
        <p className="text-xs text-muted-foreground">The latest night's mean over the whole region is {h?.latest ? "shown on the map" : "not available yet"}. Radiance is nW/cm2/sr; {radianceText(0.5)} is the lowest light that counts.</p>
      </Section>
    </div>
  );
}
