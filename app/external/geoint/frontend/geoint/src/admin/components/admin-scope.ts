/** The plain logic of the "What this administrator can see" editor: who gets to see the section and who can change it, the list of users to choose from, the body that is
 *  sent and the words said after saving. No React in here. */
export type ScopeMode = "all" | "managed";
export interface ScopeUserLike { user_id: string; email: string; full_name?: string | null; status?: string }
export interface ScopeItem { id: string; label: string; hint?: string }
export interface ScopeAccess { kind: "hidden" | "platform" | "editable" | "readonly"; text: string }

export const READ_ONLY_TEXT = "Only a platform administrator can change this.";
export const PLATFORM_TEXT = "A platform administrator always sees every place.";

/** Who sees the section: only people whose role sees every place (the sectors of everyone else decide what they see). A platform administrator always sees everything, so the section
 *  says so in plain text. Only a platform administrator can change what another administrator sees. */
export function scopeAccess(o: { targetRoles: readonly string[]; regionScope: "all" | "granted" | string; viewerRoles: readonly string[] }): ScopeAccess {
  if (o.targetRoles.includes("platform_admin")) return { kind: "platform", text: PLATFORM_TEXT };
  if (o.regionScope !== "all") return { kind: "hidden", text: "" };
  return o.viewerRoles.includes("platform_admin") ? { kind: "editable", text: "" } : { kind: "readonly", text: READ_ONLY_TEXT };
}

/** The users to choose from: never the administrator themself, never a deleted user; each as "name" with the e-mail under it. `extra` (the users already assigned) are kept even when the list was cut short. */
export function candidateItems(users: readonly ScopeUserLike[], selfId: string, extra: readonly ScopeUserLike[] = []): ScopeItem[] {
  const seen = new Set<string>();
  const items: ScopeItem[] = [];
  for (const u of [...users, ...extra]) {
    if (!u.user_id || u.user_id === selfId || u.status === "deleted" || seen.has(u.user_id)) continue;
    seen.add(u.user_id);
    const name = (u.full_name ?? "").trim();
    items.push({ id: u.user_id, label: name || u.email, hint: name && name !== u.email ? u.email : undefined });
  }
  return items.sort((a, b) => a.label.localeCompare(b.label, undefined, { sensitivity: "base" }));
}
/** What is sent: the mode, and the chosen users only for "managed" (never the administrator themself). */
export function scopeBody(mode: ScopeMode, selected: ReadonlySet<string>, selfId: string): { mode: ScopeMode; managed_users: string[] } {
  return { mode, managed_users: mode === "managed" ? [...selected].filter((id) => id !== selfId) : [] };
}
export const selectionOf = (view: { managed_users: readonly { user_id: string }[] }): Set<string> => new Set(view.managed_users.map((u) => u.user_id));
export function sameSelection(a: ReadonlySet<string>, b: ReadonlySet<string>): boolean {
  return a.size === b.size && [...a].every((id) => b.has(id));
}
/** Nothing to save when the mode and (for "managed") the chosen users are what is stored. */
export function scopeChanged(stored: { mode: ScopeMode; managed_users: readonly { user_id: string }[] }, mode: ScopeMode, selected: ReadonlySet<string>): boolean {
  if (stored.mode !== mode) return true;
  return mode === "managed" && !sameSelection(selectionOf(stored), selected);
}
export function scopeNote(mode: ScopeMode, count: number): string {
  if (mode === "all") return "";
  return count === 0
    ? "No users are assigned yet: this administrator will see only their own places."
    : `This administrator will see their own places and those of ${count} assigned user${count === 1 ? "" : "s"}.`;
}
export function scopeSavedText(view: { mode: ScopeMode; managed_users: readonly unknown[] }): string {
  if (view.mode === "all") return "Saved. This administrator sees every place.";
  const n = view.managed_users.length;
  return `Saved. This administrator sees only themself and ${n} assigned user${n === 1 ? "" : "s"}.`;
}
