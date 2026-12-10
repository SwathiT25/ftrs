/** Time of a place in a scan, shown as "58s" or "2m 5s".
 *
 * The server sends UTC timestamps without a zone suffix ("2026-11-12T05:48:59.26"). A browser reads such text as its own local time, which in India is
 * 5 h 30 min off: a place that had been running for 58 s was shown as "329m 58s". A timestamp without a zone is therefore taken as UTC. */
export function utcMillis(text: string): number {
  const clean = text.trim();
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(clean);
  return Date.parse(hasZone ? clean : `${clean.replace(" ", "T")}Z`);
}

export function elapsedText(started: string | null | undefined, finished?: string | null): string {
  if (!started) return "";
  const from = utcMillis(started);
  const to = finished ? utcMillis(finished) : Date.now();
  if (!Number.isFinite(from) || !Number.isFinite(to)) return "";
  const seconds = Math.max(0, Math.round((to - from) / 1000));
  const minutes = Math.floor(seconds / 60);
  return minutes ? `${minutes}m ${seconds % 60}s` : `${seconds}s`;
}
