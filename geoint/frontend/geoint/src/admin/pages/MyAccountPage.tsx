import { useEffect, useState } from "react";
import { useWorkspaceMode } from "../../lib/workspace-mode";
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  Input,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@geoint/ui";
import { CheckCircle2, KeyRound, LogOut, MapPin, ShieldCheck } from "lucide-react";
import { accessApi } from "../../access/client";
import { useSession } from "../../access/SessionContext";
import { useActiveWorkspace } from "../../modules/workspace";
import { friendlyDevice, initials } from "../device";
import { passwordProblem, passwordRuleText } from "../components/invite-password";
import { Badge, Card, ConfirmDialog, CopyField, EmptyState, ErrorNote, Field, PageHeader, PageLoading, SecretDialog, Section, Spinner, TableScroll, Time, useAction, useLoad, useNotice } from "../ui";
import QuotaCard from "../components/QuotaCard";

function ChangePasswordDialog({ minLength, onClose, onDone }: { minLength: number; onClose: () => void; onDone: () => void }) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const { busy, error, run } = useAction();
  const mismatch = confirm !== "" && confirm !== next;
  const nextProblem = next === "" ? null : next === current ? "The new password must differ from the current one." : passwordProblem(next, minLength);   // while typing
  const valid = current !== "" && next !== "" && next === confirm && !nextProblem;
  const submit = async () => {
    if (!valid) return;
    const r = await run(() => accessApi.changePassword(current, next));
    if (r.ok) {
      onDone();
      onClose();
    }
  };
  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Change password</DialogTitle>
          <DialogDescription>Your other sessions will be signed out after the change.</DialogDescription>
        </DialogHeader>
        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
          <Field label="Current password">{(id) => <Input id={id} type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} required />}</Field>
          <Field label="New password" hint={`${passwordRuleText(minLength)} (${next.length} so far) Not a common password, not one you used recently, and not containing your name or username.`} error={nextProblem}>
            {(id) => <Input id={id} type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} aria-invalid={nextProblem ? true : undefined} required />}
          </Field>
          <Field label="Confirm new password" hint={mismatch ? "Passwords do not match." : undefined}>
            {(id) => <Input id={id} type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} aria-invalid={mismatch} required />}
          </Field>
          <ErrorNote error={error} />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" disabled={busy} onClick={onClose}>Cancel</Button>
            <Button type="submit" disabled={busy || !valid}>{busy ? "Changing..." : "Change password"}</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** Night light has its OWN places (regions). Never fall back to the satellite places. */
function useNightRegionCount() {
  const mode = useWorkspaceMode();
  const [state, setState] = useState<{ data: { scope: "all" | "granted"; total: number; of: number } | null; error: string | null; loading: boolean }>({ data: null, error: null, loading: false });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (mode !== "nightlight") { setState({ data: null, error: null, loading: false }); return; }
    let live = true;
    setState({ data: null, error: null, loading: true });
    void fetch("/fortress/nightlight/my-regions", { credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
      .then((j: { scope?: "all" | "granted"; total?: number; of?: number }) => {
        if (live) setState({ data: { scope: j.scope === "granted" ? "granted" : "all", total: j.total ?? 0, of: j.of ?? 0 }, error: null, loading: false });
      })
      .catch(() => { if (live) setState({ data: null, error: "The night-light region list could not be loaded.", loading: false }); });
    return () => { live = false; };
  }, [mode, tick]);
  return { ...state, reload: () => setTick((n) => n + 1) };
}

export default function MyAccountPage() {
  const isNight = useActiveWorkspace().id === "nightlight";
  const nightRegions = useNightRegionCount();
  const { session, refresh } = useSession();
  const sessions = useLoad(() => accessApi.sessions(), []);
  const mine = useLoad(() => accessApi.myRegions(), []);
  const notice = useNotice();
  const [pwOpen, setPwOpen] = useState(false);
  const viaSnsf = (session.user.attributes as Record<string, unknown> | undefined)?.sso === "snsf";      // an SNSF person changes the password in SNSF, not here
  const [revoking, setRevoking] = useState<string | null>(null);
  const items = sessions.data?.items ?? [];

  const name = session.user.name && session.user.name !== session.user.email ? session.user.name : null;
  const ROLE_LABELS: Record<string, string> = { watchstander: "User", osm_analyst: "OSM analyst", gis_user: "GIS user", nightlight_viewer: "Night-light viewer", nightlight_manager: "Night-light manager", customer_admin: "Admin", platform_admin: "Super admin" };
  const roleNames = (session.roles ?? []).map((r) => ROLE_LABELS[r] ?? r.replace(/[_-]/g, " "));

  return (
    <div className="space-y-8">
      <PageHeader title="My account" description="Manage your access, monitored places, security and active sessions." />
      {notice.node}

      <Card className="flex flex-wrap items-center gap-4 p-5">
        <div className="flex h-14 w-14 shrink-0 items-center justify-center rounded-full bg-primary/15 text-lg font-semibold text-primary" aria-hidden="true">{initials(name, session.user.email)}</div>
        <div className="min-w-0 flex-1">
          <p className="truncate text-lg font-semibold">{name ?? session.user.email}</p>
          <p className="truncate text-sm text-muted-foreground">Username <span className="font-medium text-foreground">{session.user.email}</span></p>
          {roleNames.length > 0 && <div className="mt-2 flex flex-wrap gap-1.5">{roleNames.map((r) => <span key={r} className="rounded-full border bg-muted/40 px-2.5 py-0.5 text-xs font-medium">{r}</span>)}</div>}
        </div>
        {viaSnsf ? <p className="text-xs text-muted-foreground">Your password is managed in SNSF.</p> : <Button type="button" variant="outline" onClick={() => setPwOpen(true)}><KeyRound className="me-2 h-4 w-4" aria-hidden="true" />Change password</Button>}
      </Card>

      <div className="grid gap-6 lg:grid-cols-2">
        <Section title="Map access" description={isNight ? "Your night-light regions, kept separate from satellite places." : "Your operational coverage across maps, alerts and the assistant."}>
          <Card className="overflow-hidden p-0">
            {isNight ? (
              <>
                <ErrorNote error={nightRegions.error ? new Error(nightRegions.error) : null} onRetry={nightRegions.reload} />
                {nightRegions.loading && <PageLoading label="Loading your night-light regions…" />}
                {nightRegions.data && (
                  <div className="flex items-start gap-4 p-5">
                    <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary"><MapPin className="h-6 w-6" aria-hidden="true" /></div>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <p className="text-sm font-medium text-muted-foreground">Night-light regions</p>
                        <Badge tone="ok">{nightRegions.data.scope === "all" ? "All regions" : "Selected regions"}</Badge>
                      </div>
                      <p className="mt-1 text-3xl font-semibold tracking-tight tabular-nums">{nightRegions.data.total}</p>
                      <p className="mt-1 text-sm text-muted-foreground">
                        {nightRegions.data.scope === "all"
                          ? `Every one of the ${nightRegions.data.of} night-light regions is available to this account. These are separate from the satellite places.`
                          : `You see ${nightRegions.data.total} of the ${nightRegions.data.of} night-light regions assigned to this account.`}
                      </p>
                    </div>
                  </div>
                )}
              </>
            ) : (
              <>
                <ErrorNote error={mine.error} onRetry={mine.reload} />
                {!mine.data && mine.loading && <PageLoading label="Loading your places…" />}
                {mine.data?.scope === "all" && (
                  <>
                    <div className="flex items-start gap-4 p-5">
                      <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary"><MapPin className="h-6 w-6" aria-hidden="true" /></div>
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <p className="text-sm font-medium text-muted-foreground">Available places</p>
                          <Badge tone="ok">All places</Badge>
                        </div>
                        <p className="mt-1 text-3xl font-semibold tracking-tight tabular-nums">{mine.data.total}</p>
                        <p className="mt-1 text-sm text-muted-foreground">Every monitored place is available to this account.</p>
                      </div>
                    </div>
                    <dl className="grid grid-cols-3 border-t bg-muted/20 text-xs">
                      <div className="border-e p-3"><dt className="text-muted-foreground">Coverage</dt><dd className="mt-1 font-medium">Entire catalogue</dd></div>
                      <div className="border-e p-3"><dt className="text-muted-foreground">Map</dt><dd className="mt-1 font-medium text-emerald-700 dark:text-emerald-400">Available</dd></div>
                      <div className="p-3"><dt className="text-muted-foreground">Alerts</dt><dd className="mt-1 font-medium text-emerald-700 dark:text-emerald-400">Available</dd></div>
                    </dl>
                  </>
                )}
                {mine.data?.scope === "granted" && (mine.data.places.length === 0
                  ? <div className="p-5"><p className="font-medium">No assigned places</p><p className="mt-1 text-sm text-muted-foreground">No places have been assigned to this account yet. Ask an administrator.</p></div>
                  : (
                    <div>
                      <div className="flex items-start gap-4 p-5">
                        <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary"><MapPin className="h-6 w-6" aria-hidden="true" /></div>
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <p className="text-sm font-medium text-muted-foreground">Available places</p>
                            <Badge tone="info">Selected places</Badge>
                          </div>
                          <p className="mt-1 text-3xl font-semibold tracking-tight tabular-nums">{mine.data.total}</p>
                          <p className="mt-1 text-sm text-muted-foreground">Only assigned places appear in this account’s operational views.</p>
                        </div>
                      </div>
                      <div className="border-t bg-muted/20 p-4">
                        <p className="mb-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">Assigned place list</p>
                        <ul className="flex max-h-56 flex-wrap gap-1.5 overflow-y-auto" aria-label="Assigned places">
                          {mine.data.places.map((r) => (
                            <li key={r.location_id} className="inline-flex max-w-full items-center gap-1.5 rounded-full border bg-background px-2.5 py-1 text-xs">
                              <MapPin className="h-3 w-3 shrink-0 text-muted-foreground" aria-hidden="true" />
                              <span className="min-w-0 truncate" title={r.location_name}>{r.location_name}</span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    </div>
                  ))}
              </>
            )}
          </Card>
        </Section>

          <Section title="Password" description="Keep your account protected with a unique password.">
            <Card className="space-y-4">
              <div className="flex items-start gap-3">
                <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-amber-500/10 text-amber-600 dark:text-amber-400">
                  <KeyRound className="h-5 w-5" aria-hidden="true" />
                </div>
                <div>
                  <p className="font-medium">Password protection</p>
                  <p className="mt-1 text-sm text-muted-foreground">Use a password that is unique to GeoInt. Common and weak passwords are blocked automatically.</p>
                </div>
              </div>
              <div className="grid gap-2 text-xs text-muted-foreground sm:grid-cols-2">
                <span className="flex items-center gap-2"><CheckCircle2 className="h-4 w-4 text-emerald-600" aria-hidden="true" />Minimum length enforced</span>
                <span className="flex items-center gap-2"><CheckCircle2 className="h-4 w-4 text-emerald-600" aria-hidden="true" />Common passwords blocked</span>
              </div>
              {viaSnsf ? <p className="text-xs text-muted-foreground">Your password is managed in SNSF.</p> : <Button type="button" variant="outline" onClick={() => setPwOpen(true)}><KeyRound className="me-2 h-4 w-4" aria-hidden="true" />Change password</Button>}
            </Card>
          </Section>

          <Section title="Download quota" description="Your daily download allowance for change results and exports.">
            <Card className="p-4"><QuotaCard /></Card>
          </Section>
      </div>

      <Section title="Where you are signed in" description="Sign out any device you do not recognise.">
        <ErrorNote error={sessions.error} onRetry={sessions.reload} />
        {!sessions.data && sessions.loading && <PageLoading label="Loading your sessions…" />}
        {sessions.data && items.length === 0 && <EmptyState title="No active sessions" />}
        {items.length > 0 && (
          <ul className="divide-y overflow-hidden rounded-xl border bg-card shadow-sm" aria-label="Your sessions">
            {items.map((s) => (
              <li key={s.id} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
                <div className="min-w-0 flex-1">
                  <p className="flex flex-wrap items-center gap-2 text-sm font-medium" title={s.user_agent ?? undefined}>
                    {friendlyDevice(s.user_agent)}
                    {s.current && <Badge tone="info">This device</Badge>}
                    {s.restricted && <Badge tone="warn">{({ password_change: "Needs a new password" } as Record<string, string>)[s.restricted] ?? "Restricted"}</Badge>}
                  </p>
                  <p className="text-xs text-muted-foreground">
                    <span className="font-mono">{s.ip ?? "-"}</span> · last active <Time iso={s.last_seen_at} relative /> · signed in <Time iso={s.created_at} relative />
                  </p>
                </div>
                {!s.current && <Button type="button" size="sm" variant="ghost" onClick={() => setRevoking(s.id)}><LogOut className="me-1 h-4 w-4" aria-hidden="true" />Sign out</Button>}
              </li>
            ))}
          </ul>
        )}
      </Section>

      {pwOpen && <ChangePasswordDialog minLength={session.passwordMinLength ?? 12} onClose={() => setPwOpen(false)} onDone={() => { notice.show("Password changed."); sessions.reload(); }} />}
      <ConfirmDialog
        open={revoking !== null}
        onOpenChange={(o) => !o && setRevoking(null)}
        title="Sign out this session?"
        description="The device will have to sign in again."
        confirmLabel="Sign out"
        destructive
        onConfirm={async () => {
          if (!revoking) return;
          await accessApi.revokeSession(revoking);
          notice.show("Session signed out.");
          sessions.reload();
        }}
      />
    </div>
  );
}
