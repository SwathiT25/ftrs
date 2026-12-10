import type { Analysis } from "./uploads";

/** Which comparisons the Processing history shows: this session's, everything of the person's the server still holds, or (administrators) everyone's. */
export type Scope = "session" | "kept" | "everyone";

/** The rows a scope shows, newest first (the list is already the right owner's; only "This session" narrows it). */
export function inScope(rows: Analysis[], scope: Scope, isInSession: (id: string) => boolean): Analysis[] {
  const chosen = scope === "session" ? rows.filter((r) => isInSession(r.analysis_id)) : rows;
  return [...chosen].sort((a, b) => String(b.created_at ?? "").localeCompare(String(a.created_at ?? "")));
}
