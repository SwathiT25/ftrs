import { useState } from "react";
import { Button, Input } from "@geoint/ui";
import { Check, UserPlus, X } from "lucide-react";
import { accessApi } from "../../access/client";
import type { AdminRole, SnsfLink } from "../../access/types";
import { Card, ErrorNote, Section, Time, useAction, useLoad } from "../ui";
import { RolePicker } from "./RolePicker";

/** People who signed in with an SNSF account and wait for a GeoInt administrator, plus pre-registration. Hidden when SNSF sign-in is off. */
export function SnsfAccessPanel({ roles, onDone, reloadKey }: { roles: AdminRole[]; onDone: (msg: string) => void; reloadKey: number }) {
  const links = useLoad(() => accessApi.snsfLinks(), [reloadKey]);
  const { busy, error, run } = useAction();
  const [choice, setChoice] = useState<Record<string, string[]>>({});
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState("");
  const [addRoleIds, setAddRoleIds] = useState<string[]>([]);
  const [syncMsg, setSyncMsg] = useState("");
  if (!links.error && !links.data?.sso.enabled) return null;
  const pending = (links.data?.items ?? []).filter((l) => l.approval === "pending");
  const waiting = (links.data?.items ?? []).filter((l) => l.approval === "approved" && !l.bound);
  const assignable = roles.filter((r) => r.role_id !== "platform_admin" && r.assignable !== false);

  const decide = async (l: SnsfLink, approve: boolean) => {
    const selectedRoles = choice[l.user_id] ?? [];
    const r = await run(() => accessApi.decideSnsfLink(l.user_id, approve, approve ? selectedRoles : []));
    if (r.ok) { onDone(`${approve ? "Approved" : "Declined"} ${l.snsf_username}.`); links.reload(); }
  };
  const sync = async () => {
    const r = await run(() => accessApi.syncSnsf());
    if (r.ok && r.value) {
      const c = r.value;
      setSyncMsg(`${c.snsf_accounts} SNSF accounts: ${c.added} added, ${c.disabled} switched off, ${c.re_enabled} switched back on.`);
      links.reload();
      onDone("SNSF accounts brought up to date.");
    }
  };
  const register = async () => {
    const r = await run(() => accessApi.preRegisterSnsf(name.trim(), addRoleIds));
    if (r.ok) { onDone(`${name.trim()} can sign in with their SNSF account.`); setName(""); setAdding(false); links.reload(); }
  };

  return (
    <Section title="SNSF sign-ins" description="People sign in with their SNSF username and password. What they can do here is decided only by you: approve them and choose their role.">
      <ErrorNote error={links.error ?? error} onRetry={links.reload} />
      {pending.length === 0 ? <p className="text-sm text-muted-foreground">No one is waiting for approval.</p> : (
        <ul className="space-y-2">
          {pending.map((l) => (
            <li key={l.user_id}>
              <Card className="flex flex-wrap items-center justify-between gap-3">
                <div className="min-w-0 text-sm">
                  <p><strong>{l.snsf_full_name || l.snsf_username}</strong> <span className="text-muted-foreground">({l.snsf_username})</span></p>
                  <p className="text-xs text-muted-foreground">Tried to sign in <Time iso={l.created_at} relative />{l.snsf_role_hint ? ` · SNSF role: ${l.snsf_role_hint} (not used for access)` : ""}</p>
                </div>
                <div className="flex min-w-56 flex-wrap items-center gap-2">
                  <RolePicker label={`Access for ${l.snsf_username}`} roles={assignable} value={choice[l.user_id] ?? []} onChange={(ids) => setChoice({ ...choice, [l.user_id]: ids })} maxHeightClass="max-h-36" />
                  <Button type="button" size="sm" disabled={busy} onClick={() => void decide(l, true)}><Check className="me-1 h-4 w-4" aria-hidden="true" />Approve</Button>
                  <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void decide(l, false)}><X className="me-1 h-4 w-4" aria-hidden="true" />Decline</Button>
                </div>
              </Card>
            </li>
          ))}
        </ul>
      )}
      {waiting.length > 0 && <p className="mt-3 text-xs text-muted-foreground">Registered, not yet signed in: {waiting.map((l) => l.snsf_username).join(", ")}</p>}
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void sync()}>Bring in all SNSF accounts now</Button>
        {syncMsg ? <span className="text-xs text-muted-foreground">{syncMsg}</span> : <span className="text-xs text-muted-foreground">This also runs by itself every few minutes.</span>}
      </div>
      <div className="mt-3">
        {adding ? (
          <div className="flex flex-wrap items-center gap-2">
            <Input aria-label="SNSF username" placeholder="SNSF username" autoCapitalize="none" spellCheck={false} value={name} onChange={(e) => setName(e.target.value)} className="max-w-xs" />
            <RolePicker label="Access roles" roles={assignable} value={addRoleIds} onChange={setAddRoleIds} maxHeightClass="max-h-36" />
            <Button type="button" size="sm" disabled={busy || !name.trim()} onClick={() => void register()}>Allow</Button>
            <Button type="button" size="sm" variant="outline" onClick={() => setAdding(false)}>Cancel</Button>
          </div>
        ) : (
          <Button type="button" size="sm" variant="outline" onClick={() => setAdding(true)}><UserPlus className="me-1 h-4 w-4" aria-hidden="true" />Allow an SNSF user in advance</Button>
        )}
      </div>
    </Section>
  );
}
