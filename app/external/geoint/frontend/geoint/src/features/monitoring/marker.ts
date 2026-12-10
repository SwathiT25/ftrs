/** What a place's marker says ("Last good scan") and the plain-words reason behind a failed scan. No React in here. */

export interface Marker {
  state: "ok" | "scanning" | "failing" | "baseline" | "never" | string;
  last_ok_date: string | null;
  last_ok_at: string | null;
  last_attempt_status: string | null;
  last_attempt_at: string | null;
  last_attempt_error: string | null;
  baseline_date: string | null;
}

/** The error codes a scan can end with, in words a person can act on. */
export const ERROR_REASONS: Record<string, string> = {
  planet_auth: "Planet rejected the API key - an administrator must check it",
  planet_quota: "Planet quota used up - wait for it to renew",
  planet_rate_limited: "Planet is limiting requests - it will try again",
  planet_unavailable: "Planet is having problems - it will try again",
  planet_bad_request: "Planet could not accept the search",
  no_imagery: "No picture for that day yet",
  baseline_missing: "No earlier picture to compare with",
};

/** The sentence for an error code; an unknown code is shown as it is, and nothing at all for no code. */
export function reasonText(code: string | null | undefined): string {
  const c = (code ?? "").trim();
  if (!c) return "";
  return ERROR_REASONS[c] ?? `Problem: ${c}`;
}

export type ChipTone = "ok" | "info" | "bad" | "neutral" | "warn";
export interface MarkerChip { tone: ChipTone; label: string; detail: string; date: string | null }

/** The chip for a marker: ok green, scanning blue, failing red with the reason, baseline grey "pictures only", never "no scan yet". */
export function markerChip(m: Marker | null | undefined): MarkerChip {
  const date = m?.last_ok_date ?? null;
  switch (m?.state) {
    case "ok": return { tone: "ok", label: "Last good scan", detail: "", date };
    case "scanning": return { tone: "info", label: "Scanning now", detail: date ? "" : "", date };
    case "failing": return { tone: "bad", label: "Last scan failed", detail: reasonText(m.last_attempt_error) || "The newest scan did not finish.", date };
    case "baseline": return { tone: "neutral", label: "Pictures only", detail: "", date: m.baseline_date ?? null };
    case "never":
    case undefined:
    case null: return { tone: "neutral", label: "No scan yet", detail: "", date: null };
    default: return { tone: "neutral", label: String(m?.state), detail: "", date };
  }
}

/** The text under the chip: when the last good scan was (or the day the baseline picture is from), and why the newest scan failed. */
export function markerNote(m: Marker | null | undefined, formatDate: (v: string) => string): string {
  const chip = markerChip(m);
  const parts: string[] = [];
  if (chip.date) parts.push(m?.state === "baseline" ? `picture from ${formatDate(chip.date)}` : `${formatDate(chip.date)}`);
  else if (m?.state === "failing") parts.push("no good scan yet");
  if (chip.detail) parts.push(chip.detail);
  return parts.join(" · ");
}
