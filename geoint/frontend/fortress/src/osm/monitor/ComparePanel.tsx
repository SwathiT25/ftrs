import { Card, ErrorNote, Section, Spinner, useLoad } from "@app/admin/ui";
import { ArrowDownRight, ArrowRight, ArrowUpRight } from "lucide-react";
import { fetchCompare, type Delta } from "./api";
import { barScale, deltaText, deltaTone, distanceText, periodLabel, type Tone } from "./logic";
import type { Target } from "./api";
import { ago } from "../osm";

const PERIODS: [number, string][] = [[1, "24 hours"], [3, "3 days"], [7, "7 days"], [14, "14 days"], [30, "30 days"], [90, "90 days"]];
const TONE_CLASS: Record<Tone, string> = { ok: "text-emerald-600 dark:text-emerald-400", bad: "text-destructive", warn: "text-amber-600 dark:text-amber-400", neutral: "text-muted-foreground", info: "text-primary" };
const CARDS: { key: "edits" | "sensitive" | "editors" | "objects" | "new_objects" | "moved"; label: string; upIs: "bad" | "neutral"; hint: string }[] = [
  { key: "edits", label: "Edits", upIs: "neutral", hint: "Every edited version found" },
  { key: "sensitive", label: "Sensitive", upIs: "bad", hint: "Names, borders, disputes, military, barriers" },
  { key: "editors", label: "Contributors", upIs: "neutral", hint: "Different people editing" },
  { key: "objects", label: "Objects", upIs: "neutral", hint: "Different things edited" },
  { key: "new_objects", label: "New objects", upIs: "neutral", hint: "Created in the period" },
  { key: "moved", label: "Moved", upIs: "bad", hint: "Points that changed position" },
];

function Arrow({ d, tone }: { d: Delta; tone: Tone }) {
  const Icon = d.diff > 0 ? ArrowUpRight : d.diff < 0 ? ArrowDownRight : ArrowRight;
  return <Icon className={`h-4 w-4 ${TONE_CLASS[tone]}`} aria-hidden="true" />;
}

/** Side-by-side bars for one pair of numbers, on a shared scale, so "now" and "before" can be compared by eye. */
function PairBar({ now, before, max }: { now: number; before: number; max: number }) {
  const w = (n: number) => `${n ? Math.max(3, Math.round((100 * n) / Math.max(1, max))) : 0}%`;
  return (
    <div className="space-y-0.5" aria-hidden="true">
      <div className="h-2 rounded bg-blue-500" style={{ width: w(now) }} />
      <div className="h-2 rounded bg-amber-500" style={{ width: w(before) }} />
    </div>
  );
}

/** Past against now: this period and the same length before it, side by side. */
export default function ComparePanel({ region, days, onDays, onOpen, compact = false }: { region: string; days: number; onDays: (d: number) => void; onOpen: (t: Target) => void; compact?: boolean }) {
  const c = useLoad(() => fetchCompare(region, days), [region, days], 60_000);
  const d = c.data;
  const label = d ? periodLabel(d) : null;
  const bars = d ? barScale(d.daily) : [];
  const maxEd = d ? Math.max(1, ...d.top_editors.map((e) => Math.max(e.now, e.before))) : 1;
  const maxTag = d ? Math.max(1, ...d.top_tags.map((t) => Math.max(t.now, t.before))) : 1;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-3">
        <div role="group" aria-label="Period to compare" className="flex flex-wrap gap-1">
          {PERIODS.map(([n, text]) => (
            <button key={n} type="button" aria-pressed={days === n} onClick={() => onDays(n)}
              className={`rounded-full border px-3 py-1 text-xs ${days === n ? "border-primary bg-primary text-primary-foreground" : "hover:bg-accent"}`}>Last {text}</button>
          ))}
        </div>
        {label && (
          <p className="text-sm text-muted-foreground">
            <span className="me-3"><span className="me-1 inline-block h-2.5 w-2.5 rounded-sm bg-blue-500 align-middle" aria-hidden="true" />Now: {label.now}</span>
            <span><span className="me-1 inline-block h-2.5 w-2.5 rounded-sm bg-amber-500 align-middle" aria-hidden="true" />Before: {label.before}</span>
          </p>
        )}
      </div>
      <ErrorNote error={c.error} onRetry={c.reload} />
      {c.loading && !d && <Spinner />}

      {d && (
        <>
          <div className={`grid grid-cols-2 gap-3 ${compact ? "" : "md:grid-cols-3 xl:grid-cols-6"}`}>
            {CARDS.map((k) => {
              const t = d.totals[k.key], tone = deltaTone(t, k.upIs);
              return (
                <Card key={k.key}>
                  <div className="space-y-1 p-3" title={k.hint}>
                    <p className="text-xs text-muted-foreground">{k.label}</p>
                    <p className="text-2xl font-semibold tabular-nums">{t.now.toLocaleString()}</p>
                    <p className={`flex items-center gap-1 text-xs ${TONE_CLASS[tone]}`}><Arrow d={t} tone={tone} />{deltaText(t)}</p>
                    <p className="text-[11px] text-muted-foreground">before: {t.before.toLocaleString()}</p>
                  </div>
                </Card>
              );
            })}
          </div>

          <Section title="Activity, day by day" description="The same days of the two periods, side by side, on one scale.">
            {d.daily.every((x) => x.now === 0 && x.before === 0) ? <p className="text-sm text-muted-foreground">No edits in either period.</p> : (
              <div className="flex h-40 items-end gap-1.5" role="img" aria-label={`Edits per day: ${d.totals.edits.now} now, ${d.totals.edits.before} before`}>
                {d.daily.map((x, i) => (
                  <div key={x.offset} className="flex h-full min-w-0 flex-1 flex-col justify-end" title={`${x.now_date}: ${x.now} now · ${x.before_date}: ${x.before} before`}>
                    <div className="flex h-full items-end justify-center gap-0.5">
                      <div className="w-1/2 rounded-t bg-amber-500" style={{ height: `${bars[i].before}%` }} />
                      <div className="w-1/2 rounded-t bg-blue-500" style={{ height: `${bars[i].now}%` }} />
                    </div>
                    <p className="mt-1 truncate text-center text-[10px] text-muted-foreground">{x.now_date.slice(days === 1 ? 0 : 5)}</p>
                  </div>
                ))}
              </div>
            )}
          </Section>

          <div className={`grid gap-5 ${compact ? "" : "lg:grid-cols-2"}`}>
            <Section title="Who is editing" description="Contributors in the two periods.">
              {d.top_editors.length === 0 ? <p className="text-sm text-muted-foreground">Nobody edited in either period.</p> : (
                <ul className="space-y-3">
                  {d.top_editors.map((e) => (
                    <li key={e.editor} className="grid grid-cols-[minmax(0,10rem)_1fr_auto] items-center gap-3 text-sm">
                      <span className="truncate" title={e.editor}>{e.editor}</span>
                      <PairBar now={e.now} before={e.before} max={maxEd} />
                      <span className="tabular-nums text-xs"><b>{e.now}</b> <span className="text-muted-foreground">/ {e.before}</span>{e.before === 0 && e.now > 0 ? <span className="ms-1 text-primary">new</span> : null}</span>
                    </li>
                  ))}
                </ul>
              )}
            </Section>
            <Section title="What is being changed" description="Tags edited, now against before (added / changed / removed now).">
              {d.top_tags.length === 0 ? <p className="text-sm text-muted-foreground">No tag changes in either period.</p> : (
                <ul className="space-y-3">
                  {d.top_tags.map((t) => (
                    <li key={t.key} className="grid grid-cols-[minmax(0,9rem)_1fr_auto] items-center gap-3 text-sm">
                      <span className="truncate font-mono text-xs" title={t.key}>{t.key}</span>
                      <PairBar now={t.now} before={t.before} max={maxTag} />
                      <span className="whitespace-nowrap tabular-nums text-xs"><b>{t.now}</b> <span className="text-muted-foreground">/ {t.before}</span> <span className="text-muted-foreground">(+{t.added} ~{t.changed} -{t.removed})</span></span>
                    </li>
                  ))}
                </ul>
              )}
            </Section>
          </div>

          <div className={`grid gap-5 ${compact ? "" : "lg:grid-cols-2"}`}>
            <Section title="Sensitive changes now" description="Open one to see its whole version history.">
              {d.sensitive.length === 0 ? <p className="text-sm text-muted-foreground">None in this period.</p> : (
                <ul className="divide-y">
                  {d.sensitive.map((s) => (
                    <li key={`${s.type}${s.osm_id}${s.ts}`}>
                      <button type="button" className="flex w-full items-center justify-between gap-3 py-2 text-start text-sm hover:bg-accent/50" onClick={() => onOpen({ type: s.type as Target["type"], osm_id: s.osm_id, name: s.name })}>
                        <span className="min-w-0 truncate"><b>{s.name || `${s.type}/${s.osm_id}`}</b> <span className="text-muted-foreground">by {s.editor || "unknown"}</span></span>
                        <span className="whitespace-nowrap text-xs text-muted-foreground">{ago(s.ts)}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </Section>
            <Section title="Biggest moves now" description="Points that changed position the most.">
              {d.movers.length === 0 ? <p className="text-sm text-muted-foreground">Nothing moved in this period.</p> : (
                <ul className="divide-y">
                  {d.movers.map((m) => (
                    <li key={`${m.type}${m.osm_id}${m.ts}`}>
                      <button type="button" className="flex w-full items-center justify-between gap-3 py-2 text-start text-sm hover:bg-accent/50" onClick={() => onOpen({ type: m.type as Target["type"], osm_id: m.osm_id, name: m.name })}>
                        <span className="min-w-0 truncate"><b>{m.name || `${m.type}/${m.osm_id}`}</b> <span className="text-muted-foreground">by {m.editor || "unknown"}</span></span>
                        <span className="whitespace-nowrap text-xs"><b>{distanceText(m.displacement_m)}</b> <span className="text-muted-foreground">· {ago(m.ts)}</span></span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </Section>
          </div>
        </>
      )}
    </div>
  );
}
