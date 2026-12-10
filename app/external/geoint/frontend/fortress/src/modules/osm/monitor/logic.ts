/** Plain logic of the OSM Border Monitoring page (no React): what to show for a change, a delta, a verdict, and how two versions of an object differ. */
import type { Alert, Change, Delta, Filter, Health, ShapeFeature, Status, TagChange, Version } from "./api";

export type Tone = "ok" | "warn" | "bad" | "neutral" | "info";

/** The colour class of a map point / list row: sensitive first, then by what kind of tag change it was. */
export type PointKind = "sensitive" | "added" | "changed" | "removed" | "other";
export function pointKind(c: Pick<Change, "sensitive" | "tag_changes">): PointKind {
  if (c.sensitive) return "sensitive";
  if (c.tag_changes.includes("ADDED") || c.tag_changes.includes("NEW OBJECT")) return "added";
  if (c.tag_changes.includes("REMOVED")) return "removed";
  if (c.tag_changes.includes("CHANGED")) return "changed";
  return "other";
}
export const POINT_COLOUR: Record<PointKind, string> = { sensitive: "#ef4444", added: "#10b981", changed: "#f59e0b", removed: "#a855f7", other: "#3b82f6" };

export const changeKey = (c: Pick<Change, "type" | "osm_id" | "version">): string => `${c.type}/${c.osm_id}@${c.version}`;
export const objectLabel = (c: Pick<Change, "type" | "osm_id" | "name">): string => c.name || `${c.type}/${c.osm_id}`;

/** The beacon at the top: what the alert list says right now. */
export function beacon(alerts: Pick<Alert, "sev">[]): { tone: Tone; title: string; sub: string } {
  const high = alerts.filter((a) => a.sev === "high").length;
  const med = alerts.filter((a) => a.sev === "medium").length;
  if (high) return { tone: "bad", title: "High alert", sub: `${high} critical threat${high === 1 ? "" : "s"}` };
  if (med) return { tone: "warn", title: "Warning", sub: `${med} warning${med === 1 ? "" : "s"}` };
  return { tone: "ok", title: "Monitor nominal", sub: "No active threats" };
}

/** What the Pipeline card says, from the health verdict. */
export function verdict(h: Pick<Health, "overall"> | null): { tone: Tone; label: string; sub: string } {
  if (!h) return { tone: "neutral", label: "Checking", sub: "" };
  const o = h.overall;
  const m: Record<Status, [Tone, string]> = { ok: ["ok", "Healthy"], none: ["neutral", "Waiting for first check"], warn: ["warn", "Needs attention"], fail: ["bad", "Not working"], info: ["info", "Info"] };
  const [tone, label] = m[o.status] ?? ["neutral", "Unknown"];
  return { tone, label, sub: o.status === "ok" ? "All checks pass" : (o.reasons[0] ?? o.headline) };
}

/** "+12 (+50%)", "-3 (-20%)", "new" (nothing before), "no change". Whether UP is good depends on the figure: more sensitive edits is worse, more contributors is neutral. */
export function deltaText(d: Delta): string {
  if (d.diff === 0) return "no change";
  const sign = d.diff > 0 ? "+" : "";
  return d.pct === null ? `${sign}${d.diff} (new)` : `${sign}${d.diff} (${sign}${d.pct}%)`;
}
export function deltaTone(d: Delta, upIs: "bad" | "neutral"): Tone {
  if (d.diff === 0) return "neutral";
  return d.diff > 0 && upIs === "bad" ? "bad" : d.diff < 0 && upIs === "bad" ? "ok" : "neutral";
}

/** Whole tag diff between two versions (not only neighbours): every key that exists in either, marked added / changed / removed / same. */
export type DiffRow = { key: string; past: string | null; now: string | null; op: "ADDED" | "CHANGED" | "REMOVED" | "SAME" };
export function diffVersions(past: Pick<Version, "tags"> | null, now: Pick<Version, "tags">): DiffRow[] {
  const a = past?.tags ?? {}, b = now.tags;
  return [...new Set([...Object.keys(a), ...Object.keys(b)])].sort().map((key) => {
    const p = key in a ? a[key] : null, n = key in b ? b[key] : null;
    return { key, past: p, now: n, op: p === null ? "ADDED" : n === null ? "REMOVED" : p !== n ? "CHANGED" : "SAME" };
  });
}
export const changedRows = (rows: DiffRow[]): DiffRow[] => rows.filter((r) => r.op !== "SAME");

/** Great-circle distance in metres (the same maths the collector uses for a node's move). */
export function haversine(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const R = 6371000, rad = (d: number) => (d * Math.PI) / 180;
  const dphi = rad(lat2 - lat1), dlam = rad(lon2 - lon1);
  const a = Math.sin(dphi / 2) ** 2 + Math.cos(rad(lat1)) * Math.cos(rad(lat2)) * Math.sin(dlam / 2) ** 2;
  return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}
export function moved(past: Pick<Version, "lat" | "lon"> | null, now: Pick<Version, "lat" | "lon">): number | null {
  if (!past || past.lat === null || past.lon === null || now.lat === null || now.lon === null) return null;
  return Math.round(haversine(past.lat, past.lon, now.lat, now.lon) * 10) / 10;
}
export const distanceText = (m: number | null): string => (m === null ? "-" : m < 1 ? "did not move" : m < 1000 ? `${Math.round(m)} m` : `${(m / 1000).toFixed(m < 10000 ? 2 : 1)} km`);

/** Which two versions to put side by side when a change is opened: the opened version and the one before it (or the newest two). */
export function defaultPair(versions: Pick<Version, "v">[], open?: number): { past: number | null; now: number | null } {
  if (!versions.length) return { past: null, now: null };
  const vs = versions.map((v) => v.v).sort((x, y) => x - y);
  const nowV = open !== undefined && vs.includes(open) ? open : vs[vs.length - 1];
  const i = vs.indexOf(nowV);
  return { past: i > 0 ? vs[i - 1] : null, now: nowV };
}

/** A one-line account of what a version did, for the timeline. */
export function versionSummary(v: Pick<Version, "changes" | "displacement_m" | "has_previous" | "visible">): string {
  if (!v.visible) return "Object deleted";
  if (!v.has_previous) return "First version shown";
  const parts: string[] = [];
  const n = (op: TagChange["op"]) => v.changes.filter((c) => c.op === op).length;
  if (n("ADDED")) parts.push(`${n("ADDED")} added`);
  if (n("CHANGED")) parts.push(`${n("CHANGED")} changed`);
  if (n("REMOVED")) parts.push(`${n("REMOVED")} removed`);
  if (v.displacement_m !== null && v.displacement_m > 0) parts.push(`moved ${distanceText(v.displacement_m)}`);
  return parts.length ? parts.join(", ") : "No tag change (shape or members only)";
}

export const periodLabel = (c: { now_from: string; now_to: string; before_from: string; before_to: string }): { now: string; before: string } => {
  const f = (iso: string) => new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });
  return { now: `${f(c.now_from)} - ${f(c.now_to)}`, before: `${f(c.before_from)} - ${f(c.before_to)}` };
};

/** Bar heights (0-100) for the two series of the daily chart, on one common scale so past and now are honestly comparable. */
export function barScale(daily: { now: number; before: number }[]): { now: number; before: number }[] {
  const peak = Math.max(1, ...daily.map((d) => Math.max(d.now, d.before)));
  return daily.map((d) => ({ now: d.now ? Math.max(4, Math.round((100 * d.now) / peak)) : 0, before: d.before ? Math.max(4, Math.round((100 * d.before) / peak)) : 0 }));
}

/** The time to ask OpenStreetMap about for a version: its own timestamp (UTC, whole seconds); nothing for the newest version, which means "as it is now". */
export function snapshotTime(v: Pick<Version, "v" | "ts">, currentVersion: number): string | undefined {
  if (v.v >= currentVersion) return undefined;
  const m = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})/.exec(v.ts);
  return m ? `${m[1]}Z` : undefined;
}

export type XmlOp = "same" | "add" | "del";
export interface XmlLine { op: XmlOp; text: string; past: number | null; now: number | null }
const LCS_LIMIT = 4_000_000;

/** A line-by-line comparison of two XML texts: same lines, lines only in the past (del) and lines only in now (add). Equal ends are trimmed first; a huge middle is shown as replaced. */
export function xmlDiff(past: string, now: string): XmlLine[] {
  const a = past ? past.split("\n") : [], b = now ? now.split("\n") : [];
  let s = 0;
  while (s < a.length && s < b.length && a[s] === b[s]) s++;
  let e = 0;
  while (e < a.length - s && e < b.length - s && a[a.length - 1 - e] === b[b.length - 1 - e]) e++;
  const ma = a.slice(s, a.length - e), mb = b.slice(s, b.length - e);
  const out: XmlLine[] = [];
  for (let i = 0; i < s; i++) out.push({ op: "same", text: a[i], past: i + 1, now: i + 1 });
  if (ma.length * mb.length > LCS_LIMIT) {
    ma.forEach((t, i) => out.push({ op: "del", text: t, past: s + i + 1, now: null }));
    mb.forEach((t, i) => out.push({ op: "add", text: t, past: null, now: s + i + 1 }));
  } else {
    const n = ma.length, m = mb.length, w = m + 1;
    const L = new Uint32Array((n + 1) * w);
    for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) L[i * w + j] = ma[i] === mb[j] ? L[(i + 1) * w + j + 1] + 1 : Math.max(L[(i + 1) * w + j], L[i * w + j + 1]);
    let i = 0, j = 0;
    while (i < n && j < m) {
      if (ma[i] === mb[j]) { out.push({ op: "same", text: ma[i], past: s + i + 1, now: s + j + 1 }); i++; j++; }
      else if (L[(i + 1) * w + j] >= L[i * w + j + 1]) { out.push({ op: "del", text: ma[i], past: s + i + 1, now: null }); i++; }
      else { out.push({ op: "add", text: mb[j], past: null, now: s + j + 1 }); j++; }
    }
    for (; i < n; i++) out.push({ op: "del", text: ma[i], past: s + i + 1, now: null });
    for (; j < m; j++) out.push({ op: "add", text: mb[j], past: null, now: s + j + 1 });
  }
  for (let k = 0; k < e; k++) out.push({ op: "same", text: a[a.length - e + k], past: a.length - e + k + 1, now: b.length - e + k + 1 });
  return out;
}

/** Only the changed lines, each with `context` unchanged lines around it; gaps are marked with a null. */
export function xmlChangedOnly(lines: XmlLine[], context = 2): (XmlLine | null)[] {
  if (!lines.some((l) => l.op !== "same")) return [];
  const keep = new Array(lines.length).fill(false);
  lines.forEach((l, i) => { if (l.op !== "same") for (let k = Math.max(0, i - context); k <= Math.min(lines.length - 1, i + context); k++) keep[k] = true; });
  const out: (XmlLine | null)[] = [];
  lines.forEach((l, i) => { if (keep[i]) out.push(l); else if (out[out.length - 1] !== null) out.push(null); });
  return out;
}

/** How many map positions a shape has, and how many of the "now" positions are not in the past (a rough "how much moved"). */
export function coordsOf(f: ShapeFeature[]): [number, number][] {
  const out: [number, number][] = [];
  const walk = (c: unknown): void => { if (Array.isArray(c) && typeof c[0] === "number") out.push([c[0] as number, c[1] as number]); else if (Array.isArray(c)) c.forEach(walk); };
  f.forEach((x) => walk(x.geometry.coordinates));
  return out;
}
export function shapeChange(past: ShapeFeature[], now: ShapeFeature[]): { added: number; removed: number; same: number } {
  const key = (p: [number, number]) => `${p[0].toFixed(6)},${p[1].toFixed(6)}`;
  const a = new Set(coordsOf(past).map(key)), b = new Set(coordsOf(now).map(key));
  let same = 0;
  b.forEach((k) => { if (a.has(k)) same++; });
  return { added: b.size - same, removed: a.size - same, same };
}


/** "3 created · 2 modified · 1 deleted" for a changeset's osmChange counts, and the per-type breakdown of each action. */
export function changeCounts(counts: Record<"create" | "modify" | "delete", Record<"node" | "way" | "relation", number>>): { action: "create" | "modify" | "delete"; word: string; total: number; detail: string }[] {
  const word = { create: "created", modify: "modified", delete: "deleted" } as const;
  return (["create", "modify", "delete"] as const).map((a) => {
    const c = counts[a];
    const total = c.node + c.way + c.relation;
    const detail = (["node", "way", "relation"] as const).filter((k) => c[k]).map((k) => `${c[k]} ${k}${c[k] === 1 ? "" : "s"}`).join(", ");
    return { action: a, word: word[a], total, detail };
  });
}

/** A text file saved by the browser (no server round trip): used for the changeset's osmChange XML. */
export function saveText(name: string, text: string, type = "application/xml"): void {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type }));
  a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 60_000);
}

/** How long a run or a stage took, in words. */
export const secondsText = (s: number | null | undefined): string => (s === null || s === undefined ? "running" : s < 1 ? "<1 s" : s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`);

/** The stage names of a run, in plain words. */
export const STAGE_WORD: Record<string, string> = { fetch_areas: "Read the watched areas", fetch_changes: "Ask OpenStreetMap what changed", deliver_events: "Hand the edits to GeoInt", deliver_status: "Close the run (raises alerts)", health: "Check for problems", fetch_diff: "Fetch the OSM update", apply: "Apply the update", rebuild_tiles: "Rebuild tiles" };


/** What a change's tag text says, in plain words: an edit with no tag change was the shape or the members of the object. */
export const tagText = (text: string, type?: string): string =>
  text === "NO TAG CHANGES" ? (type === "node" ? "Position edited, no tag change" : type === "way" ? "Shape (nodes) edited, no tag change" : type === "relation" ? "Members edited, no tag change" : "Edited, no tag change") : text;


export interface TagSummary { shown: string[]; hidden: string[]; translations: string[]; counts: { ADDED: number; CHANGED: number; REMOVED: number } }
const TRANSLATION = /^(?:ADDED|CHANGED|REMOVED) (?:name|alt_name|old_name|official_name|short_name|int_name):[A-Za-z_-]+/;
/** A change's long tag text, made readable: the first few tag changes, and the many translated names (name:ar, name:zh ...) counted together instead of listed. */
export function summariseTags(text: string, max = 4): TagSummary {
  const counts = { ADDED: 0, CHANGED: 0, REMOVED: 0 };
  const parts = text.split(" | ").map((x) => x.trim()).filter(Boolean);
  const translations: string[] = [], rest: string[] = [];
  for (const part of parts) {
    const op = part.split(" ", 1)[0] as keyof typeof counts;
    if (op in counts) counts[op] += 1;
    (TRANSLATION.test(part) ? translations : rest).push(part);
  }
  return { shown: rest.slice(0, max), hidden: rest.slice(max), translations, counts };
}


/** Bytes in words (KB / MB / GB). */
export const bytesText = (b: number): string => (b < 1024 ? `${Math.round(b)} B` : b < 1048576 ? `${(b / 1024).toFixed(b < 10240 ? 1 : 0)} KB` : b < 1073741824 ? `${(b / 1048576).toFixed(b < 10485760 ? 1 : 0)} MB` : `${(b / 1073741824).toFixed(2)} GB`);

/** How long the history is kept, in words. */
export const retentionText = (days: number): string => (days <= 0 ? "Keep for ever" : days % 365 === 0 ? `${days / 365} year${days === 365 ? "" : "s"}` : days % 30 === 0 ? `${days / 30} months` : `${days} days`);

/** Rough size of the history after a year, from the current daily size (a guide, not a promise: a burst of edits makes it larger). */
export const yearEstimate = (bytesPerDay: number, keepDays: number): number => bytesPerDay * (keepDays > 0 ? Math.min(365, keepDays) : 365);

/** Why a schedule choice cannot be saved yet (plain words), or "" when it can. */
export function scheduleProblem(mode: "manual" | "daily" | "interval", times: string[], everyHours: number): string {
  if (mode === "daily") return times.length === 0 ? "Add at least one time of day." : "";
  if (mode === "interval") return everyHours >= 0.25 && everyHours <= 168 ? "" : "Choose an interval between 15 minutes and 7 days.";
  return "";
}

export interface ShapeDiff {
  same: GeoJSON.Feature[]; added: GeoJSON.Feature[]; removed: GeoJSON.Feature[]; moved: GeoJSON.Feature[];
  stats: { same: number; added: number; removed: number; movedPoints: number; movedMetres: number };
}
const rnd = (n: number) => n.toFixed(6);
const segKey = (a: [number, number], b: [number, number]): string => { const x = `${rnd(a[0])},${rnd(a[1])}`, y = `${rnd(b[0])},${rnd(b[1])}`; return x < y ? `${x}|${y}` : `${y}|${x}`; };
const linesOf = (features: ShapeFeature[]): [number, number][][] => {
  const out: [number, number][][] = [];
  for (const f of features) {
    const g = f.geometry as { type: string; coordinates: unknown };
    if (g.type === "LineString") out.push(g.coordinates as [number, number][]);
    else if (g.type === "Polygon") for (const ring of g.coordinates as [number, number][][]) out.push(ring);
  }
  return out;
};
const pointsOf = (features: ShapeFeature[]): [number, number][] => features.filter((f) => f.geometry.type === "Point").map((f) => f.geometry.coordinates as [number, number]);

/** Past against now, segment by segment: the parts of a line or outline that are the same, the parts only the new version has (added) and the parts only the old one had (removed).
 *  Points are compared by position: a point that is not in the same place is "moved" and joined by a line. Consecutive segments of one kind are merged so the map stays light. */
export function diffShapes(past: ShapeFeature[], now: ShapeFeature[]): ShapeDiff {
  const pastLines = linesOf(past), nowLines = linesOf(now);
  const inPast = new Set<string>(), inNow = new Set<string>();
  for (const l of pastLines) for (let i = 1; i < l.length; i++) inPast.add(segKey(l[i - 1], l[i]));
  for (const l of nowLines) for (let i = 1; i < l.length; i++) inNow.add(segKey(l[i - 1], l[i]));
  const stats = { same: 0, added: 0, removed: 0, movedPoints: 0, movedMetres: 0 };
  const runs = (lines: [number, number][][], other: Set<string>, mine: "same" | "added" | "removed"): GeoJSON.Feature[] => {
    const feats: GeoJSON.Feature[] = [];
    for (const l of lines) {
      let cur: [number, number][] = [];
      let curSame: boolean | null = null;
      const flush = () => { if (cur.length >= 2) feats.push({ type: "Feature", geometry: { type: "LineString", coordinates: cur }, properties: {} }); cur = []; };
      for (let i = 1; i < l.length; i++) {
        const common = other.has(segKey(l[i - 1], l[i]));
        const wanted = mine === "same" ? common : !common;
        if (wanted) { stats[mine] += 1; if (curSame !== true) { flush(); cur = [l[i - 1]]; } cur.push(l[i]); curSame = true; } else { curSame = false; flush(); }
      }
      flush();
    }
    return feats;
  };
  const same = runs(nowLines, inPast, "same");
  const added = runs(nowLines, inPast, "added");
  const removed = runs(pastLines, inNow, "removed");
  const moved: GeoJSON.Feature[] = [];
  const pp = pointsOf(past), np = pointsOf(now);
  for (let i = 0; i < Math.min(pp.length, np.length); i++) {
    const m = haversine(pp[i][1], pp[i][0], np[i][1], np[i][0]);
    if (m >= 1) { moved.push({ type: "Feature", geometry: { type: "LineString", coordinates: [pp[i], np[i]] }, properties: { metres: Math.round(m) } }); stats.movedPoints += 1; stats.movedMetres = Math.max(stats.movedMetres, m); }
  }
  return { same, added, removed, moved, stats };
}

/** The difference in words, for the legend: "12 parts added · 3 removed · 140 unchanged", or how far a point moved. */
export function diffText(d: ShapeDiff, hasPast: boolean): string {
  if (!hasPast) return "No earlier version: everything here is new.";
  const s = d.stats;
  if (s.movedPoints > 0) return `Moved ${distanceText(s.movedMetres)}`;
  if (s.added + s.removed === 0) return s.same === 0 ? "No shape to compare." : "The shape did not change (tags or members only).";
  return `${s.added.toLocaleString()} part${s.added === 1 ? "" : "s"} added · ${s.removed.toLocaleString()} removed · ${s.same.toLocaleString()} unchanged`;
}

/** The corners of a box round some positions, as [[west, south], [east, north]], or null. */
export function boxOf(points: [number, number][]): [[number, number], [number, number]] | null {
  if (points.length === 0) return null;
  let w = 180, s = 90, e = -180, n = -90;
  for (const [x, y] of points) { w = Math.min(w, x); e = Math.max(e, x); s = Math.min(s, y); n = Math.max(n, y); }
  return [[w, s], [e, n]];
}


/** The steps of one check, in order, with the name each has on screen. */
export const RUN_STEPS: { id: string; label: string }[] = [
  { id: "fetch_areas", label: "Read the watched areas" }, { id: "fetch_changes", label: "Ask OpenStreetMap what changed" },
  { id: "deliver_events", label: "Store the edits" }, { id: "deliver_status", label: "Close the run and raise alerts" },
];

/** How far a running check is, in words: the percentage, which step, how long it has been going, and a rough time left (only once enough is done to guess). */
export function runProgress(active: { pct?: number | null; stage?: string | null; since?: string | null }, now: number = Date.now()): { pct: number; step: number; elapsedS: number | null; etaS: number | null } {
  const pct = Math.max(0, Math.min(100, Number(active.pct ?? 0)));
  const idx = RUN_STEPS.findIndex((x) => x.id === active.stage);
  const t = active.since ? Date.parse(active.since.endsWith("Z") || /[+-]\d\d:\d\d$/.test(active.since) ? active.since : `${active.since}Z`) : NaN;
  const elapsedS = Number.isFinite(t) ? Math.max(0, Math.round((now - t) / 1000)) : null;
  const etaS = elapsedS !== null && pct >= 8 && pct < 100 ? Math.round((elapsedS / pct) * (100 - pct)) : null;
  return { pct, step: idx < 0 ? 0 : idx, elapsedS, etaS };
}

/** The period the person chose: the last N days (0 = all stored), or a date range (YYYY-MM-DD, both days included). A date range wins over `days`. */
export interface Period { days: number; from: string; to: string }
export const PERIOD_PRESETS: [number, string][] = [[1, "Last 24 hours"], [7, "Last 7 days"], [30, "Last 30 days"], [90, "Last 90 days"], [0, "All stored"]];
export const isCustomPeriod = (p: Pick<Period, "from" | "to">): boolean => Boolean(p.from || p.to);
export const isoDay = (d: Date): string => d.toISOString().slice(0, 10);

/** Why a date range cannot be used (plain words), or "" when it can. */
export function periodProblem(p: Period, today: Date = new Date()): string {
  if (!isCustomPeriod(p)) return "";
  if (p.from && p.to && p.from > p.to) return "The start date is after the end date.";
  if (p.from && p.from > isoDay(today)) return "The start date is in the future.";
  return "";
}
/** The period in words, for a heading or a tooltip. */
export function periodText(p: Period): string {
  if (isCustomPeriod(p)) return p.from && p.to ? (p.from === p.to ? p.from : `${p.from} to ${p.to}`) : p.from ? `since ${p.from}` : `until ${p.to}`;
  return PERIOD_PRESETS.find(([n]) => n === p.days)?.[1].toLowerCase() ?? `last ${p.days} days`;
}

export type SortKey = "newest" | "oldest" | "moved" | "editor" | "object";
export const SORTS: [SortKey, string][] = [["newest", "Newest first"], ["oldest", "Oldest first"], ["moved", "Most moved first"], ["editor", "Editor A-Z"], ["object", "Object name A-Z"]];
/** The kinds of change a person can narrow to: every edit, the sensitive ones, or the edits that added, modified or removed a tag. */
export const KIND_CHIPS: { id: Filter["kind"]; label: string; hint: string }[] = [
  { id: "All", label: "All", hint: "Every edit" }, { id: "Sensitive", label: "Sensitive", hint: "Names, borders, disputes, military, barriers, big moves" },
  { id: "ADDED", label: "Added", hint: "A tag was added" }, { id: "CHANGED", label: "Modified", hint: "A tag was changed" }, { id: "REMOVED", label: "Removed", hint: "A tag was removed" },
];
const byText = (a: string, b: string) => a.localeCompare(b, undefined, { sensitivity: "base", numeric: true });
/** The changes in the order the person asked for (a new array: the loaded list is never reordered in place). Ties keep newest first; an unknown editor sorts last. */
export function sortChanges<T extends Pick<Change, "ts" | "editor" | "name" | "type" | "osm_id" | "displacement">>(list: T[], sort: SortKey): T[] {
  const newest = (a: T, b: T) => b.ts.localeCompare(a.ts);
  const label = (c: T) => c.name || `${c.type}/${c.osm_id}`;
  const cmp: Record<SortKey, (a: T, b: T) => number> = {
    newest, oldest: (a, b) => a.ts.localeCompare(b.ts), moved: (a, b) => (b.displacement || 0) - (a.displacement || 0) || newest(a, b),
    editor: (a, b) => Number(!a.editor) - Number(!b.editor) || byText(a.editor, b.editor) || newest(a, b), object: (a, b) => byText(label(a), label(b)) || newest(a, b),
  };
  return [...list].sort(cmp[sort]);
}

/** Where one change sits in the list being browsed, for the previous / next arrows ("3 of 166"). */
export function navigation<T>(list: T[], keyOf: (x: T) => string, key: string | null): { index: number; total: number; prev: T | null; next: T | null } {
  const index = key === null ? -1 : list.findIndex((x) => keyOf(x) === key);
  return { index, total: list.length, prev: index > 0 ? list[index - 1] : null, next: index >= 0 && index < list.length - 1 ? list[index + 1] : null };
}


/** How wide the left panel may be: at least 340 px, at most 900 px and never so wide that the map is gone. */
export const clampPanelWidth = (w: number, windowWidth: number = typeof window === "undefined" ? 1600 : window.innerWidth): number => Math.round(Math.min(Math.max(w, 340), Math.min(900, windowWidth - 120)));
/** How tall the table under the map may be: at least 160 px and at most 72 % of the window. */
export const clampDockHeight = (h: number, windowHeight: number = typeof window === "undefined" ? 900 : window.innerHeight): number => Math.round(Math.min(Math.max(h, 160), windowHeight * 0.72));


/** The nodes of a way, or the members of a relation, read from one version's XML (a way: its `nd` references; a relation: type and id of each member). */
export function structureOf(xml: string): string[] {
  const out: string[] = [];
  for (const m of xml.matchAll(/<nd ref="(\d+)"/g)) out.push(`n${m[1]}`);
  for (const m of xml.matchAll(/<member type="(\w+)" ref="(\d+)"/g)) out.push(`${m[1][0]}${m[2]}`);
  return out;
}
export interface StructureChange { unit: "nodes" | "members"; past: number; now: number; added: number; removed: number; reordered: boolean }
/** What changed in the structure of a way or relation, from the XML of two versions alone (no geometry, so no waiting): how many nodes or members, how many were added and removed, and
 *  whether only their order changed. Null when neither version has a structure (a point). */
export function structureDiff(pastXml: string | null, nowXml: string): StructureChange | null {
  const now = structureOf(nowXml), past = pastXml === null ? [] : structureOf(pastXml);
  if (now.length === 0 && past.length === 0) return null;
  const a = new Set(past), b = new Set(now);
  const added = now.filter((x) => !a.has(x)).length, removed = past.filter((x) => !b.has(x)).length;
  const unit = /<member /.test(nowXml) || /<member /.test(pastXml ?? "") ? "members" : "nodes";
  return { unit, past: past.length, now: now.length, added, removed, reordered: added === 0 && removed === 0 && past.length > 0 && past.join() !== now.join() };
}
/** The structure change in words, for the detail view. */
export function structureText(c: StructureChange): string {
  if (c.past === 0) return `${c.now.toLocaleString()} ${c.unit} (created here)`;
  if (c.added === 0 && c.removed === 0) return c.reordered ? `Same ${c.unit}, in a different order` : `Same ${c.past.toLocaleString()} ${c.unit}`;
  return `${c.past.toLocaleString()} → ${c.now.toLocaleString()} ${c.unit}: ${c.added.toLocaleString()} added, ${c.removed.toLocaleString()} removed`;
}
