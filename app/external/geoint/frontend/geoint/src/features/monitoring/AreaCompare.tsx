import { useEffect, useRef, useState } from "react";
import { Button, Input } from "@geoint/ui";
import { ArrowLeft, CalendarSearch, GitCompare, Loader2, MapPin, ScanSearch, Trash2 } from "lucide-react";
import { useOptionalSession } from "../../access/SessionContext";
import { Badge, ErrorNote, Field } from "../../admin/ui";
import { PastPresentDates } from "./PastPresentDates";
import { changeText, deleteComparison, getComparison, isRunning, type Analysis } from "./uploads";
import { showAnalysisOnMap } from "./analysisMap";
import { hasAnalysisReview, openAnalysisReview, reviewable } from "./analysisReview";
import { offerLayerCleanup } from "./layerCleanup";
import { rememberComparison } from "./sessionHistory";
import {
  DATE_PRESETS, checkArea, dayChoices, datesProblem, defaultChangeName, defaultDay, offsetText, picksProblem, presetDates, stageText, startArea,
  type AreaCheck, type GeometryLike, type SideCheck,
} from "./changescan";
import { ApiError } from "./api";
import { needsPassword, type Box } from "./maptools";

export interface AreaShape { key: string; name: string; geometry: GeometryLike; /** How the area was made (kept with the comparison for the Processing history). */ source?: "drawn" | "file" }
type Picks = { before: string | null; after: string | null };
type Phase = "dates" | "choose" | "running";
const POLL_MS = 3000;
export const MAX_AREA_SHAPES = 5;

function errorOf(e: unknown): string { return e instanceof Error ? e.message : String(e); }

/** The choice of ONE side's picture: the requested day when it has pictures, and the nearest days (with their cloud cover and how much of the area they cover) when it has none or
 *  the person prefers another. */
function SideChoice({ title, side, minCoverage, value, onChange, disabled }: { title: string; side: SideCheck; minCoverage: number; value: string | null; onChange: (day: string) => void; disabled?: boolean }) {
  const choices = dayChoices(side, minCoverage);
  return (
    <fieldset className="space-y-1.5" disabled={disabled}>
      <legend className="text-xs font-semibold">{title} · asked for {side.requested}</legend>
      {!side.exact && <p className="text-xs text-amber-700 dark:text-amber-400" role="status">There is no picture of this area on {side.requested}.{choices.length ? " Choose a nearby day:" : ""}</p>}
      {side.exact && !side.usable && <p className="text-xs text-amber-700 dark:text-amber-400" role="status">The picture of {side.requested} covers only part of the area. You can choose a nearby day instead.</p>}
      {choices.length === 0 ? (
        <p className="text-xs text-destructive" role="alert">No picture within {side.window_days} days either side. Go back and choose another date.</p>
      ) : (
        <ul className="space-y-1">
          {choices.map((c) => (
            <li key={c.date}>
              <label className={`flex cursor-pointer items-start gap-2 rounded-md border p-1.5 text-xs ${value === c.date ? "border-primary bg-primary/5" : "border-border"}`}>
                <input type="radio" name={`${title}-day`} className="mt-0.5 h-3.5 w-3.5 accent-[hsl(var(--primary))]" checked={value === c.date} onChange={() => onChange(c.date)} />
                <span className="min-w-0">
                  <strong>{c.date}</strong> <span className="text-muted-foreground">({offsetText(c.offset_days)})</span>
                  {!c.enough && <> <Badge tone="warn">partial cover</Badge></>}
                  <br /><span className="text-muted-foreground">{c.detail}</span>
                </span>
              </label>
            </li>
          ))}
        </ul>
      )}
    </fieldset>
  );
}

/** Change detection on one or more AREAS between two dates, TEMPORARILY. Steps: dates (with quick choices) -> which picture day to use on each side (the requested day, or a nearby day
 *  when it has none) -> run and show. Nothing is saved as a place, scan or history: the result is shown on the map and kept in the person's own list for a few days, then deleted. */
export function AreaCompare({ shapes, onStarted, onLocated }: { shapes: AreaShape[]; onStarted?: () => void; onLocated?: (box: Box) => void }) {
  const session = useOptionalSession();
  const askPassword = needsPassword(session?.session);
  const [phase, setPhase] = useState<Phase>("dates");
  const [past, setPast] = useState("");
  const [present, setPresent] = useState("");
  const [checks, setChecks] = useState<Record<string, AreaCheck>>({});
  const [picks, setPicks] = useState<Record<string, Picks>>({});
  const [runs, setRuns] = useState<Record<string, Analysis | { startError: string }>>({});
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorCode, setErrorCode] = useState("");
  const shown = useRef(new Set<string>());
  const dateProblem = datesProblem(past, present);
  const shapeKey = shapes.map((s) => s.key).join("|");

  // a different drawing starts the steps again
  useEffect(() => { setPhase("dates"); setChecks({}); setPicks({}); setRuns({}); setError(null); shown.current = new Set(); }, [shapeKey]);

  const check = async () => {
    setBusy(true); setError(null); setErrorCode("");
    try {
      const results = await Promise.all(shapes.map(async (s) => [s.key, await checkArea(s.geometry, past, present)] as const));
      const nextChecks: Record<string, AreaCheck> = {}, nextPicks: Record<string, Picks> = {};
      for (const [key, data] of results) {
        nextChecks[key] = data;
        nextPicks[key] = { before: defaultDay(data.before, data.min_coverage_percent), after: defaultDay(data.after, data.min_coverage_percent) };
      }
      setChecks(nextChecks); setPicks(nextPicks); setPhase("choose");
    } catch (e) { setError(errorOf(e)); setErrorCode(e instanceof ApiError ? e.code : ""); } finally { setBusy(false); }
  };

  const problem = shapes.map((s) => picksProblem(picks[s.key]?.before ?? null, picks[s.key]?.after ?? null)).find(Boolean) ?? "";
  const start = async () => {
    setBusy(true); setError(null);
    const next: Record<string, Analysis | { startError: string }> = {};
    for (const s of shapes) {
      try {
        const p = picks[s.key];
        const started = await startArea({ geometry: s.geometry, past, present, pastDay: p.before!, presentDay: p.after!, label: s.name.trim() || defaultChangeName(), password, source: s.source });
        rememberComparison(started.analysis_id);
        next[s.key] = started;
      } catch (e) { next[s.key] = { startError: errorOf(e) }; }
    }
    setRuns(next); setPassword(""); setBusy(false); setPhase("running"); onStarted?.();
  };

  // poll the running comparisons; each finished one with a position goes onto the map once
  useEffect(() => {
    if (phase !== "running") return;
    const live = Object.entries(runs).filter(([, r]) => "analysis_id" in r && isRunning(r));
    if (live.length === 0) return;
    const timer = window.setTimeout(() => {
      void Promise.all(live.map(async ([key, r]) => [key, await getComparison((r as Analysis).analysis_id).catch(() => r)] as const)).then((updated) => {
        setRuns((cur) => ({ ...cur, ...Object.fromEntries(updated) }));
      });
    }, POLL_MS);
    return () => window.clearTimeout(timer);
  }, [phase, runs]);
  useEffect(() => {
    for (const r of Object.values(runs)) {
      if ("analysis_id" in r && r.status === "completed" && !shown.current.has(r.analysis_id)) {
        shown.current.add(r.analysis_id);
        // one result opens straight in the before/after review viewer (corrections and feedback included); several wait for the person to open the one they want.
        // Before the first one is shown the person is asked whether to clear the map, so the result stands out.
        if (hasAnalysisReview() && reviewable(r)) { if (shapes.length === 1) void offerLayerCleanup().then(() => review(r)); }
        else void offerLayerCleanup().then(() => showAnalysisOnMap(r, onLocated));
      }
    }
  }, [runs]);   // eslint-disable-line react-hooks/exhaustive-deps

  const review = async (a: Analysis) => { await openAnalysisReview(a.analysis_id); };      // nothing closes: the window stays open
  const remove = async (key: string, a: Analysis) => {
    await deleteComparison(a.analysis_id).catch(() => undefined);
    setRuns((cur) => { const { [key]: _gone, ...rest } = cur; return rest; });
  };


  if (phase === "dates") {
    return (
      <div className="space-y-2" data-testid="area-compare">
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Quick date choices">
          {DATE_PRESETS.map((p) => <Button key={p.id} type="button" size="sm" variant="outline" className="h-7 px-2 text-xs" disabled={busy} onClick={() => { const d = presetDates(p.id); setPast(d.past); setPresent(d.present); }}>{p.label}</Button>)}
        </div>
        <PastPresentDates past={past} present={present} onPast={setPast} onPresent={setPresent} disabled={busy} />
        {past && present && dateProblem && <p role="alert" className="text-xs text-destructive">{dateProblem}</p>}
        {errorCode === "no_provider" ? (
          <p className="rounded-md border border-amber-300 bg-amber-50 p-2 text-xs text-amber-900 dark:bg-amber-950 dark:text-amber-100" role="alert" data-testid="area-no-provider">
            Satellite pictures are not available on this server yet (no Planet access is configured). Ask an administrator.
          </p>
        ) : <ErrorNote error={error ? new Error(error) : null} />}
        <Button type="button" size="sm" className="w-full" disabled={Boolean(dateProblem) || busy} onClick={() => void check()} title="Looks for satellite pictures of the area on these days. Nothing is downloaded yet." data-testid="area-check">
          {busy ? <><Loader2 className="me-1 h-3.5 w-3.5 animate-spin" aria-hidden="true" />Looking for pictures…</> : <><CalendarSearch className="me-1 h-3.5 w-3.5" aria-hidden="true" />Check the pictures</>}
        </Button>
      </div>
    );
  }

  if (phase === "choose") {
    return (
      <div className="space-y-3" data-testid="area-pick">
        <Button type="button" variant="link" size="sm" className="h-auto p-0 text-xs" onClick={() => setPhase("dates")} disabled={busy}><ArrowLeft className="me-1 h-3 w-3" aria-hidden="true" />Change the dates</Button>
        {shapes.map((s) => {
          const c = checks[s.key];
          if (!c) return null;
          return (
            <section key={s.key} className="space-y-2 rounded-md border p-2" aria-label={s.name || "Area"}>
              {shapes.length > 1 && <h3 className="text-sm font-semibold">{s.name || "Area"}</h3>}
              <p className="text-[11px] text-muted-foreground">{c.facts.area_km2.toLocaleString("en-US", { maximumFractionDigits: 2 })} km² · about {c.facts.tile_count} picture tiles to download per picture</p>
              <SideChoice title="Past picture" side={c.before} minCoverage={c.min_coverage_percent} value={picks[s.key]?.before ?? null} onChange={(d) => setPicks((cur) => ({ ...cur, [s.key]: { ...cur[s.key], before: d } }))} disabled={busy} />
              <SideChoice title="Present picture" side={c.after} minCoverage={c.min_coverage_percent} value={picks[s.key]?.after ?? null} onChange={(d) => setPicks((cur) => ({ ...cur, [s.key]: { ...cur[s.key], after: d } }))} disabled={busy} />
            </section>
          );
        })}
        {problem && <p role="alert" className="text-xs text-destructive">{problem}</p>}
        {askPassword && <Field label="Your password" hint="Needed to download the pictures, as for scans.">{(id) => <Input id={id} type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />}</Field>}
        <ErrorNote error={error ? new Error(error) : null} />
        <Button type="button" size="sm" className="w-full" disabled={Boolean(problem) || busy || (askPassword && !password)} onClick={() => void start()} title="Downloads the two pictures for this comparison only. Nothing is saved as a place or scan; the result is temporary." data-testid="area-run">
          {busy ? <><Loader2 className="me-1 h-3.5 w-3.5 animate-spin" aria-hidden="true" />Starting…</> : <><GitCompare className="me-1 h-3.5 w-3.5" aria-hidden="true" />Detect changes</>}
        </Button>
      </div>
    );
  }

  return (
    <div className="space-y-2" data-testid="area-results" aria-live="polite">
      {shapes.map((s) => {
        const r = runs[s.key];
        if (!r) return null;
        if ("startError" in r) return <div key={s.key} className="rounded-md border border-destructive/40 p-2 text-xs text-destructive" role="alert"><strong>{s.name || "Area"}</strong>: {r.startError}</div>;
        return (
          <div key={s.key} className="space-y-1.5 rounded-md border p-2 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <strong>{r.label ?? s.name ?? "Area"}</strong>
              {r.status === "completed" ? <Badge tone="ok">Done</Badge> : r.status === "failed" ? <Badge tone="bad">Failed</Badge> : <Badge tone="info">Running</Badge>}
            </div>
            {isRunning(r) && <p className="flex items-center gap-2 text-xs text-muted-foreground"><Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />{stageText(r)}</p>}
            {r.status === "failed" && <p className="text-xs text-destructive" role="alert">{stageText(r)}</p>}
            {r.status === "completed" && <p className="text-xs">{changeText(r)} · {r.stats.before_date} → {r.stats.after_date}</p>}
            {(r.stats.warnings ?? []).map((w) => <p key={w} role="note" className="text-xs text-amber-700 dark:text-amber-400">{w}</p>)}
            {r.status === "completed" && (
              <div className="flex flex-wrap gap-1.5">
                {hasAnalysisReview() && reviewable(r)
                  ? <Button type="button" size="sm" className="h-7 px-2 text-xs" onClick={() => void review(r)} data-testid="area-open-review"><ScanSearch className="me-1 h-3 w-3" aria-hidden="true" />Open before/after review</Button>
                  : <Button type="button" size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => void showAnalysisOnMap(r, onLocated)}><MapPin className="me-1 h-3 w-3" aria-hidden="true" />Show on the map</Button>}
                <Button type="button" size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => void remove(s.key, r)} aria-label={`Delete the result for ${r.label ?? "this area"}`}><Trash2 className="me-1 h-3 w-3" aria-hidden="true" />Delete now</Button>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
