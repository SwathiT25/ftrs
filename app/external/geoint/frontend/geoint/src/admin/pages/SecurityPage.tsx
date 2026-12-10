import { Button } from "@geoint/ui";
import { AlertTriangle, Lock, RefreshCw } from "lucide-react";
import { accessApi } from "../../access/client";
import { Badge, Card, ErrorNote, PageHeader, PageLoading, Section, Spinner, useLoad } from "../ui";

type Policy = Record<string, unknown>;
const obj = (v: unknown): Record<string, unknown> => (v && typeof v === "object" ? (v as Record<string, unknown>) : {});
const yes = (v: unknown) => (v ? "Yes" : "No");

/** The sign-in rules in plain words. The raw settings and key counts are under "Technical details". */
export default function SecurityPage({ embedded = false }: { embedded?: boolean } = {}) {
  const { data, error, loading, reload } = useLoad(() => accessApi.security(), []);
  const policy: Policy = data?.policy ?? {};
  const password = obj(policy.password), lockout = obj(policy.lockout), session = obj(policy.session);

  // The server sends flat keys (password_min_length, lockout_max_failures, session_idle_hours, ...); the nested names are kept as a fallback.
  const pick = (flat: unknown, nested: unknown) => flat ?? nested;
  const idle = pick(policy.session_idle_hours, session.idle_hours), absolute = pick(policy.session_absolute_days, session.absolute_days);
  const rules: [string, string][] = data ? [
    ["Shortest password", `${pick(policy.password_min_length, password.min_length) ?? "?"} characters`],
    ["A password must contain", "an uppercase letter, a lowercase letter, a number and a symbol"],
    ["Wrong passwords before the account locks", `${pick(policy.lockout_max_failures, lockout.max_failures) ?? "?"} tries`],
    ["Signed out after being idle for", idle ? `${idle} hours` : "a while"],
    ["Signed out automatically after", absolute ? `${absolute} days` : "a few days"],
    ["Alert e-mails to people outside the system", yes(policy.external_email_recipients)],
  ] : [];

  return (
    <div className="space-y-6" id={embedded ? "sign-in-rules" : undefined}>
      {embedded ? (
        <div><h2 className="text-lg font-semibold">Sign-in rules</h2><p className="mt-1 text-sm text-muted-foreground">How people sign in and how the system protects itself. These rules are set when the system is installed.</p></div>
      ) : (
        <PageHeader
          title="Sign-in rules"
          description="How people sign in and how the system protects itself. These rules are set when the system is installed."
          actions={<Button type="button" variant="outline" onClick={reload} disabled={loading}><RefreshCw className={`me-2 h-4 w-4 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />Refresh</Button>}
        />
      )}
      <div className="flex items-start gap-2 rounded-md border bg-card px-3 py-2 text-sm"><Lock className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" /><span>You can read these rules here but not change them. To change one, ask the person who installed the system.</span></div>
      <ErrorNote error={error} onRetry={reload} />
      {!data && loading && <PageLoading label="Loading sign-in rules…" />}
      {data && (
        <>
          <div className="grid gap-4 sm:grid-cols-3">
            <Card><h3 className="text-sm font-medium text-muted-foreground">Sign-in required</h3><p className="mt-2"><Badge tone={data.mode === "enforce" ? "ok" : "warn"}>{data.mode === "enforce" ? "Yes, for everyone" : "Not fully"}</Badge></p></Card>
            <Card><h3 className="text-sm font-medium text-muted-foreground">Other websites cannot act for you</h3><p className="mt-2"><Badge tone={data.origin_check === "enforce" ? "ok" : "warn"}>{data.origin_check === "enforce" ? "Protected" : "Not enforced"}</Badge></p></Card>
            <Card><h3 className="text-sm font-medium text-muted-foreground">Map and data tools</h3><p className="mt-2">{data.protect_core_gis ? <Badge tone="ok">Only for signed-in people</Badge> : <Badge tone="warn">Open to anyone who can reach the server</Badge>}</p></Card>
          </div>

          <Section title="The rules">
            <ul className="divide-y rounded-md border">
              {rules.map(([k, v]) => <li key={k} className="flex items-baseline justify-between gap-4 px-3 py-2 text-sm"><span>{k}</span><span className="font-medium">{v}</span></li>)}
            </ul>
          </Section>

          {data.secrets.pepper_rotation_pending && (
            <div role="alert" className="flex items-start gap-2 rounded-md border border-amber-600/50 bg-amber-500/10 px-3 py-2 text-sm text-amber-800 dark:border-amber-400/50 dark:text-amber-200">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
              <span>A change of security keys was started but not finished. Ask the person who maintains the system to complete it.</span>
            </div>
          )}

          <details className="rounded-lg border">
            <summary className="cursor-pointer select-none px-4 py-3 text-sm font-medium">Technical details (for the person who maintains the system)</summary>
            <div className="space-y-3 border-t p-4 text-sm">
              <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1">
                <dt className="text-muted-foreground">Access mode</dt><dd>{data.mode}</dd>
                <dt className="text-muted-foreground">Origin check</dt><dd>{data.origin_check}</dd>
                <dt className="text-muted-foreground">Password keys</dt><dd>{data.secrets.pepper_keys}</dd>
                <dt className="text-muted-foreground">Store</dt><dd>{data.store.engine} (schema {data.store.schema_version})</dd>
                <dt className="text-muted-foreground">Locked settings</dt><dd>{data.locked.length ? data.locked.join(", ") : "none"}</dd>
              </dl>
              <pre className="max-h-64 overflow-auto rounded-md bg-muted p-3 text-xs">{JSON.stringify(data.policy, null, 2)}</pre>
            </div>
          </details>
        </>
      )}
    </div>
  );
}
