import { useState } from "react";
import { useActiveWorkspace } from "../../modules/workspace";
import { formatDateTime } from "../../lib/date-format";
import {
  Button,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  Input,
  Select,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@geoint/ui";
import { Download, MoreHorizontal } from "lucide-react";
import { accessApi } from "../../access/client";
import { useSession } from "../../access/SessionContext";
import type { AdminUser } from "../../access/types";
import { RoleRequestsPanel } from "../components/RoleRequestsPanel";
import { SnsfAccessPanel } from "../components/SnsfAccessPanel";
import { UserManageDialog, type ManageTab } from "../components/UserManageDialog";
import { Badge, Chip, ConfirmDialog, EmptyState, ErrorNote, PageHeader, PageLoading, SecretDialog, Spinner, StatusBadge, TableScroll, Tabs, Time, useDebounced, useLoad, useNotice } from "../ui";
import { downloadExcel } from "../export";
import { listDownloadQuotas } from "../change-items";
import DownloadQuotaPanel from "../components/DownloadQuotaPanel";

const PAGE_SIZE = 25;
type AdminTab = "users" | "quotas";

function acceptLink(purpose: "invite" | "reset", token: string): string {
  const u = new URL("/", window.location.origin);
  u.searchParams.set("access_token", token);
  u.searchParams.set("purpose", purpose);
  return u.toString();
}

type UserAction =
  | { kind: "toggle"; user: AdminUser }
  | { kind: "unlock" | "reset" | "signout"; user: AdminUser };

export default function UsersPage() {
  const { can, session } = useSession();
  const myId = session.user.id;                              // the signed-in administrator's own row gets no self-destructive actions
  const canEdit = can("geoint.admin.users");
  const wsDef = useActiveWorkspace().def;
  const canRegions = can(wsDef?.userRegionsPermission ?? "geoint.admin.regions");
  const [q, setQ] = useState("");
  const dq = useDebounced(q);
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [roleReqKey, setRoleReqKey] = useState(0);
  const notice = useNotice();
  const list = useLoad(() => accessApi.users({ q: dq || undefined, status: status || undefined, limit: PAGE_SIZE, offset }), [dq, status, offset]);
  const roles = useLoad(() => accessApi.roles(), []);
  const quotas = useLoad(() => listDownloadQuotas(), []);
  const giveable = (roles.data?.items ?? []).filter((r) => r.assignable !== false);   // an Admin is never offered the Super admin role
  const security = useLoad(() => accessApi.security(), []);
  // The shortest password is the server's own rule (12 unless the site set it otherwise); 12 is used until it has loaded.
  const pwPolicy = (security.data?.policy ?? {}) as Record<string, unknown>;
  const resetMinutes = Number(pwPolicy.reset_minutes) || 30;
  const minLength = Number((pwPolicy.password as Record<string, unknown> | undefined)?.min_length ?? pwPolicy.password_min_length) || 12;

  const [managing, setManaging] = useState<{ user: AdminUser; tab: ManageTab } | null>(null);
  const [action, setAction] = useState<UserAction | null>(null);
  const [tab, setTab] = useState<AdminTab>("users");
  const canQuotas = can("geoint.admin.system");          // matches the API policy for the quota endpoints
  const [resetResult, setResetResult] = useState<{ email: string; token: string; kind: string; sent: boolean; message: string } | null>(null);

  const total = list.data?.total ?? 0;
  const items = list.data?.items ?? [];
  if (list.data && items.length === 0 && offset > 0 && !list.loading) setOffset(Math.max(0, Math.floor((Math.max(total, 1) - 1) / PAGE_SIZE) * PAGE_SIZE));   // the last person of the last page was removed
  const afterChange = () => { list.reload(); setRoleReqKey((k) => k + 1); };
  const exportRows = () => downloadExcel("geoint-users", [
    { key: "email", label: "Username" }, { key: "full_name", label: "Name" }, { key: "status", label: "Status" },
    { key: "roles", label: "Roles", value: (u) => u.roles.map((r) => r.label ?? r.role_id).join(", ") },
    { key: "last_login_at", label: "Last sign-in" },
  ], items);

  const runAction = async (a: UserAction) => {
    const u = a.user;
    switch (a.kind) {
      case "toggle": {
        const next = u.status === "active" ? "disabled" : "active";
        await accessApi.setUserStatus(u.user_id, next);
        notice.show(`${u.email} ${next === "active" ? "enabled" : "disabled"}.`);
        break;
      }
      case "unlock":
        await accessApi.unlockUser(u.user_id);
        notice.show(`${u.email} unlocked.`);
        break;
      case "reset": {
        const r = await accessApi.issueReset(u.user_id, true);
        setResetResult({ email: u.email, token: r.token, kind: r.kind, sent: r.email_sent, message: r.email_message });
        break;
      }
      case "signout": {
        const r = await accessApi.revokeUserSessions(u.user_id);
        notice.show(`Signed ${u.email} out of ${r.revoked} session(s).`);
        break;
      }
    }
    afterChange();
  };

  const confirmText = (a: UserAction): { title: string; body: string; label: string; destructive: boolean; type?: string } => {
    const e = a.user.email;
    switch (a.kind) {
      case "toggle":
        return a.user.status === "active"
          ? { title: `Disable ${e}?`, body: "They are signed out and cannot sign in until re-enabled.", label: "Disable", destructive: true }
          : { title: `Enable ${e}?`, body: "They will be able to sign in again.", label: "Enable", destructive: false };
      case "unlock":
        return { title: `Unlock ${e}?`, body: "Clears the failed-attempt lockout.", label: "Unlock", destructive: false };
      case "reset":
        return { title: `Reset password for ${e}?`, body: a.user.status === "invited"
          ? "Issues a new one-time invitation link; the old one stops working. It is e-mailed only if the person has an e-mail address."
          : `Their current password and all their sessions stop working now. They must use the one-time reset link (valid for a short time only, ${resetMinutes} minutes) to choose a new password. It is e-mailed only if the person has an e-mail address.`, label: a.user.status === "invited" ? "Re-issue invitation" : "Reset password now", destructive: a.user.status !== "invited" };
      case "signout":
        return { title: `Sign ${e} out everywhere?`, body: "All of their active sessions end immediately.", label: "Sign out everywhere", destructive: true };
    }
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title="Administration"
        description="Manage access for each person and their daily download allowance. Change history lives under Activity & review."
        actions={<>{tab === "users" && items.length > 0 && <Button type="button" variant="outline" onClick={exportRows}><Download className="me-2 h-4 w-4" aria-hidden="true" />Excel</Button>}</>}
      />
      {notice.node}
      <Tabs<AdminTab>
        label="Administration sections"
        value={tab}
        onChange={setTab}
        tabs={[
          { id: "users", label: "People" },
          ...(canQuotas ? [{ id: "quotas" as const, label: "Download quotas" }] : []),
        ]}
      />
      {tab === "quotas" && canQuotas && <DownloadQuotaPanel />}
      {tab === "users" && <>
      {canEdit && <SnsfAccessPanel reloadKey={roleReqKey} roles={giveable} onDone={(m) => { notice.show(m); list.reload(); }} />}
      {canEdit && <RoleRequestsPanel reloadKey={roleReqKey} onDecided={(m) => { notice.show(m); list.reload(); }} />}

      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-48 flex-1">
          <label htmlFor="user-search" className="sr-only">Search users</label>
          <Input id="user-search" type="search" placeholder="Search by username or name..." value={q} onChange={(e) => { setQ(e.target.value); setOffset(0); }} />
        </div>
        <div className="w-44">
          <label htmlFor="user-status" className="sr-only">Filter by status</label>
          <Select id="user-status" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
            <option value="">All statuses</option>
            <option value="active">Active</option>
            <option value="invited">Invited</option>
            <option value="disabled">Disabled</option>
            <option value="locked">Locked</option>
          </Select>
        </div>
      </div>

      <ErrorNote error={list.error ?? roles.error} onRetry={() => { list.reload(); roles.reload(); }} />
      {!list.data && list.loading && <PageLoading label="Loading people…" />}
      {list.data && items.length === 0 && <EmptyState title="No users found" hint={dq || status ? "Try clearing the filters." : "Invite the first user."} />}
      {items.length > 0 && (
        <div className="space-y-2" aria-busy={list.loading}>
          <TableScroll>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Username</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Roles</TableHead>
                  <TableHead>Last sign-in</TableHead>
                  <TableHead>Downloads left today</TableHead>
                  <TableHead><span className="sr-only">Actions</span></TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {items.map((u) => (
                  <TableRow key={u.user_id}>
                    <TableCell>
                      <div className="font-medium [overflow-wrap:anywhere]">{u.email}</div>
                      {u.full_name && u.full_name !== u.email ? <div className="break-words text-xs text-muted-foreground">{u.full_name}</div> : null}
                    </TableCell>
                    <TableCell>
                      <StatusBadge status={u.status} />
                      {u.must_change_password && <div className="mt-1 text-xs text-muted-foreground">Must change password</div>}
                    </TableCell>
                    <TableCell>
                      <div className="flex max-w-64 flex-wrap gap-1">
                        {u.roles.length === 0 && <span className="text-muted-foreground">None</span>}
                        {u.roles.map((r) => (
                          <Chip key={r.role_id} title={r.expires_at ? `Expires ${formatDateTime(r.expires_at)}` : undefined}>{r.label ?? r.role_id}{r.expires_at ? " (expires)" : ""}</Chip>
                        ))}
                      </div>
                    </TableCell>
                    <TableCell className="whitespace-nowrap"><Time iso={u.last_login_at} relative fallback="Never" /></TableCell>
                    <TableCell className="whitespace-nowrap tabular-nums">
                      {(() => {
                        const key = `user:${u.email}`;
                        const limit = quotas.data?.limits.find((l) => l.scope_key === key)?.daily_limit ?? 100;
                        const used = quotas.data?.usage_by_scope[key] ?? 0;
                        return `${Math.max(0, limit - used)} / ${limit}`;
                      })()}
                    </TableCell>
                    <TableCell>
                      <DropdownMenu>
                        <DropdownMenuTrigger asChild>
                          <Button type="button" size="icon" variant="ghost" aria-label={`Actions for ${u.email}`}><MoreHorizontal className="h-4 w-4" aria-hidden="true" /></Button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end">
                          <DropdownMenuItem onSelect={() => setManaging({ user: u, tab: "details" })}>View / edit details</DropdownMenuItem>
                          {canEdit && <DropdownMenuItem onSelect={() => setManaging({ user: u, tab: "roles" })}>Edit roles</DropdownMenuItem>}
                          {canRegions && <DropdownMenuItem onSelect={() => setManaging({ user: u, tab: "regions" })}>Edit regions</DropdownMenuItem>}
                          {canEdit && (
                            <>
                              <DropdownMenuSeparator />
                              {(u.status === "active" || u.status === "disabled") && u.user_id !== myId && (
                                <DropdownMenuItem onSelect={() => setAction({ kind: "toggle", user: u })}>{u.status === "active" ? "Disable" : "Enable"}</DropdownMenuItem>
                              )}
                              {u.status === "locked" && <DropdownMenuItem onSelect={() => setAction({ kind: "unlock", user: u })}>Unlock</DropdownMenuItem>}
                              {u.user_id !== myId && u.status !== "disabled" && (
                                <DropdownMenuItem onSelect={() => setAction({ kind: "reset", user: u })}>{u.status === "invited" ? "Re-issue invitation" : "Reset password"}</DropdownMenuItem>
                              )}
                              {u.user_id !== myId && <DropdownMenuItem onSelect={() => setAction({ kind: "signout", user: u })}>Sign out everywhere</DropdownMenuItem>}
                              {u.user_id === myId && <DropdownMenuItem disabled>{(session.user.attributes as Record<string, unknown> | undefined)?.sso === "snsf" ? "This is you" : "This is you: use My account to change your password"}</DropdownMenuItem>}
                              {u.user_id !== myId && <DropdownMenuSeparator />}
                            </>
                          )}
                        </DropdownMenuContent>
                      </DropdownMenu>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableScroll>
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
            <span>Showing {offset + 1}-{offset + items.length} of {total}</span>
            <div className="flex gap-2">
              <Button type="button" size="sm" variant="outline" disabled={offset === 0 || list.loading} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>Previous</Button>
              <Button type="button" size="sm" variant="outline" disabled={offset + PAGE_SIZE >= total || list.loading} onClick={() => setOffset(offset + PAGE_SIZE)}>Next</Button>
            </div>
          </div>
        </div>
      )}
      </>}

      {managing && (
        <UserManageDialog
          key={managing.user.user_id + managing.tab}
          user={managing.user}
          initialTab={managing.tab}
          canRegions={canRegions}
          onClose={() => setManaging(null)}
          onChanged={afterChange}
          onNotice={notice.show}
        />
      )}
      {action && (() => {
        const t = confirmText(action);
        return (
          <ConfirmDialog
            open
            onOpenChange={(o) => !o && setAction(null)}
            title={t.title}
            description={t.body}
            confirmLabel={t.label}
            destructive={t.destructive}
            typeToConfirm={t.type}
            onConfirm={() => runAction(action)}
          />
        );
      })()}
      <SecretDialog
        open={resetResult !== null}
        onClose={() => setResetResult(null)}
        title={resetResult?.kind === "invite" ? "Invitation issued" : "Password reset issued"}
        description={resetResult?.email}
        fields={resetResult ? [{ label: "One-time link", value: acceptLink(resetResult.kind === "invite" ? "invite" : "reset", resetResult.token) }, { label: "One-time token", value: resetResult.token }] : []}
      >
        {resetResult && <p role="status" className="text-sm">{resetResult.sent ? "E-mail sent." : "Share the link yourself."} {resetResult.message}</p>}
      </SecretDialog>
    </div>
  );
}
