import { Suspense, useEffect, useState, type ComponentType } from "react";
import { useActiveWorkspace } from "../../modules/workspace";
import { isLogin, loginProblem } from "./rules";
import { DateTimeInput } from "../../components/DateInput";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input } from "@geoint/ui";
import { accessApi } from "../../access/client";
import { useSession } from "../../access/SessionContext";
import type { AdminUser } from "../../access/types";
import { toApiIso, toLocalInput } from "../format";
import { listDownloadQuotas, setDownloadQuota } from "../change-items";
import { ErrorNote, Field, Spinner, Tabs, useAction, useLoad } from "../ui";
import { UserRegionsEditor } from "./UserRegionsEditor";
import { RolePicker } from "./RolePicker";
import { isPersonalRole, personalRoleId, planPersonalAccess } from "./personal-access";

export type ManageTab = "details" | "roles" | "regions" | "quota";

function DetailsTab({ user, onUpdated }: { user: AdminUser; onUpdated: (u: AdminUser, msg: string) => void }) {
  const [name, setName] = useState(user.full_name);
  const [login, setLogin] = useState(user.email);
  const { busy, error, run } = useAction();
  const loginOk = isLogin(login);
  const dirty = name !== user.full_name || login.trim().toLowerCase() !== user.email;
  const submit = async () => {
    if (!loginOk) return;
    const r = await run(() => accessApi.updateUser(user.user_id, { full_name: name.trim() || login.trim(), login: login.trim() }));
    if (r.ok) onUpdated(r.value, "User details saved.");
  };
  return (
    <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
      <Field label="Username" hint="What the person types to sign in. Changing it takes effect at once; their password stays the same." error={loginProblem(login) ?? (login.trim() === "" ? "A username is needed." : null)}>{(id) => <Input id={id} value={login} onChange={(e) => setLogin(e.target.value)} autoCapitalize="none" spellCheck={false} aria-invalid={!loginOk} required />}</Field>
      <Field label="Full name (optional)">{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} />}</Field>
      <ErrorNote error={error} />
      <div className="flex justify-end">
        <Button type="submit" disabled={busy || !dirty || !loginOk}>{busy ? "Saving..." : "Save changes"}</Button>
      </div>
    </form>
  );
}

function RolesTab({ user, onUpdated }: { user: AdminUser; onUpdated: (u: AdminUser, msg: string) => void }) {
  const roles = useLoad(() => accessApi.roles(), []);
  const catalog = useLoad(() => accessApi.permissions().then((r) => r.items), []);
  const [override, setOverride] = useState<Set<string> | null>(null);       // what this one person may do, when ticked by hand
  const [roleIds, setRoleIds] = useState<string[]>(() => user.roles.map((r) => r.role_id));
  const [expiryByRole, setExpiryByRole] = useState<Record<string, string>>(() => Object.fromEntries(user.roles.map((r) => [r.role_id, toLocalInput(r.expires_at)])));
  const { busy, error, run } = useAction();
  const [pending, setPending] = useState<string[]>([]);
  const items = roles.data?.items ?? [];
  const { session } = useSession();
  const policy = useLoad(() => accessApi.security().catch(() => null), []);              // may be refused for some admins: then the rule is only told after Save
  const twoPerson = Boolean((policy.data?.policy as Record<string, unknown> | undefined)?.two_person_admin_grants);
  const isMe = user.user_id === session.user.id;
  const ADMIN = new Set(["customer_admin", "platform_admin"]);
  const holdsLocked = user.roles.some((x) => items.find((r) => r.role_id === x.role_id)?.assignable === false);
  const mineLocked = isMe && user.roles.some((x) => ADMIN.has(x.role_id));
  useEffect(() => {
    setRoleIds(user.roles.map((r) => r.role_id));
    setExpiryByRole(Object.fromEntries(user.roles.map((r) => [r.role_id, toLocalInput(r.expires_at)])));
  }, [user.user_id, user.roles]);
  // Role expiry: a date that parses, in the future, at most 5 years ahead (the server's limits), told here rather than after Save.
  const expiryProblem = (v: string): string | null => {
    if (v === "") return null;
    const iso = toApiIso(v);
    if (iso === null) return "Not a valid date and time.";
    const t = Date.parse(iso);
    return t <= Date.now() ? "Must be in the future." : t > Date.now() + 5 * 365 * 86_400_000 ? "At most 5 years ahead." : null;
  };
  const currentExpiry = new Map(user.roles.map((r) => [r.role_id, toLocalInput(r.expires_at)]));
  const unchanged = override === null && roleIds.length === user.roles.length
    && roleIds.every((id) => currentExpiry.has(id) && (expiryByRole[id] ?? "") === currentExpiry.get(id));
  const expiryErrors = roleIds.flatMap((id) => {
    const value = expiryByRole[id] ?? "";
    if (twoPerson && ADMIN.has(id) && !user.roles.some((r) => r.role_id === id) && value) {
      return [`${items.find((r) => r.role_id === id)?.label ?? id} needs another administrator's approval and cannot have an expiry.`];
    }
    const problem = expiryProblem(value);
    return problem ? [`${items.find((r) => r.role_id === id)?.label ?? id}: ${problem}`] : [];
  });
  const submit = async () => {
    setPending([]);
    let finalIds = roleIds;
    if (override) {
      // A hand-picked set is kept as the person's own role: the standard level is replaced by it, shared custom profiles stay.
      const plan = planPersonalAccess(items, roleIds, override);
      const personal = personalRoleId(user.user_id);
      finalIds = [...plan.sharedIds];
      if (plan.personalPermissions.length > 0) {
        const body = { name: `Custom access: ${user.email}`, label: `Custom access: ${user.email}`, description: "Capabilities chosen for this one person.", permissions: plan.personalPermissions, region_scope: plan.scope };
        const saved = await run(() => (items.some((r) => r.role_id === personal) ? accessApi.updateRole(personal, body) : accessApi.createRole({ role_id: personal, ...body })));
        if (!saved.ok) return;
        finalIds.push(personal);
      }
      if (finalIds.length === 0) return;
    }
    const assignments = finalIds.map((id) => ({
      role_id: id,
      expires_at: twoPerson && ADMIN.has(id) && !user.roles.some((r) => r.role_id === id)
        ? null
        : toApiIso(expiryByRole[id] ?? ""),
    }));
    const r = await run(() => accessApi.setUserRoles(user.user_id, assignments));
    if (r.ok) {
      setPending(r.value.pending_role_requests);
      onUpdated(
        r.value.user,
        r.value.pending_role_requests.length ? "Access roles saved. Administrator access needs a second administrator's approval." : "Access roles saved.",
      );
      setOverride(null);
      roles.reload();
      setRoleIds(r.value.user.roles.map((x) => x.role_id));
      setExpiryByRole(Object.fromEntries(r.value.user.roles.map((x) => [x.role_id, toLocalInput(x.expires_at)])));
    }
  };
  const lockedNote = holdsLocked ? "This person has a role only a Super admin can change." : mineLocked ? "You cannot change your own administrator access." : null;
  return (
    <div className="space-y-3">
      {roles.loading && !roles.data && <Spinner />}
      <ErrorNote error={roles.error} onRetry={roles.reload} />
      {lockedNote && <p role="status" className="rounded-md border border-border bg-card px-3 py-2 text-sm">{lockedNote}</p>}
      <p className="text-sm text-muted-foreground">Choose an access level and profiles, then open <em>What this person may do</em> to tick or untick any single capability for this person.</p>
      <RolePicker
        roles={items.filter((r) => r.assignable !== false || user.roles.some((currentRole) => currentRole.role_id === r.role_id))}
        label="Access roles"
        maxHeightClass="max-h-72"
        disabled={Boolean(lockedNote)}
        value={roleIds}
        onChange={setRoleIds}
        capabilities={catalog.data ? { catalog: catalog.data, override, onOverride: setOverride } : undefined}
      />
      {!lockedNote && roleIds.length > 0 && <div className="grid gap-3 sm:grid-cols-2">
        {roleIds.map((id) => {
          const role = items.find((r) => r.role_id === id);
          const needsApproval = twoPerson && ADMIN.has(id) && !user.roles.some((r) => r.role_id === id);
          return needsApproval ? (
            <p key={id} className="rounded-md border border-border bg-card px-3 py-2 text-xs text-muted-foreground">{role?.label ?? id}: a second administrator must approve this grant. It has no expiry.</p>
          ) : (
            <Field key={id} label={`${role?.label ?? id} expiry (optional)`} hint="Up to 5 years ahead." error={expiryProblem(expiryByRole[id] ?? "")}>
              {(inputId) => <DateTimeInput id={inputId} value={expiryByRole[id] ?? ""} onChange={(value) => setExpiryByRole((current) => ({ ...current, [id]: value }))} />}
            </Field>
          );
        })}
      </div>}
      {expiryErrors.length > 0 && <p className="text-sm text-destructive">{expiryErrors.join(" ")}</p>}
      {pending.length > 0 && (
        <div role="status" className="rounded-md border border-border bg-card px-3 py-2 text-sm">
          Pending approval (two-person rule): {pending.join(", ")}. Another administrator must approve these in the role requests panel.
        </div>
      )}
      <ErrorNote error={error} />
      <div className="flex justify-end">
        <Button type="button" onClick={() => void submit()} disabled={busy || (roleIds.length === 0 && !override) || unchanged || Boolean(lockedNote) || expiryErrors.length > 0 || roles.loading}>{busy ? "Saving..." : "Save access"}</Button>
      </div>
    </div>
  );
}

function QuotaTab({ user, onNotice }: { user: AdminUser; onNotice: (msg: string) => void }) {
  const quotas = useLoad(() => listDownloadQuotas(), []);
  const key = `user:${user.email}`;
  const [draft, setDraft] = useState("100");
  const { busy, error, run } = useAction();
  useEffect(() => {
    if (!quotas.data) return;
    const limit = quotas.data.limits.find((l) => l.scope_key === key)?.daily_limit ?? 100;
    setDraft(String(limit));
  }, [quotas.data, key]);
  const limit = quotas.data?.limits.find((l) => l.scope_key === key)?.daily_limit ?? 100;
  const used = quotas.data?.usage_by_scope[key] ?? 0;
  const remaining = Math.max(0, limit - used);
  const save = async () => {
    const value = Number(draft);
    if (!Number.isInteger(value) || value < 0) { onNotice("Enter a whole number of 0 or more."); return; }
    const r = await run(() => setDownloadQuota(key, value));
    if (r.ok) { onNotice(`${user.email} daily limit set to ${value}.`); quotas.reload(); }
  };
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">Set the daily download allowance for this user. Resets every UTC day.</p>
      <ErrorNote error={quotas.error ?? error} onRetry={() => quotas.reload()} />
      {quotas.loading && !quotas.data ? <Spinner /> : (
        <>
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="rounded-lg border bg-card p-3"><p className="text-xs text-muted-foreground">Used today</p><p className="text-xl font-semibold tabular-nums">{used}</p></div>
            <div className="rounded-lg border bg-card p-3"><p className="text-xs text-muted-foreground">Remaining</p><p className={`text-xl font-semibold tabular-nums ${remaining <= 0 ? "text-destructive" : "text-emerald-600 dark:text-emerald-400"}`}>{remaining}</p></div>
            <div className="rounded-lg border bg-card p-3"><p className="text-xs text-muted-foreground">Limit / day</p><p className="text-xl font-semibold tabular-nums">{limit}</p></div>
          </div>
          <div className="flex flex-wrap items-end gap-3 rounded-md border p-3">
            <div className="w-40">
              <Field label="Daily limit">{(id) => <Input id={id} type="number" min={0} value={draft} onChange={(e) => setDraft(e.target.value)} />}</Field>
            </div>
            <Button type="button" onClick={() => void save()} disabled={busy}>{busy ? "Saving..." : "Save limit"}</Button>
          </div>
        </>
      )}
    </div>
  );
}

export function UserManageDialog({
  user,
  initialTab,
  canRegions,
  onClose,
  onChanged,
  onNotice,
}: {
  user: AdminUser;
  initialTab: ManageTab;
  canRegions: boolean;
  onClose: () => void;
  onChanged: () => void;
  onNotice: (msg: string) => void;
}) {
  const [tab, setTab] = useState<ManageTab>(initialTab);
  const WorkspaceEditor = useActiveWorkspace().def?.userRegionsEditor as ComponentType<{ userId: string; onSaved: () => void }> | undefined;      // night light edits its own regions, not the places
  const [current, setCurrent] = useState(user);
  useEffect(() => setCurrent(user), [user]);
  const tabs: { id: ManageTab; label: string }[] = [
    { id: "details", label: "Details" },
    { id: "roles", label: "Roles" },
    { id: "quota", label: "Quota" },
    ...(canRegions ? [{ id: "regions" as const, label: "Regions" }] : []),
  ];
  const updated = (u: AdminUser, msg: string) => {
    setCurrent(u);
    onNotice(msg);
    onChanged();
  };
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>{current.full_name || current.email}</DialogTitle>
          <DialogDescription>{current.email}</DialogDescription>
        </DialogHeader>
        <Tabs label="User sections" tabs={tabs} value={tab} onChange={setTab} />
        <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
          {tab === "details" && <DetailsTab user={current} onUpdated={updated} />}
          {tab === "roles" && <RolesTab user={current} onUpdated={updated} />}
          {tab === "quota" && <QuotaTab user={current} onNotice={onNotice} />}
          {tab === "regions" && canRegions && (WorkspaceEditor ? <Suspense fallback={null}><WorkspaceEditor userId={current.user_id} onSaved={onChanged} /></Suspense> : <UserRegionsEditor userId={current.user_id} onSaved={onChanged} />)}
        </div>
      </DialogContent>
    </Dialog>
  );
}
