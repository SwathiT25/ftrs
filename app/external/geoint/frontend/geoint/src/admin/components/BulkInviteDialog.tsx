import { useMemo, useState } from "react";
import { starterRoleFor } from "./role-groups";
import { useActiveWorkspace } from "../../modules/workspace";
import { DEFAULT_WORKSPACE } from "../../lib/workspace-mode";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@geoint/ui";
import { Copy, Download } from "lucide-react";
import { accessApi } from "../../access/client";
import type { AdminRole } from "../../access/types";
import { copyTextToClipboard } from "../../lib/clipboard";
import { Checkbox, ErrorNote, Field } from "../ui";
import { makePassword } from "./invite-password";
import { parseBulkUsers, type BulkLine } from "./bulk-users";
import { RolePicker } from "./RolePicker";

type Outcome = { line: BulkLine; ok: boolean; password?: string; token?: string; message?: string };

/** Add several people at once: one per line (a username or an e-mail, then an optional full name). Each gets their own temporary password, or an invitation. */
export function BulkInviteDialog({ roles, minLength, onClose, onDone }: { roles: AdminRole[]; minLength: number; onClose: () => void; onDone: () => void }) {
  const [text, setText] = useState("");
  const workspaceId = useActiveWorkspace().id;
  const [roleIds, setRoleIds] = useState<string[]>(() => {
    const starter = roles.find((r) => r.role_id === starterRoleFor(workspaceId, DEFAULT_WORKSPACE) && r.assignable !== false) ?? roles.find((r) => r.assignable !== false);
    return starter ? [starter.role_id] : [];
  });
  const [invite, setInvite] = useState(false);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(0);
  const [results, setResults] = useState<Outcome[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const parsed = useMemo(() => parseBulkUsers(text), [text]);
  const good = parsed.filter((l) => !l.problem);

  const submit = async () => {
    if (!good.length || !roleIds.length || busy) return;
    setBusy(true); setError(null); setProgress(0);
    const out: Outcome[] = [];
    for (const line of good) {
      try {
        const password = invite ? undefined : makePassword(minLength);
        const r = await accessApi.createUser({ email: line.login, full_name: line.name || line.login, roles: roleIds, send_invite: invite, password });
        out.push({ line, ok: true, password, token: invite ? r.invite_token : undefined });
      } catch (e) {
        out.push({ line, ok: false, message: e instanceof Error ? e.message : "Could not create this user." });
      }
      setProgress(out.length);
    }
    setResults(out); setBusy(false); onDone();
  };

  const sheet = (results ?? []).filter((r) => r.ok).map((r) => (r.password ? `${r.line.login}\t${r.password}` : `${r.line.login}\t${r.token ?? "(invitation sent)"}`)).join("\n");
  const download = () => {
    const url = URL.createObjectURL(new Blob([`username\t${invite ? "invitation token" : "temporary password"}\n${sheet}\n`], { type: "text/tab-separated-values" }));
    const a = document.createElement("a"); a.href = url; a.download = "new-users.tsv"; a.click(); URL.revokeObjectURL(url);
  };

  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add several people</DialogTitle>
          <DialogDescription>{results ? "Done. Share each person's sign-in details with them; the passwords are shown only now." : "One person per line: a username or an e-mail, then (optionally) a comma and the full name."}</DialogDescription>
        </DialogHeader>
        {!results ? (
          <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
            <Field label="People" hint={`${good.length} ready${parsed.length > good.length ? `, ${parsed.length - good.length} to fix` : ""}`}>
              {(id) => <textarea id={id} rows={7} value={text} onChange={(e) => setText(e.target.value)} placeholder={"asha.k, Asha Kumar\nrahul@example.com\nvikram_s"} spellCheck={false} autoCapitalize="none" className="w-full resize-y rounded-md border bg-background px-3 py-2 font-mono text-sm" />}
            </Field>
            {parsed.some((l) => l.problem) && (
              <ul className="space-y-0.5 text-xs text-destructive" aria-label="Lines to fix">
                {parsed.filter((l) => l.problem).slice(0, 6).map((l) => <li key={l.n}>Line {l.n}: {l.problem}</li>)}
              </ul>
            )}
            <RolePicker label="Access roles (the same for everyone)" roles={roles} value={roleIds} onChange={setRoleIds} maxHeightClass="max-h-32" />
            <Checkbox checked={invite} onChange={setInvite} label="Send each person an invitation instead of a password" hint="They pick their own password. Needs an e-mail address on every line. Otherwise each gets their own temporary password, to be changed at first sign-in." />
            <ErrorNote error={error} />
            <div className="flex items-center justify-end gap-2">
              {busy && <span className="me-auto text-sm text-muted-foreground" role="status">Adding {progress} of {good.length}…</span>}
              <Button type="button" variant="outline" disabled={busy} onClick={onClose}>Cancel</Button>
              <Button type="submit" disabled={busy || !good.length || !roleIds.length}>{busy ? "Adding…" : `Add ${good.length || ""} ${good.length === 1 ? "person" : "people"}`.replace("  ", " ")}</Button>
            </div>
          </form>
        ) : (
          <div className="space-y-3">
            <ul className="max-h-72 divide-y overflow-auto rounded-md border text-sm" aria-label="Results">
              {results.map((r) => (
                <li key={r.line.login} className="flex items-baseline justify-between gap-3 px-3 py-1.5">
                  <span className="min-w-0 break-all font-medium">{r.line.login}</span>
                  {r.ok ? <span className="shrink-0 font-mono text-xs">{r.password ?? (r.token ? "token below" : "invited")}</span> : <span className="shrink-0 text-xs text-destructive">{r.message}</span>}
                </li>
              ))}
            </ul>
            <div className="flex flex-wrap justify-end gap-2">
              <Button type="button" variant="outline" disabled={!sheet} onClick={() => void copyTextToClipboard(sheet)}><Copy className="me-2 h-4 w-4" aria-hidden="true" />Copy all</Button>
              <Button type="button" variant="outline" disabled={!sheet} onClick={download}><Download className="me-2 h-4 w-4" aria-hidden="true" />Download</Button>
              <Button type="button" onClick={onClose}>Close</Button>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
