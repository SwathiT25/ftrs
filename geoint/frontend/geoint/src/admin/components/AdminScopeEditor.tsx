import { useEffect, useMemo, useState } from "react";
import { Button } from "@geoint/ui";
import { Info } from "lucide-react";
import { accessApi } from "../../access/client";
import { useSession } from "../../access/SessionContext";
import type { AdminScope } from "../../access/types";
import { ErrorNote, MultiPicker, Section, Spinner, useAction, useLoad } from "../ui";
import { candidateItems, scopeAccess, scopeBody, scopeChanged, scopeNote, scopeSavedText, selectionOf, READ_ONLY_TEXT, type ScopeMode } from "./admin-scope";

/** What the assigned users and the choice look like, and the Save (platform administrators only). */
function ScopeForm({ userId, canChange }: { userId: string; canChange: boolean }) {
  const scope = useLoad(() => accessApi.adminScope(userId), [userId]);
  const users = useLoad(() => (canChange ? accessApi.users({ limit: 500 }).then((r) => r.items) : Promise.resolve([])), [userId, canChange]);
  const [mode, setMode] = useState<ScopeMode>("all");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [stored, setStored] = useState<AdminScope | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const { busy, error, run } = useAction();
  const view = stored ?? scope.data ?? null;

  useEffect(() => {
    if (!scope.data) return;
    setStored(null); setMode(scope.data.mode); setSelected(selectionOf(scope.data));
  }, [scope.data]);

  const items = useMemo(() => candidateItems(users.data ?? [], userId, view?.managed_users ?? []), [users.data, userId, view]);
  if ((scope.loading && !scope.data) || (canChange && users.loading && !users.data)) return <Spinner />;
  if (scope.error && !scope.data) return <ErrorNote error={scope.error} onRetry={scope.reload} />;
  if (!view) return null;

  const dirty = scopeChanged(view, mode, selected);
  const save = async () => {
    setMessage(null);
    const r = await run(() => accessApi.setAdminScope(userId, scopeBody(mode, selected, userId)));
    if (r.ok) { setStored(r.value); setMode(r.value.mode); setSelected(selectionOf(r.value)); setMessage(scopeSavedText(r.value)); }
  };

  if (!canChange) {
    return (
      <div className="space-y-2">
        <p className="text-sm" role="status" data-testid="scope-readonly">
          {view.mode === "all" ? "This administrator sees every place." : `This administrator sees only themself and ${view.managed_users.length} assigned user${view.managed_users.length === 1 ? "" : "s"}.`}
        </p>
        {view.mode === "managed" && view.managed_users.length > 0 && (
          <ul className="list-disc ps-5 text-sm text-muted-foreground">{view.managed_users.map((u) => <li key={u.user_id}>{u.full_name || u.email}{u.full_name ? ` (${u.email})` : ""}</li>)}</ul>
        )}
        <p className="text-xs text-muted-foreground">{READ_ONLY_TEXT}</p>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div role="radiogroup" aria-label="What this administrator can see" className="space-y-1.5">
        <label className="flex items-start gap-2 text-sm"><input type="radio" name={`scope-${userId}`} className="mt-1" checked={mode === "all"} onChange={() => setMode("all")} disabled={busy} /><span><strong>Every place</strong></span></label>
        <label className="flex items-start gap-2 text-sm"><input type="radio" name={`scope-${userId}`} className="mt-1" checked={mode === "managed"} onChange={() => setMode("managed")} disabled={busy} /><span><strong>Only themself and the users assigned to them</strong></span></label>
      </div>
      {mode === "managed" && (
        <div className="space-y-1.5">
          <MultiPicker label="Assigned users" items={items} selected={selected} onChange={setSelected} maxHeightClass="max-h-56" disabled={busy} />
          <p className="text-xs text-muted-foreground" aria-live="polite" data-testid="scope-note">{scopeNote(mode, selected.size)}</p>
        </div>
      )}
      <ErrorNote error={error} />
      {message && <p role="status" className="text-sm text-emerald-700 dark:text-emerald-400" data-testid="scope-saved">{message}</p>}
      <div className="flex justify-end"><Button type="button" onClick={() => void save()} disabled={busy || !dirty} data-testid="scope-save">{busy ? "Saving..." : "Save what they can see"}</Button></div>
    </div>
  );
}

/** "What this administrator can see": every place, or only themself and the users assigned to them. Shown for people whose role sees every place; a platform administrator always sees
 *  everything (plain text), and only a platform administrator can change it. */
export function AdminScopeEditor({ userId, regionScope }: { userId: string; regionScope: "all" | "granted" }) {
  const { session } = useSession();
  const target = useLoad(() => accessApi.user(userId), [userId]);
  if (target.loading && !target.data) return null;
  if (!target.data) return null;
  const access = scopeAccess({ targetRoles: target.data.roles.map((r) => r.role_id), regionScope, viewerRoles: session.roles });
  if (access.kind === "hidden") return null;
  return (
    <Section title="What this administrator can see" description="Choose whether this administrator sees every place, or only their own places and those of the users assigned to them.">
      {access.kind === "platform" ? (
        <p className="flex items-start gap-2 text-sm" data-testid="scope-platform"><Info className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />{access.text}</p>
      ) : (
        <ScopeForm userId={userId} canChange={access.kind === "editable"} />
      )}
    </Section>
  );
}
