import { Button } from "@geoint/ui";
import { CheckCircle2, Circle, Loader2, OctagonX } from "lucide-react";
import type { Health } from "./api";
import { RUN_STEPS, runProgress, secondsText } from "./logic";

type Active = NonNullable<Health["collector"]["active"]>;

/** A check that is running now, the way the satellite scan shows its run: a bar with the percentage, the step it is on, what it is doing at this moment, the time gone and a rough time left. */
export default function RunProgress({ active, onStop, busy = false, compact = false }: { active: Active; onStop?: () => void; busy?: boolean; compact?: boolean }) {
  const p = runProgress({ pct: active.pct, stage: active.stage, since: active.since });
  const queued = active.state === "queued";
  const detail = (active.progress ?? "").replace(/^\d\d:\d\d:\d\d UTC · /, "");
  const resumed = active.options.resume_of;
  if (compact) {
    return (
      <div role="status" aria-label="A check is running" className="border-b bg-primary/5 px-3 py-1.5">
        <div className="flex items-center gap-2 text-xs"><Loader2 className="h-3.5 w-3.5 animate-spin text-primary" aria-hidden="true" /><span className="font-medium">{queued ? "Check queued" : "Updating from OpenStreetMap"}</span><span className="ms-auto tabular-nums text-muted-foreground">{Math.round(p.pct)}%{p.etaS !== null ? ` · about ${secondsText(p.etaS)} left` : ""}</span></div>
        <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden="true"><div className="h-full rounded-full bg-primary transition-all duration-700" style={{ width: `${Math.max(2, p.pct)}%` }} /></div>
      </div>
    );
  }
  return (
    <section role="status" aria-live="polite" aria-label="A check is running" className="space-y-3 rounded-lg border border-primary/40 bg-primary/5 p-4">
      <div className="flex flex-wrap items-center gap-3">
        <Loader2 className="h-5 w-5 animate-spin text-primary" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <h3 className="text-base font-semibold">{queued ? "A check is queued" : active.scheduled ? "A scheduled check is running" : "A check is running"}</h3>
          <p className="text-xs text-muted-foreground">
            {p.elapsedS !== null ? `Running for ${secondsText(p.elapsedS)}` : "Starting"}{p.etaS !== null ? ` · about ${secondsText(p.etaS)} left` : ""}
            {active.options.hours ? ` · reading the last ${Math.round(active.options.hours / 24)} days${active.options.quiet ? " quietly (no alerts)" : ""}` : ""}
            {resumed ? ` · resumed after run #${resumed} was cut off by a restart` : ""}
          </p>
        </div>
        <span className="text-2xl font-semibold tabular-nums">{Math.round(p.pct)}%</span>
        {onStop && <Button size="sm" variant="outline" onClick={onStop} disabled={busy}><OctagonX className="me-1.5 h-4 w-4" aria-hidden="true" />Stop</Button>}
      </div>
      <div className="h-2.5 overflow-hidden rounded-full bg-muted" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(p.pct)}><div className="h-full rounded-full bg-primary transition-all duration-700" style={{ width: `${Math.max(2, p.pct)}%` }} /></div>
      <ol className="grid gap-1.5 text-sm sm:grid-cols-2 lg:grid-cols-4" aria-label="Steps">
        {RUN_STEPS.map((st, i) => {
          const done = i < p.step || p.pct >= 100, now = i === p.step && !done && !queued;
          return (
            <li key={st.id} className={`flex items-center gap-2 rounded-md border px-2.5 py-1.5 ${now ? "border-primary bg-background font-medium" : done ? "text-muted-foreground" : "text-muted-foreground/70"}`}>
              {done ? <CheckCircle2 className="h-4 w-4 text-emerald-500" aria-hidden="true" /> : now ? <Loader2 className="h-4 w-4 animate-spin text-primary" aria-hidden="true" /> : <Circle className="h-4 w-4" aria-hidden="true" />}{st.label}
            </li>
          );
        })}
      </ol>
      {detail && <p className="text-sm"><span className="text-muted-foreground">Now: </span>{detail}</p>}
    </section>
  );
}
