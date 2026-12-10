import { useState, type MouseEvent, type ReactNode } from "react";
import { formatDate } from "../../lib/date-format";
import { Button } from "@geoint/ui";
import { Activity, AlertTriangle, ArrowUpRight, CheckCircle2, ClipboardList, Database, MonitorCheck, RefreshCw, ShieldCheck, Users, XCircle, type LucideIcon } from "lucide-react";
import { accessApi, fetchCustomerRegistry } from "../../access/client";
import type { HealthResult } from "../../access/types";
import { Suspense } from "react";
import { useCustomerSlot } from "../../modules/registry";
import { plainHealthName } from "../plain";
import SecurityPage from "./SecurityPage";
import { Badge, Card, ErrorNote, PageHeader, PageLoading, Section, Spinner, useAction, useLoad } from "../ui";

function HealthRow({ h }: { h: HealthResult }) {
  const Icon = h.ok ? CheckCircle2 : h.severity === "warning" ? AlertTriangle : XCircle;
  const color = h.ok ? "text-emerald-600 dark:text-emerald-400" : h.severity === "warning" ? "text-amber-600 dark:text-amber-400" : "text-red-600 dark:text-red-400";
  return (
    <li className="flex items-start gap-3 px-4 py-3">
      <span className={`mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-muted ${color}`}>
        <Icon className="h-4 w-4" aria-hidden="true" />
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-sm font-medium">{plainHealthName(h.name)}</p>
          <span className={`text-xs font-medium ${color}`}>{h.ok ? "Working" : "Needs attention"}</span>
        </div>
        {h.detail && <p className="mt-1 break-words text-xs leading-5 text-muted-foreground">{h.detail}</p>}
      </div>
    </li>
  );
}

function MetricCard({ icon: Icon, label, value, detail, href, actionLabel, onActionClick, children }: { icon: LucideIcon; label: string; value: string | number; detail: string; href: string; actionLabel: string; onActionClick?: (event: MouseEvent<HTMLAnchorElement>) => void; children?: ReactNode }) {
  return (
    <Card className="group overflow-hidden p-0 transition-shadow hover:shadow-md">
      <div className="p-4">
        <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-primary/10 text-primary">
          <Icon className="h-4 w-4" aria-hidden="true" />
        </span>
        <p className="mt-4 text-sm font-medium text-muted-foreground">{label}</p>
        <p className="mt-1 text-2xl font-semibold tracking-tight">{value}</p>
        <p className="mt-1 text-xs leading-5 text-muted-foreground">{detail}</p>
        {children}
      </div>
      <a href={href} onClick={onActionClick} className="flex min-h-10 items-center justify-between border-t border-border px-4 text-xs font-medium text-primary transition-colors hover:bg-primary/5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring">
        <span>{actionLabel}</span>
        <ArrowUpRight className="h-3.5 w-3.5 transition-transform group-hover:-translate-y-0.5 group-hover:translate-x-0.5" aria-hidden="true" />
      </a>
    </Card>
  );
}

/** A plain summary: is everything working, who is using it, and is the activity log intact. */
export default function OverviewPage() {
  const CustomerOverview = useCustomerSlot("admin.overview");
  const { data, error, loading, reload } = useLoad(() => accessApi.system(), [], 30_000);
  const registry = useLoad(() => fetchCustomerRegistry(), [], 0);
  const verify = useAction();
  const [verdict, setVerdict] = useState<{ ok: boolean; checked: number; problems: string[] } | null>(null);

  const check = async () => {
    setVerdict(null);
    const r = await verify.run(() => accessApi.auditVerify());
    if (r.ok) setVerdict(r.value);
  };

  const failing = data?.health.filter((h) => !h.ok) ?? [];
  const people = data ? Object.entries(data.users) : [];
  const activeCount = data?.users.active ?? 0;
  const label: Record<string, string> = { active: "Active", invited: "Invited, not signed in yet", disabled: "Switched off", locked: "Locked after wrong passwords" };

  return (
    <div className="space-y-6">
      <PageHeader
        title="Overview"
        description="A clear view of system health, access, and recent activity. This page refreshes automatically."
        actions={<Button type="button" variant="outline" onClick={reload} disabled={loading}><RefreshCw className={`me-2 h-4 w-4 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />Refresh</Button>}
      />
      <ErrorNote error={error} onRetry={reload} />
      {!data && loading && <PageLoading label="Checking GeoInt…" />}
      {data && (
        <>
          <div role="status" className={`rounded-2xl border p-5 shadow-sm ${failing.length ? "border-amber-500/50 bg-amber-500/10" : "border-emerald-500/40 bg-emerald-500/10"}`}>
            <div className="flex items-start gap-4">
              <span className={`flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-background/80 ${failing.length ? "text-amber-600 dark:text-amber-400" : "text-emerald-600 dark:text-emerald-400"}`}>
                {failing.length ? <AlertTriangle className="h-5 w-5" aria-hidden="true" /> : <CheckCircle2 className="h-5 w-5" aria-hidden="true" />}
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <p className="text-lg font-semibold">{failing.length ? `${failing.length} thing${failing.length === 1 ? "" : "s"} need${failing.length === 1 ? "s" : ""} attention` : "Everything is working"}</p>
                  <Badge tone={failing.length ? "warn" : "ok"}>{failing.length ? "Review needed" : "Healthy"}</Badge>
                </div>
                <p className="mt-1 text-sm text-muted-foreground">
                  {failing.length
                    ? `${failing.map((h) => plainHealthName(h.name)).join(", ")} ${failing.length === 1 ? "needs" : "need"} attention. The details are in System checks below.`
                    : "All checks passed on the latest automatic refresh."}
                </p>
              </div>
              <div className="hidden text-end text-xs text-muted-foreground sm:block">
                <p>Auto-refresh</p>
                <p className="mt-1 font-medium text-foreground">Every 30 seconds</p>
              </div>
            </div>
          </div>

          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <MetricCard icon={Users} label="Users with access" value={activeCount} detail="Active accounts that can sign in." href="#/users" actionLabel="Manage users">
              {people.some(([k, v]) => k !== "active" && k !== "deleted" && v > 0) && (
                <dl className="mt-3 grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 text-xs text-muted-foreground">
                  {people.filter(([k, v]) => k !== "active" && k !== "deleted" && v > 0).map(([k, v]) => <div key={k} className="contents"><dt>{label[k] ?? k}</dt><dd className="text-end font-medium text-foreground">{v}</dd></div>)}
                </dl>
              )}
            </MetricCard>
            <MetricCard icon={MonitorCheck} label="Active sessions" value={data.active_sessions} detail="Devices signed in right now." href="#/sessions" actionLabel="Review sessions" />
            <MetricCard icon={ShieldCheck} label="Sign-in protection" value={data.mode === "enforce" ? "On" : "Review"} detail={data.mode === "enforce" ? "Access rules are enforced." : "Rules are not fully enforced."} href="#/overview" actionLabel="View sign-in rules" onActionClick={(e) => { e.preventDefault(); document.getElementById("sign-in-rules")?.scrollIntoView({ behavior: "smooth", block: "start" }); }} />
            <MetricCard icon={Database} label="Database backup" value={data.backup?.latest?.verified ? "Verified" : "Review"} detail={data.backup?.latest?.created_at ? `Latest backup ${data.backup.latest.age_hours ?? "?"} hours ago.` : "No verified backup reported."} href="#/overview" actionLabel="View system checks" onActionClick={(e) => { e.preventDefault(); document.getElementById("system-checks")?.scrollIntoView({ behavior: "smooth", block: "start" }); }} />
          </div>

          <div id="system-checks" className="grid items-start gap-6 xl:grid-cols-[minmax(0,1.15fr)_minmax(20rem,0.85fr)]">
            <Section title="System checks" description={failing.length ? "Items needing attention are shown first." : "Everything below is working."}>
              <Card className="overflow-hidden p-0">
                <ul className="divide-y" aria-label="System checks">
                  {[...data.health].sort((a, b) => Number(a.ok) - Number(b.ok)).map((h) => <HealthRow key={h.name} h={h} />)}
                  {data.health.length === 0 && <li className="p-4 text-sm text-muted-foreground">No checks to show.</li>}
                </ul>
              </Card>
            </Section>

            <Section title="Activity log" description="A tamper-evident record of sign-ins and administrator changes.">
              <Card className="h-full space-y-5">
                <div className="flex items-start gap-3">
                  <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary"><Activity className="h-4 w-4" aria-hidden="true" /></span>
                  <div className="min-w-0">
                    <p className="text-sm font-semibold">{data.audit.last_seq} entries recorded</p>
                    <p className="mt-1 text-xs leading-5 text-muted-foreground">Review the full history or verify that the record has not been changed.</p>
                  </div>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button type="button" variant="outline" size="sm" onClick={() => void check()} disabled={verify.busy}><ClipboardList className="me-2 h-4 w-4" aria-hidden="true" />{verify.busy ? "Checking…" : "Verify integrity"}</Button>
                  <a href="#/audit" className="inline-flex min-h-9 items-center rounded-md border border-transparent px-3 text-sm font-medium text-primary hover:bg-primary/5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">Open log <ArrowUpRight className="ms-1.5 h-3.5 w-3.5" aria-hidden="true" /></a>
                </div>
                <ErrorNote error={verify.error} />
                {verdict && (verdict.ok
                  ? <p role="status"><Badge tone="ok">All {verdict.checked} entries are intact</Badge></p>
                  : <div role="alert" className="space-y-1"><Badge tone="bad">{verdict.problems.length} problem{verdict.problems.length === 1 ? "" : "s"} found</Badge><ul className="list-disc ps-5 text-sm text-red-600 dark:text-red-400">{verdict.problems.map((p, i) => <li key={i} className="break-words">{p}</li>)}</ul></div>)}
              </Card>
            </Section>
          </div>

          {CustomerOverview && <Suspense fallback={<Spinner />}><CustomerOverview /></Suspense>}

          <details className="rounded-lg border">
            <summary className="cursor-pointer select-none px-4 py-3 text-sm font-medium">Technical details (for the person who maintains the system)</summary>
            <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1 border-t p-4 text-sm">
              <dt className="text-muted-foreground">Access mode</dt><dd>{data.mode}</dd>
              <dt className="text-muted-foreground">Module / customer</dt><dd>{data.module} / {data.customer}</dd>
              <dt className="text-muted-foreground">Registered customers</dt>
              <dd>{registry.data?.customers.length
                ? registry.data.customers.map((c) => `${c.display_name} ${c.version}${c.active ? " (active)" : ""}${c.compatible ? "" : " — incompatible"}`).join(", ")
                : registry.error ? "Unavailable" : "—"}</dd>
              <dt className="text-muted-foreground">Store</dt><dd>{data.store.engine} (schema {data.store.schema_version})</dd>
              <dt className="text-muted-foreground">Log position</dt><dd>{data.audit.last_seq}{data.audit.last_anchor ? `, last checkpoint ${formatDate(data.audit.last_anchor.anchor_date)}` : ", no checkpoint yet"}</dd>
            </dl>
          </details>

          <div className="border-t border-border pt-8">
            <SecurityPage embedded />
          </div>
        </>
      )}
    </div>
  );
}
