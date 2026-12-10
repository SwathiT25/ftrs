/** The toggle between the two working areas of the same app and login: Satellite imagery | Night light. Shown only when the account may enter more than one. */
import { Lock, Moon, Satellite } from "lucide-react";
import { useActiveWorkspace } from "@app/modules/workspace";
import { setWorkspaceMode } from "@app/lib/workspace-mode";

const ICON: Record<string, typeof Moon> = { imagery: Satellite, nightlight: Moon };

export function WorkspaceSwitch() {
  const ws = useActiveWorkspace();
  if (ws.available.length + ws.locked.length < 2) return null;
  return (
    <div role="group" aria-label="Workspace" className="ms-2 inline-flex rounded-md border border-border bg-muted/40 p-0.5" data-testid="workspace-switch">
      {ws.available.map((w) => {
        const Icon = ICON[w.id] ?? Satellite;
        const on = w.id === ws.id;
        return (
          <button key={w.id} type="button" aria-pressed={on} title={`Switch to ${w.label}`} onClick={() => setWorkspaceMode(w.id)}
            className={`flex items-center gap-1 rounded px-2 py-0.5 text-xs font-medium ${on ? (w.id === "nightlight" ? "bg-amber-500/90 text-black" : "bg-primary text-primary-foreground") : "text-muted-foreground hover:bg-accent hover:text-foreground"}`}>
            <Icon className="h-3.5 w-3.5" aria-hidden="true" />{w.label}
          </button>);
      })}
      {ws.locked.map((w) => {
        const Icon = ICON[w.id] ?? Satellite;
        return (
          <button key={w.id} type="button" disabled aria-disabled="true" title={`${w.label} is locked for your account`} data-testid={`workspace-locked-${w.id}`}
            className="flex cursor-not-allowed items-center gap-1 rounded px-2 py-0.5 text-xs font-medium text-muted-foreground/60">
            <Icon className="h-3.5 w-3.5" aria-hidden="true" />{w.label}<Lock className="h-3 w-3" aria-hidden="true" />
          </button>);
      })}
    </div>
  );
}
