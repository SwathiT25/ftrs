import { useState } from "react";
import { Button, Input } from "@geoint/ui";
import { Pause, Play, RefreshCw, Square, TestTube2 } from "lucide-react";
import { Badge, Card, EmptyState, ErrorNote, PageHeader, Section, Spinner, TableScroll, Time, useAction, useLoad, useNotice } from "@app/admin/ui";
import { cancelRequest, cancelRun, fetchFeeds, fetchRuns, optionsFor, pauseFeed, resumeFeed, runLabel, stateOf, supportsPlaces, triggerFeed, whenText, type Feed } from "./feeds";

/** Every ingestor in one place: what it is, whether it is set up, when it runs, and buttons to run it now, try it without delivering, pause it or stop a run. */
export default function FeedsPage({ onlyFeed }: { onlyFeed?: string } = {}) {
  const feeds = useLoad(fetchFeeds, [], 8_000);
  const [open, setOpen] = useState<string | null>(null);
  const [places, setPlaces] = useState<Record<string, string>>({});
  const runs = useLoad(() => fetchRuns(open ?? undefined, 12), [open], 10_000);
  const notice = useNotice();
  const act = useAction();
  const list = (feeds.data?.feeds ?? []).filter((f) => (onlyFeed ? f.feed === onlyFeed : f.feed !== "nightlight"));

  const reload = () => { feeds.reload(); runs.reload(); };
  const start = async (f: Feed, dry: boolean) => {
    const r = await act.run(() => triggerFeed(f.feed, optionsFor(f, { dry, places: places[f.feed] })));
    if (r.ok) {
      notice.show(r.value.already_active ? `${f.title} is already queued or running; showing that one.` : dry ? `Dry run of ${f.title} queued: it reads and reports, and delivers nothing.` : `${f.title} queued. It starts within a few seconds.`);
      reload();
    }
  };
  const toggle = async (f: Feed) => { const r = await act.run(() => (f.paused ? resumeFeed(f.feed) : pauseFeed(f.feed))); if (r.ok) feeds.reload(); };
  const stop = async (f: Feed) => {
    const a = f.active_request; if (!a) return;
    const r = await act.run(() => (a.run ? cancelRun(a.run.run_id) : cancelRequest(a.request_id)));
    if (r.ok) { notice.show("Stop requested. A run stops at the next safe point, usually within seconds."); reload(); }
  };

  return (
    <div className="space-y-6">
      <PageHeader title="Data feeds" description="The ingestors that bring data in: OpenStreetMap changes, the imagery on the NAS, change annotations. Each runs in its own container; this page starts them and shows what they did."
        actions={<Button variant="outline" onClick={reload}><RefreshCw className="me-2 h-4 w-4" aria-hidden="true" />Refresh</Button>} />
      {notice.node}
      <ErrorNote error={feeds.error ?? act.error} />
      {feeds.data && !feeds.data.connected && (
        <div role="status" className="rounded-md border border-amber-400/50 bg-amber-50 p-3 text-sm dark:bg-amber-950/30">{feeds.data.reason ?? "The ingestion service is not connected."}</div>
      )}
      {feeds.loading && !feeds.data && <Spinner />}
      {feeds.data?.connected && list.length === 0 && <EmptyState title="No feeds" hint="The ingestion service reported none." />}
      <div className="grid gap-4 lg:grid-cols-2">
        {list.map((f) => {
          const st = stateOf(f);
          const active = Boolean(f.active_request);
          return (
            <Card key={f.feed} className="space-y-3 p-4">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <h3 className="font-medium">{f.title}</h3>
                  <p className="text-xs text-muted-foreground">{f.description}</p>
                </div>
                <Badge tone={st.tone}>{st.tone === "ok" ? "OK" : st.tone === "bad" ? "Problem" : st.tone === "info" ? "Active" : st.tone === "warn" ? "Attention" : "Idle"}</Badge>
              </div>
              <p className="text-sm" role="status">{st.text}</p>
              <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs text-muted-foreground">
                <dt>Schedule</dt><dd className="text-foreground">{f.schedule}</dd>
                <dt>Next run</dt><dd className="text-foreground">{whenText(f)}</dd>
                <dt>Last success</dt><dd className="text-foreground"><Time iso={f.last_success} relative fallback="never" /></dd>
                <dt>Time limit</dt><dd className="text-foreground">{Math.round(f.time_limit_s / 3600)} h</dd>
              </dl>
              {supportsPlaces(f) && f.configured && (
                <Input aria-label={`Places for ${f.title} (optional)`} placeholder="Only these places (optional, comma separated)" value={places[f.feed] ?? ""}
                  onChange={(e) => setPlaces({ ...places, [f.feed]: e.target.value })} />
              )}
              <div className="flex flex-wrap gap-2">
                <Button size="sm" onClick={() => void start(f, false)} disabled={!f.configured || active || act.busy}><Play className="me-1.5 h-4 w-4" aria-hidden="true" />Run now</Button>
                <Button size="sm" variant="outline" onClick={() => void start(f, true)} disabled={!f.configured || active || act.busy} title="Read and report what would be delivered, deliver nothing"><TestTube2 className="me-1.5 h-4 w-4" aria-hidden="true" />Dry run</Button>
                {active && <Button size="sm" variant="outline" onClick={() => void stop(f)} disabled={act.busy}><Square className="me-1.5 h-4 w-4" aria-hidden="true" />Stop</Button>}
                {f.configured && <Button size="sm" variant="ghost" onClick={() => void toggle(f)} disabled={act.busy}><Pause className="me-1.5 h-4 w-4" aria-hidden="true" />{f.paused ? "Resume schedule" : "Pause schedule"}</Button>}
                <Button size="sm" variant="ghost" onClick={() => setOpen(open === f.feed ? null : f.feed)}>{open === f.feed ? "Hide runs" : "Show runs"}</Button>
              </div>
            </Card>
          );
        })}
      </div>
      <Section title={open ? `Recent runs: ${list.find((f) => f.feed === open)?.title ?? open}` : "Recent runs: all feeds"} description="Newest first. A run that is stopped or fails keeps its reason here.">
        <ErrorNote error={runs.error} />
        {runs.data && runs.data.runs.filter((r) => (onlyFeed ? r.feed === onlyFeed : r.feed !== "nightlight")).length === 0 && <EmptyState title="No runs yet" hint="Run a feed above and it will appear here." />}
        {runs.data && runs.data.runs.some((r) => (onlyFeed ? r.feed === onlyFeed : r.feed !== "nightlight")) && (
          <TableScroll>
            <table className="w-full text-sm">
              <thead><tr className="border-b text-left text-xs text-muted-foreground"><th className="px-3 py-2">Run</th><th className="px-3 py-2">Feed</th><th className="px-3 py-2">Status</th><th className="px-3 py-2">Started</th><th className="px-3 py-2">Result</th></tr></thead>
              <tbody>
                {runs.data.runs.filter((r) => (onlyFeed ? r.feed === onlyFeed : r.feed !== "nightlight")).map((r) => (
                  <tr key={r.run_id} className="border-b last:border-0">
                    <td className="px-3 py-2 tabular-nums">#{r.run_id}</td>
                    <td className="px-3 py-2">{list.find((f) => f.feed === r.feed)?.title ?? r.feed}</td>
                    <td className="px-3 py-2"><Badge tone={r.status === "ok" ? "ok" : r.status === "running" ? "info" : r.status === "failed" ? "bad" : "warn"}>{r.status}</Badge></td>
                    <td className="px-3 py-2"><Time iso={r.started_at} relative /></td>
                    <td className="px-3 py-2 text-xs">{runLabel(r)}{r.error ? <span className="block text-destructive">{r.error}</span> : null}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableScroll>
        )}
      </Section>
    </div>
  );
}
