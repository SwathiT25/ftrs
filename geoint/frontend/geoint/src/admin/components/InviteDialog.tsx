import { useState } from "react";
import { starterRoleFor } from "./role-groups";
import { useActiveWorkspace } from "../../modules/workspace";
import { DEFAULT_WORKSPACE } from "../../lib/workspace-mode";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input } from "@geoint/ui";
import { accessApi } from "../../access/client";
import { useSession } from "../../access/SessionContext";
import type { AdminRole, CreateUserResult } from "../../access/types";
import { makePassword, passwordProblem, passwordRuleText } from "./invite-password";
import { isLogin, loginProblem } from "./rules";
import { RolePicker } from "./RolePicker";
import { personalRoleId, planPersonalAccess } from "./personal-access";
import { Checkbox, ErrorNote, Field, useAction, useLoad } from "../ui";

const FULL_NAME_MAX = 200;

export function InviteDialog({ roles, minLength, onClose, onCreated }: { roles: AdminRole[]; minLength: number; onClose: () => void; onCreated: (r: CreateUserResult & { temp_password?: string }) => void }) {
  const { session } = useSession();
  const production = session.sso?.mode === "production";
  const snsfCapable = session.sso?.enabled === true && session.user.attributes?.sso === "snsf";     // an SNSF person can create SNSF accounts
  // Where SNSF sign-in is set up, every person has an SNSF account (and the same person here): there is no GeoInt-only kind.
  const ssoOn = session.sso?.enabled === true;
  const snsf = ssoOn && snsfCapable;
  const [contactEmail, setContactEmail] = useState("");
  const [adminPassword, setAdminPassword] = useState("");
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const workspaceId = useActiveWorkspace().id;
  const [roleIds, setRoleIds] = useState<string[]>(() => {
    const starter = roles.find((r) => r.role_id === starterRoleFor(workspaceId, DEFAULT_WORKSPACE) && r.assignable !== false) ?? roles.find((r) => r.assignable !== false);
    return starter ? [starter.role_id] : [];
  });
  const [override, setOverride] = useState<Set<string> | null>(null);       // what this one person may do, when ticked by hand
  const catalog = useLoad(() => accessApi.permissions().then((x) => x.items), []);
  const [send, setSend] = useState(true);
  const [withPassword, setWithPassword] = useState(true);
  const [password, setPassword] = useState(() => makePassword(minLength));
  const [shown, setShown] = useState(true);
  const { busy, error, run } = useAction();
  const passwordError = withPassword ? passwordProblem(password, minLength) : null;      // shown while typing, not only after "Create user"
  const emailError = loginProblem(email);
  const nameError = name.length > FULL_NAME_MAX ? `Too long: at most ${FULL_NAME_MAX} characters.` : null;
  const contactError = snsf && contactEmail !== "" && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(contactEmail.trim()) ? "Not a valid e-mail address." : null;
  const valid = (!ssoOn || snsfCapable) && isLogin(email) && !nameError && roleIds.length > 0 && !passwordError && (!snsf || (/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(contactEmail.trim()) && adminPassword !== ""));
  const submit = async () => {
    if (!valid) return;
    if (snsf) {
      // The account is created in SNSF with the administrator's own SNSF password (used once, never stored), then registered here with the roles.
      const made = await run(() => accessApi.createSnsfAccount({ username: email.trim(), password, admin_password: adminPassword, full_name: name.trim(), email: contactEmail.trim(), roles: roleIds }));
      if (!made.ok) return;
      let created: CreateUserResult & { temp_password?: string } = {
        user: { user_id: made.value.registered.user_id, email: made.value.username, full_name: name.trim() || made.value.username } as CreateUserResult["user"],
        invite_token: "", email_sent: false, email_message: "", pending_role_requests: [], snsf: true,
      };
      if (override) {
        const plan = planPersonalAccess(roles, roleIds, override);
        const personal = personalRoleId(created.user.user_id);
        const ids = [...plan.sharedIds];
        const saved = await run(async () => {
          if (plan.personalPermissions.length > 0) {
            await accessApi.createRole({ role_id: personal, name: `Custom access: ${created.user.email}`, label: `Custom access: ${created.user.email}`, description: "Capabilities chosen for this one person.", permissions: plan.personalPermissions, region_scope: plan.scope });
            ids.push(personal);
          }
          return ids.length ? accessApi.setUserRoles(created.user.user_id, ids.map((role_id) => ({ role_id }))) : null;
        });
        if (!saved.ok) return;
        if (saved.value) created = { ...created, user: saved.value.user };
      }
      onCreated({ ...created, temp_password: made.value.existing ? "" : password, existing_snsf: made.value.existing === true } as CreateUserResult & { temp_password?: string });
      return;
    }
    const r = await run(() => accessApi.createUser({ email: email.trim(), full_name: name.trim() || email.trim(), roles: roleIds, send_invite: send, password: withPassword ? password : undefined }));
    if (!r.ok) return;
    let created = r.value;
    if (override) {
      // The person exists now: give them their own role with exactly the ticked capabilities.
      const plan = planPersonalAccess(roles, roleIds, override);
      const personal = personalRoleId(created.user.user_id);
      const ids = [...plan.sharedIds];
      const saved = await run(async () => {
        if (plan.personalPermissions.length > 0) {
          await accessApi.createRole({ role_id: personal, name: `Custom access: ${created.user.email}`, label: `Custom access: ${created.user.email}`, description: "Capabilities chosen for this one person.", permissions: plan.personalPermissions, region_scope: plan.scope });
          ids.push(personal);
        }
        return ids.length ? accessApi.setUserRoles(created.user.user_id, ids.map((role_id) => ({ role_id }))) : null;
      });
      if (!saved.ok) return;   // the person was created with the roles chosen above; the message says why the custom set was not applied
      if (saved.value) created = { ...created, user: saved.value.user };
    }
    onCreated(withPassword ? { ...created, temp_password: password } : created);
  };
  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add a user</DialogTitle>
          <DialogDescription>{withPassword ? "You choose a temporary password. The person must replace it with their own the first time they sign in." : "The person sets their own password from a one-time invitation link."}</DialogDescription>
        </DialogHeader>
        {ssoOn && !snsfCapable && <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs">
          People are added through SNSF, and SNSF checks that you are an SNSF administrator. Sign in through SNSF (Satellite Imagery) to add someone.
        </p>}
        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
          <Field label="Username" hint="3–64 letters, digits, dots, dashes or underscores, e.g. kavin_r. No e-mail address is needed." error={emailError}>{(id) => <Input id={id} type="text" autoComplete="off" autoCapitalize="none" spellCheck={false} value={email} onChange={(e) => setEmail(e.target.value)} aria-invalid={emailError ? true : undefined} required />}</Field>
          <Field label="Full name (optional)" hint="Shown next to the username. Leave empty to use the username." error={nameError}>{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} />}</Field>
          {snsf && <>
            <Field label="E-mail address" hint="SNSF needs one for the account (alerts and reports). It is not used to sign in." error={contactError}>{(id) => <Input id={id} type="email" autoComplete="off" value={contactEmail} onChange={(e) => setContactEmail(e.target.value)} />}</Field>
          </>}
          {!snsf && <div role="radiogroup" aria-label="How the person gets access" className="grid grid-cols-2 gap-2 text-sm">
            <button type="button" role="radio" aria-checked={withPassword} onClick={() => setWithPassword(true)} className={`rounded-md border p-2 text-left ${withPassword ? "border-primary bg-primary/10" : ""}`}><strong>Set a password now</strong><span className="block text-xs text-muted-foreground">Share the ID and password yourself</span></button>
            <button type="button" role="radio" aria-checked={!withPassword} onClick={() => setWithPassword(false)} className={`rounded-md border p-2 text-left ${!withPassword ? "border-primary bg-primary/10" : ""}`}><strong>Send an invitation link</strong><span className="block text-xs text-muted-foreground">The person picks their own password</span></button>
          </div>}
          {(withPassword || snsf) && (
            <Field label="Temporary password" hint={`${passwordRuleText(minLength)} (${password.length} so far)`} error={passwordError}>
              {(id) => (
                <div className="flex gap-2">
                  <Input id={id} type={shown ? "text" : "password"} autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} aria-invalid={passwordError ? true : undefined} className="min-w-0 flex-1 font-mono" />
                  <Button type="button" variant="outline" onClick={() => setShown(!shown)}>{shown ? "Hide" : "Show"}</Button>
                  <Button type="button" variant="outline" onClick={() => { setPassword(makePassword(minLength)); setShown(true); }}>New</Button>
                </div>
              )}
            </Field>
          )}
          <RolePicker
            roles={roles}
            value={roleIds}
            onChange={setRoleIds}
            label="Access roles"
            maxHeightClass="max-h-40"
            capabilities={catalog.data ? { catalog: catalog.data, override, onOverride: setOverride } : undefined}
          />
          {!withPassword && <Checkbox checked={send} onChange={setSend} label="Send the invitation by email" hint="Either way you will get the one-time invitation token to share yourself." />}
          {snsf && <Field label="Your SNSF password" hint="To create the account in SNSF as you. It is used once for this and never stored.">{(id) => <Input id={id} type="password" autoComplete="current-password" value={adminPassword} onChange={(e) => setAdminPassword(e.target.value)} />}</Field>}
          <ErrorNote error={error} />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" disabled={busy} onClick={onClose}>Cancel</Button>
            <Button type="submit" disabled={busy || !valid}>{busy ? "Creating..." : snsf ? "Create SNSF account" : withPassword ? "Create user" : send && email.includes("@") ? "Send invitation" : "Create invitation link"}</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
