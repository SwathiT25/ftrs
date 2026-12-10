import { Badge, Card, ErrorNote, Section, Spinner, useLoad } from "@app/admin/ui";
import { Activity, ShieldAlert, Users, Waypoints } from "lucide-react";
import { fetchHealth, fetchSummary } from "./api";
import { verdict } from "./logic";
import { ago } from "../osm";

const STATUS_BADGE = { ok: "ok", warn: "warn", fail: "bad", none: "neutral", info: "info" } as const;
const STATUS_LABEL = { ok: "OK", warn: "STALE", fail: "ERROR", none: "WAITING", info: "INFO" } as const;

/**
 * Health & Analytics dock tab (inspired by the standalone OSM Border Monitor):
 * KPI strip, 30-day & monthly velocity charts, top contributors, and regional pipeline health cards.
 */
export default function AnalyticsTab({ region, days = 0, from = "", to = "", onEditor, onRegion }: {
  region: string;
  days?: number;
  from?: string;
  to?: string;
  onEditor: (name: string) => void;
  onRegion: (name: string) => void;
}) {
  const sum = useLoad(() => fetchSummary(region, days, from, to), [region, days, from, to], 60_000);
  const hlt = useLoad(fetchHealth, [], 60_000);
  const s = sum.data;
  const h = hlt.data ?? null;
  const pv = verdict(h);

  if ((sum.loading && !s) || (hlt.loading && !h)) return <Spinner />;
  if (sum.error && !s) return <ErrorNote error={sum.error} onRetry={sum.reload} />;

  const daily = s?.daily ?? [];
  const monthly = s?.monthly ?? [];
  const top = s?.top ?? [];
  const maxDaily = Math.max(1, ...daily.map((d) => d.n));
  const maxMonthly = Math.max(1, ...monthly.map((m) => m.n));
  const maxTop = Math.max(1, ...top.map((t) => t.n));
  const regions = Object.entries(h?.regions ?? {});

  return (
    <div className="space-y-5" data-testid="osm-analytics">
      {Boolean(sum.error || hlt.error) && <ErrorNote error={sum.error ?? hlt.error} onRetry={() => { sum.reload(); hlt.reload(); }} />}

      <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
        <Card className="border-t-2 border-t-blue-500">
          <div className="p-3.5">
            <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              <span>Total Edits</span><Waypoints className="h-4 w-4 text-blue-500" aria-hidden="true" />
            </div>
            <p className="mt-1 text-2xl font-bold tabular-nums">{(s?.edits ?? 0).toLocaleString()}</p>
            <p className="mt-0.5 text-xs text-muted-foreground">
              {(s?.objects ?? 0).toLocaleString()} objects · {region === "All" ? "all areas" : region}
            </p>
          </div>
        </Card>

        <Card className="border-t-2 border-t-red-500">
          <div className="p-3.5">
            <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              <span>Sensitive Changes</span><ShieldAlert className="h-4 w-4 text-red-500" aria-hidden="true" />
            </div>
            <p className="mt-1 text-2xl font-bold tabular-nums text-red-500">{(s?.sensitive ?? 0).toLocaleString()}</p>
            <p className="mt-0.5 text-xs text-muted-foreground">Name / Border / Admin / Displacement</p>
          </div>
        </Card>

        <Card className="border-t-2 border-t-amber-500">
          <div className="p-3.5">
            <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              <span>Active Contributors</span><Users className="h-4 w-4 text-amber-500" aria-hidden="true" />
            </div>
            <p className="mt-1 text-2xl font-bold tabular-nums">{(s?.editors ?? 0).toLocaleString()}</p>
            <p className="mt-0.5 text-xs text-muted-foreground">
              {s?.latest ? `Latest edit ${ago(s.latest)}` : "Unique OSM user accounts"}
            </p>
          </div>
        </Card>

        <Card className="border-t-2 border-t-emerald-500">
          <div className="p-3.5">
            <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              <span>Pipeline Status</span><Activity className="h-4 w-4 text-emerald-500" aria-hidden="true" />
            </div>
            <p className={`mt-1 text-xl font-bold ${pv.tone === "bad" ? "text-destructive" : pv.tone === "warn" ? "text-amber-500" : pv.tone === "ok" ? "text-emerald-500" : ""}`}>
              {pv.label}
            </p>
            <p className="mt-0.5 truncate text-xs text-muted-foreground" title={pv.sub}>
              {h?.collector.schedule ?? pv.sub}
            </p>
          </div>
        </Card>
      </div>

      <div className="grid gap-5 lg:grid-cols-3">
        <Section title="Daily Edit Velocity (30 days)" description="Stored OpenStreetMap modifications per day">
          {daily.every((d) => d.n === 0) ? (
            <p className="text-sm text-muted-foreground">No edits in the last 30 days.</p>
          ) : (
            <div className="flex h-36 items-end gap-1 border-b pb-1 pt-4" role="img" aria-label="Daily edits over the last 30 days">
              {daily.map((d) => (
                <div key={d.d} className="group relative flex h-full flex-1 items-end" title={`${d.d}: ${d.n.toLocaleString()} edit${d.n === 1 ? "" : "s"}`}>
                  <div
                    className={`w-full rounded-t transition-colors ${d.n > 0 ? "bg-blue-500 group-hover:bg-cyan-400" : "bg-muted/40"}`}
                    style={{ height: d.n > 0 ? `${Math.max(5, Math.round((d.n / maxDaily) * 100))}%` : "2px" }}
                  />
                </div>
              ))}
            </div>
          )}
          {daily.length > 0 && (
            <div className="mt-1 flex justify-between text-[10px] text-muted-foreground">
              <span>{daily[0].d.slice(5)}</span>
              <span>{daily[Math.floor(daily.length / 2)]?.d.slice(5)}</span>
              <span>{daily[daily.length - 1].d.slice(5)}</span>
            </div>
          )}
        </Section>

        <Section title="Monthly Edit Velocity" description="Historical border & area edits over up to 18 months">
          {monthly.length === 0 ? (
            <p className="text-sm text-muted-foreground">No monthly history yet.</p>
          ) : (
            <div className="flex h-36 items-end gap-1.5 border-b pb-1 pt-4" role="img" aria-label="Monthly edits">
              {monthly.map((m) => (
                <div key={m.m} className="flex h-full flex-1 flex-col justify-end" title={`${m.m}: ${m.n.toLocaleString()} edits`}>
                  <div className="w-full rounded-t bg-primary transition-colors hover:bg-cyan-400" style={{ height: `${Math.max(6, Math.round((m.n / maxMonthly) * 100))}%` }} />
                </div>
              ))}
            </div>
          )}
          {monthly.length > 0 && (
            <div className="mt-1 flex justify-between gap-1 text-[10px] text-muted-foreground">
              {monthly.map((m) => <span key={m.m} className="min-w-0 flex-1 truncate text-center">{m.m.slice(2)}</span>)}
            </div>
          )}
        </Section>

        <Section title="Top Contributors" description="Click any editor to filter their changes">
          {top.length === 0 ? (
            <p className="text-sm text-muted-foreground">No contributors recorded yet.</p>
          ) : (
            <ul className="space-y-2">
              {top.map((t) => (
                <li key={t.editor}>
                  <button type="button" onClick={() => onEditor(t.editor)} className="flex w-full items-center gap-2 text-start text-xs hover:opacity-85">
                    <span className="w-28 truncate font-medium text-primary hover:underline" title={t.editor}>{t.editor}</span>
                    <span className="h-2 flex-1 overflow-hidden rounded-full bg-muted" aria-hidden="true">
                      <span className="block h-full rounded-full bg-primary" style={{ width: `${Math.max(3, Math.round((t.n / maxTop) * 100))}%` }} />
                    </span>
                    <span className="w-12 text-end font-semibold tabular-nums">{t.n.toLocaleString()}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Section>
      </div>

      <Section title="Regional Pipeline Health" description="Click a region to filter the map and changes to that area">
        {regions.length === 0 ? (
          <p className="text-sm text-muted-foreground">No watched regions configured.</p>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            {regions.map(([name, r]) => (
              <button
                key={name}
                type="button"
                onClick={() => onRegion(name)}
                className={`rounded-lg border p-3 text-start transition-colors hover:border-primary/70 hover:bg-accent/30 ${region === name ? "border-primary bg-primary/5" : "bg-card"}`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-sm font-semibold" title={name}>{name}</span>
                  <Badge tone={r.paused ? "neutral" : STATUS_BADGE[r.status]} icon={false}>
                    {r.paused ? "PAUSED" : STATUS_LABEL[r.status]}
                  </Badge>
                </div>
                <dl className="mt-2 grid grid-cols-2 gap-x-2 gap-y-0.5 text-xs">
                  <dt className="text-muted-foreground">Stored edits</dt><dd className="text-end font-medium tabular-nums">{r.edits.toLocaleString()}</dd>
                  <dt className="text-muted-foreground">Last run</dt><dd className="text-end tabular-nums">{r.last_run ? `${r.last_run.found} found · ${r.last_run.new} new` : "Never"}</dd>
                  <dt className="text-muted-foreground">Last read</dt><dd className="text-end text-muted-foreground">{r.last_run ? ago(r.last_run.ts) : "never"}</dd>
                  <dt className="text-muted-foreground">No coords / unnamed</dt><dd className="text-end tabular-nums">{r.no_coords} / {r.no_name}</dd>
                </dl>
                {r.last_run?.err && <p className="mt-1.5 line-clamp-2 text-[11px] text-destructive" title={r.last_run.err}>{r.last_run.err}</p>}
              </button>
            ))}
          </div>
        )}
      </Section>
    </div>
  );
}
