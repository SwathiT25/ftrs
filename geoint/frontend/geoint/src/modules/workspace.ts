/** The active workspace: the person's choice, kept only when this customer declares it and the account may enter it (else the default workspace). */
import { useMemo } from "react";
import { useOptionalSession } from "../access/SessionContext";
import { DEFAULT_WORKSPACE, isWorkspaceLocked, useWorkspaceMode } from "../lib/workspace-mode";
import { useActiveCustomer } from "./registry";
import type { WorkspaceDef } from "./types";

export interface ActiveWorkspace {
  /** "imagery" (the default) or a declared workspace id. */
  id: string;
  /** The declared definition, or null in the default workspace (the manifest's own fields apply). */
  def: WorkspaceDef | null;
  /** Every workspace this account may enter, default first (the toggle lists these). */
  available: { id: string; label: string }[];
  /** Declared workspaces this account may NOT enter: the toggle shows them locked (so people know the area exists), never selectable. */
  locked: { id: string; label: string }[];
}

export function useActiveWorkspace(): ActiveWorkspace {
  const customer = useActiveCustomer();
  const session = useOptionalSession();
  const mode = useWorkspaceMode();
  return useMemo(() => {
    const declared = customer?.workspaces ?? {};
    const allowed = (d: WorkspaceDef) => !d.permission || !session || session.can(d.permission);
    const available = [{ id: DEFAULT_WORKSPACE, label: customer?.workspaceLabel ?? "Satellite imagery" },
      ...Object.entries(declared).filter(([, d]) => allowed(d)).map(([id, d]) => ({ id, label: d.label }))];
    const locked = Object.entries(declared).filter(([, d]) => !allowed(d)).map(([id, d]) => ({ id, label: d.label }));
    const def = mode !== DEFAULT_WORKSPACE && declared[mode] && allowed(declared[mode]) ? declared[mode] : null;
    const activeId = def ? mode : DEFAULT_WORKSPACE;
    if (isWorkspaceLocked()) {
      const only = available.filter((w) => w.id === activeId);
      return { id: activeId, def, available: only.length ? only : available.slice(0, 1), locked: [] };
    }
    return { id: activeId, def, available, locked };
  }, [customer, session, mode]);
}
