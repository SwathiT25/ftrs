/** What a scan would cost, said before the person confirms it, and the limits of the scan dates. No React in here. */
export const FIRST_ARCHIVE_DAY = "2016-01-01";

export interface MissingPicture { location_id: number; location_name: string; role: string; date: string; estimated_tiles?: number | null }

/** Total tiles that would be downloaded for the missing pictures (null when the server could not tell for any of them). */
export function totalTiles(missing: MissingPicture[]): number | null {
  const known = missing.filter((m) => typeof m.estimated_tiles === "number" && Number.isFinite(m.estimated_tiles));
  return known.length ? known.reduce((sum, m) => sum + (m.estimated_tiles as number), 0) : null;
}
/** "About 168 tiles would be downloaded for these dates." (a note about places without an estimate when only some are known). */
export function tilesNote(missing: MissingPicture[]): string {
  const total = totalTiles(missing);
  if (total === null) return "";
  const unknown = missing.filter((m) => typeof m.estimated_tiles !== "number").length;
  return `About ${total.toLocaleString("en-US")} tile${total === 1 ? "" : "s"} would be downloaded for these dates${unknown ? ` (not counting ${unknown} picture${unknown === 1 ? "" : "s"} whose size is not known)` : ""}.`;
}
/** The line for one missing picture, with its tiles when known. */
export function missingLine(m: MissingPicture, formatDate: (v: string) => string): string {
  const tiles = typeof m.estimated_tiles === "number" ? ` · about ${m.estimated_tiles} tiles` : "";
  return `${m.location_name} · ${m.role === "before" ? "earlier picture" : "scan date picture"} · ${formatDate(m.date)}${tiles}`;
}
/** Today as YYYY-MM-DD in the browser's own time. */
export function todayIso(now: Date = new Date()): string {
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}
/** A problem with the chosen dates that can be told before asking the server ("" when there is none). */
export function dateWindowProblem(after: string, before: string | null, now: Date = new Date()): string {
  const today = todayIso(now);
  for (const [name, value] of [["The scan date", after], ["The earlier date", before]] as const) {
    if (!value) continue;
    if (value > today) return `${name} cannot be in the future.`;
    if (value < FIRST_ARCHIVE_DAY) return `${name} is before ${FIRST_ARCHIVE_DAY}: the satellite archive starts in 2016.`;
  }
  return "";
}
