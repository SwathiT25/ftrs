import { useEffect, useMemo, useState } from "react";
import { Button, Input } from "@geoint/ui";
import { CalendarClock, Hand, Play, Repeat, Trash2, X } from "lucide-react";
import { Badge, Card, ConfirmDialog, ErrorNote, Section, Spinner, Time, useAction, useLoad, useNotice } from "@app/admin/ui";
import { fetchSettings, purgeOlder, saveSettings, type Health, type ScheduleMode, type Settings } from "./api";
import { bytesText, retentionText, scheduleProblem, secondsText, yearEstimate } from "./logic";

const EVERY = [0.5, 1, 2, 3, 4, 6, 8, 12];
const PRESETS: { label: string; times: string[] }[] = [{ label: "Once a day (02:30)", times: ["02:30"] }, { label: "Twice a day", times: ["02:30", "14:30"] }, { label: "Four times a day", times: ["02:30", "08:30", "14:30", "20:30"] }];
const hoursText = (h: number) => (h < 1 ? `${h * 60} minutes` : `${h} hour${h === 1 ? "" : "s"}`);

const MODES: { id: ScheduleMode; title: string; hint: string; Icon: typeof Hand }[] = [
  { id: "daily", title: "At set times every day", hint: "Pick one or more times of day (India time).", Icon: CalendarClock },
  { id: "interval", title: "Every few hours", hint: "A check every N hours, round the clock.", Icon: Repeat },
  { id: "manual", title: "Only when I press Scan now", hint: "Nothing runs by itself.", Icon: Hand },
];

/** When the monitor runs, how much it stores and how long it keeps it. Administrators change it; everyone who can see the page can read it. */
export default function SettingsTab({ health, canEdit }: { health: Health | null | undefined; canEdit: boolean }) {
  const cfg = useLoad(fetchSettings, [], 60_000);
  const act = useAction();
  const notice = useNotice();
  const s = cfg.data;
  const [mode, setMode] = useState<ScheduleMode>("daily");
  const [times, setTimes] = useState<string[]>(["02:30"]);
  const [every, setEvery] = useState(6);
  const [newTime, setNewTime] = useState("14:30");
  const [keep, setKeep] = useState(0);
  const [purging, setPurging] = useState(false);

  useEffect(() => {
    if (!s) return;
    if (!s.schedule.error) { setMode(s.schedule.mode); setTimes(s.schedule.times.length ? s.schedule.times : ["02:30"]); setEvery(s.schedule.every_hours ?? 6); }
    setKeep(s.retention.days);
  }, [s]);

  const problem = scheduleProblem(mode, times, every);
  const dirtySchedule = !!s && !s.schedule.error && (s.schedule.mode !== mode || (mode === "daily" && s.schedule.times.join() !== times.join()) || (mode === "interval" && s.schedule.every_hours !== every));
  const runsPerDay = mode === "manual" ? 0 : mode === "daily" ? times.length : 24 / every;
  const lastTook = health?.recent_runs.find((r) => r.status === "ok" && r.seconds)?.seconds ?? null;
  const tooOften = mode !== "manual" && lastTook !== null && (mode === "interval" ? every * 3600 < lastTook * 1.2 : false);
  const st = s?.storage ?? null;
  const yearBytes = st ? yearEstimate(st.bytes_per_day_30, keep) : 0;

  const addTime = () => { if (/^\d{2}:\d{2}$/.test(newTime) && !times.includes(newTime)) setTimes([...times, newTime].sort()); };
  const saveSchedule = async () => {
    const r = await act.run(() => saveSettings({ schedule: mode === "manual" ? { mode } : mode === "daily" ? { mode, times } : { mode, every_hours: every } }));
    if (r.ok) { cfg.reload(); notice.show(`Saved: ${r.value.schedule.text}.`); }
  };
  const backToDefault = async () => { const r = await act.run(() => saveSettings({ schedule: { mode: "default" } })); if (r.ok) { cfg.reload(); notice.show("Back to the built-in schedule."); } };
  const saveRetention = async () => { const r = await act.run(() => saveSettings({ retention_days: keep })); if (r.ok) { cfg.reload(); notice.show(`Saved: ${retentionText(keep).toLowerCase()}. Older edits are removed after each check.`); } };
  const purge = async () => { setPurging(false); const r = await act.run(() => purgeOlder(keep)); if (r.ok) { cfg.reload(); notice.show(`Deleted ${r.value.edits.toLocaleString()} edit${r.value.edits === 1 ? "" : "s"} older than ${retentionText(r.value.days).toLowerCase()}.`); } };

  if (!s) return cfg.error ? <ErrorNote error={cfg.error} onRetry={cfg.reload} /> : <Spinner />;
  return (
    <div className="space-y-5">
      {notice.node}
      <ErrorNote error={act.error} />
      {!canEdit && <p role="status" className="rounded-md border p-3 text-sm text-muted-foreground">You can read these settings. Only an administrator can change them.</p>}
      <div className="grid gap-5 xl:grid-cols-2">
        <Section title="When it runs" description="How often the monitor asks OpenStreetMap what changed inside the watched areas.">
          {s.schedule.error ? <p role="alert" className="text-sm text-destructive">The schedule could not be read: {s.schedule.error}</p> : (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center gap-2 rounded-md bg-muted/50 p-3 text-sm">
                <Play className="h-4 w-4 text-primary" aria-hidden="true" /><span>Now: <b>{s.schedule.text}</b></span>
                {!s.schedule.chosen && <Badge tone="neutral" icon={false}>built-in default</Badge>}
                {health?.collector.next_run && !["due now", "on request"].includes(health.collector.next_run) && <span className="ms-auto text-muted-foreground">Next check <Time iso={health.collector.next_run} relative /></span>}
                {health?.collector.paused && <Badge tone="warn" icon={false}>paused in the collector</Badge>}
              </div>
              <div role="radiogroup" aria-label="How the monitor runs" className="grid gap-2 sm:grid-cols-3">
                {MODES.map(({ id, title, hint, Icon }) => (
                  <button key={id} type="button" role="radio" aria-checked={mode === id} disabled={!canEdit} onClick={() => setMode(id)}
                    className={`rounded-lg border p-3 text-start transition-colors disabled:opacity-60 ${mode === id ? "border-primary bg-primary/10" : "hover:bg-accent/50"}`}>
                    <Icon className={`mb-1 h-5 w-5 ${mode === id ? "text-primary" : "text-muted-foreground"}`} aria-hidden="true" />
                    <span className="block text-sm font-medium">{title}</span><span className="block text-xs text-muted-foreground">{hint}</span>
                  </button>
                ))}
              </div>

              {mode === "daily" && (
                <div className="space-y-3">
                  <div className="flex flex-wrap gap-2" aria-label="Times of day">
                    {times.map((t) => (
                      <span key={t} className="inline-flex items-center gap-1 rounded-full border bg-background py-1 ps-3 pe-1 text-sm font-medium tabular-nums">{t}
                        <button type="button" className="rounded-full p-1 text-muted-foreground hover:bg-accent disabled:opacity-40" aria-label={`Remove ${t}`} disabled={!canEdit || times.length === 1} onClick={() => setTimes(times.filter((x) => x !== t))}><X className="h-3.5 w-3.5" aria-hidden="true" /></button></span>
                    ))}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Input type="time" aria-label="Time of day to add" className="w-32" value={newTime} onChange={(e) => setNewTime(e.target.value)} disabled={!canEdit} />
                    <Button type="button" size="sm" variant="outline" onClick={addTime} disabled={!canEdit}>Add this time</Button>
                    <span className="text-xs text-muted-foreground">India time (IST)</span>
                  </div>
                  <div className="flex flex-wrap gap-1.5"><span className="self-center text-xs text-muted-foreground">Quick choices:</span>
                    {PRESETS.map((p) => <button key={p.label} type="button" disabled={!canEdit} onClick={() => setTimes(p.times)} className="rounded-full border px-3 py-1 text-xs hover:bg-accent disabled:opacity-50">{p.label}</button>)}
                  </div>
                </div>
              )}
              {mode === "interval" && (
                <label className="flex flex-wrap items-center gap-2 text-sm">Run every
                  <select className="h-9 rounded-md border bg-background px-2" value={every} disabled={!canEdit} onChange={(e) => setEvery(Number(e.target.value))}>{EVERY.map((h) => <option key={h} value={h}>{hoursText(h)}</option>)}</select>
                </label>
              )}
              <p className="text-sm text-muted-foreground" aria-live="polite">
                {mode === "manual" ? "It will only run when an administrator presses Scan now." : <>That is <b>{runsPerDay % 1 === 0 ? runsPerDay : runsPerDay.toFixed(1)}</b> check{runsPerDay === 1 ? "" : "s"} a day.</>}
                {lastTook !== null && <> The last good check took {secondsText(lastTook)}.</>}
              </p>
              {tooOften && <p role="alert" className="rounded-md border border-amber-400/50 bg-amber-50 p-2 text-sm dark:bg-amber-950/30">The last check took longer than this interval, so checks would run one after another. Choose a longer interval.</p>}
              {problem && <p role="alert" className="text-sm text-destructive">{problem}</p>}
              {canEdit && <div className="flex flex-wrap gap-2"><Button onClick={() => void saveSchedule()} disabled={act.busy || !!problem || !dirtySchedule}>Save schedule</Button>
                {s.schedule.chosen && <Button variant="outline" onClick={() => void backToDefault()} disabled={act.busy}>Back to the default ({s.schedule.default_text})</Button>}</div>}
            </div>
          )}
        </Section>

        <Section title="How long it keeps the history" description="Older edits are deleted after each check. The edits are public OpenStreetMap history, so they can always be loaded again.">
          <div className="space-y-4">
            <div className="flex flex-wrap items-center gap-3">
              <label className="text-sm">Keep edits for
                <select className="ms-2 h-9 rounded-md border bg-background px-2 text-sm" value={keep} disabled={!canEdit} onChange={(e) => setKeep(Number(e.target.value))}>{s.retention.choices.map((d) => <option key={d} value={d}>{retentionText(d)}</option>)}</select></label>
              {canEdit && <Button onClick={() => void saveRetention()} disabled={act.busy || keep === s.retention.days}>Save</Button>}
            </div>
            {st && <p className="text-sm text-muted-foreground">At the last 30 days' pace ({st.edits_per_day_30.toLocaleString()} edits a day) that is about <b>{bytesText(yearBytes)}</b>{keep === 0 || keep > 365 ? " a year" : ""}. A burst of mass editing makes it larger.</p>}
            {canEdit && keep > 0 && <Button variant="outline" onClick={() => setPurging(true)} disabled={act.busy}><Trash2 className="me-2 h-4 w-4" aria-hidden="true" />Delete edits older than {retentionText(keep).toLowerCase()} now</Button>}
            {s.retention.last_purge && <p className="text-xs text-muted-foreground">Last clean-up <Time iso={s.retention.last_purge.at} relative />: {s.retention.last_purge.edits.toLocaleString()} edits older than {retentionText(s.retention.last_purge.days).toLowerCase()} deleted.</p>}
          </div>
        </Section>
      </div>

      <Section title="What is stored" description="The monitor's own tables (edits, their area links, run records). The collector stores no OpenStreetMap data.">
        {!st ? <p className="text-sm text-muted-foreground">Storage figures are shown to administrators.</p> : (
          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4 xl:grid-cols-6">
              {[["Stored edits", st.edits.toLocaleString(), `${st.links.toLocaleString()} area links`], ["Estimated size", bytesText(st.est_bytes), `${bytesText(st.avg_row_bytes)} per edit`],
                ["Last 30 days", st.edits_last_30_days.toLocaleString(), `${st.edits_per_day_30.toLocaleString()} a day`], ["Per day", bytesText(st.bytes_per_day_30), "at that pace"],
                ["Oldest edit", st.oldest ? st.oldest.slice(0, 10) : "none", `${Math.round(st.span_days)} days of history`], ["Run records", st.runs.toLocaleString(), "one per check"], ["Kept shapes", (st.shapes ?? 0).toLocaleString(), `${bytesText(st.shape_bytes ?? 0)}: read once, never again`]].map(([label, value, sub]) => (
                <div key={label} className="rounded-lg border p-3"><p className="text-xs uppercase tracking-wide text-muted-foreground">{label}</p><p className="text-xl font-semibold tabular-nums">{value}</p><p className="text-xs text-muted-foreground">{sub}</p></div>
              ))}
            </div>
            <div className="grid gap-4 lg:grid-cols-2">
              <div><h3 className="mb-2 text-sm font-semibold">By watched area</h3>
                <table className="w-full text-sm"><thead><tr className="border-b text-left text-xs text-muted-foreground"><th className="py-1">Area</th><th className="py-1 text-end">Edits</th><th className="py-1 text-end">Size</th></tr></thead>
                  <tbody>{st.per_area.map((a) => <tr key={a.area} className="border-b last:border-0"><td className="py-1">{a.area}</td><td className="py-1 text-end tabular-nums">{a.edits.toLocaleString()}</td><td className="py-1 text-end tabular-nums">{bytesText(a.est_bytes)}</td></tr>)}</tbody></table></div>
              <div><h3 className="mb-2 text-sm font-semibold">Edits by month</h3><MonthBars months={st.by_month} /></div>
            </div>
            <p className="text-xs text-muted-foreground">Sizes are estimates from the text each edit carries plus database overhead; the database file itself may be a little larger.</p>
          </div>
        )}
      </Section>
      <ConfirmDialog open={purging} onOpenChange={setPurging} title="Delete old edits?" description={`Every stored edit older than ${retentionText(keep).toLowerCase()} is deleted for good from GeoInt (they stay on OpenStreetMap). Alerts already raised are not touched.`} confirmLabel="Delete" destructive onConfirm={purge} />
    </div>
  );
}

function MonthBars({ months }: { months: { month: string; edits: number }[] }) {
  const max = useMemo(() => Math.max(1, ...months.map((m) => m.edits)), [months]);
  if (months.length === 0) return <p className="text-sm text-muted-foreground">Nothing stored yet.</p>;
  return (
    <ul className="space-y-1.5">{months.slice(-12).map((m) => (
      <li key={m.month} className="flex items-center gap-2 text-xs"><span className="w-16 shrink-0 tabular-nums text-muted-foreground">{m.month}</span>
        <span className="h-3 rounded bg-blue-500" style={{ width: `${Math.max(2, (m.edits / max) * 100)}%` }} aria-hidden="true" /><span className="tabular-nums">{m.edits.toLocaleString()}</span></li>))}</ul>
  );
}

