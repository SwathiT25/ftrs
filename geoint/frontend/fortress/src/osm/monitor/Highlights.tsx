import type { ReactNode } from "react";
import { Badge } from "@app/admin/ui";
import type { ChangesetRow, EditorRow, Filter } from "./api";
import { distanceText } from "./logic";
import { ago } from "../osm";

export interface KindCounts { total: number; hot: number; added: number; modified: number; removed: number; changesets: number; editors: number }

const TILES: { id: Filter["kind"]; label: string; hint: string; dot: string; ring: string; num: string; of: (c: KindCounts) => number }[] = [
  { id: "Sensitive", label: "Sensitive", hint: "Names, borders, disputes, military, barriers, big moves", dot: "bg-red-500", ring: "border-red-500/70 bg-red-500/10", num: "text-red-500", of: (c) => c.hot },
  { id: "ADDED", label: "Added", hint: "A tag was added", dot: "bg-emerald-500", ring: "border-emerald-500/70 bg-emerald-500/10", num: "text-emerald-500", of: (c) => c.added },
  { id: "CHANGED", label: "Modified", hint: "A tag was changed", dot: "bg-amber-500", ring: "border-amber-500/70 bg-amber-500/10", num: "text-amber-500", of: (c) => c.modified },
  { id: "REMOVED", label: "Removed", hint: "A tag was removed", dot: "bg-purple-500", ring: "border-purple-500/70 bg-purple-500/10", num: "text-purple-500", of: (c) => c.removed },
];
const initials = (name: string): string => (name.replace(/[^A-Za-z0-9À-￿ ]/g, " ").trim().split(/\s+/).slice(0, 2).map((w) => w[0]).join("") || "?").toUpperCase();

/** The first screen of the left panel: what happened in the chosen period, as tiles that are also the filter (click Sensitive, Added, Modified, Removed or All), then who is editing most and
 *  which changesets were the biggest, each a way in. The counts come from the server for the whole period, not from the page of changes that is loaded. */
export default function Highlights({ counts, editors, sets, kind, periodWords, filters, footer, badRange = false, showRankings = true, onKind, onEditor, onChangeset, onShowAll }: {
  counts: KindCounts; editors: EditorRow[]; sets: ChangesetRow[]; kind: Filter["kind"]; periodWords: string; filters?: ReactNode; footer?: ReactNode; badRange?: boolean; showRankings?: boolean;
  onKind: (k: Filter["kind"]) => void; onEditor: (name: string) => void; onChangeset: (id: string, row: ChangesetRow) => void; onShowAll?: () => void;
}) {
  const tags = counts.added + counts.modified + counts.removed;
  const share = (n: number) => (tags > 0 ? `${Math.max(2, (n / tags) * 100)}%` : "0%");
  const topEditors = [...editors].sort((a, b) => b.in_window - a.in_window).slice(0, 5);
  const topSets = [...sets].sort((a, b) => b.edits - a.edits).slice(0, 5);
  const maxEd = Math.max(1, ...topEditors.map((e) => e.in_window));
  return (
    <div className="space-y-3" data-testid="osm-highlights">
      <section aria-label="What changed" className="overflow-hidden rounded-xl border bg-gradient-to-b from-primary/10 to-transparent">
        <div className="px-3.5 pt-3">
          <div className="flex items-baseline gap-2"><h3 className="text-sm font-semibold">What changed</h3><span className="truncate text-xs text-muted-foreground">{periodWords}</span></div>
          {filters && <div className="mt-2.5">{filters}</div>}
          <button type="button" onClick={() => onKind("All")} aria-pressed={kind === "All"} title="Every edit" className={`mt-2 flex w-full items-baseline gap-2 rounded-lg border px-3 py-2 text-start transition-colors hover:bg-accent/50 ${kind === "All" ? "border-primary bg-primary/10" : ""}`}>
            <span className="text-2xl font-semibold tabular-nums leading-none">{counts.total.toLocaleString()}</span><span className="text-sm">changes</span>
            <span className="ms-auto text-xs text-muted-foreground tabular-nums">{counts.changesets.toLocaleString()} changesets · {counts.editors.toLocaleString()}{counts.editors >= 300 ? "+" : ""} editors</span>
          </button>
        </div>
        <div className="grid grid-cols-2 gap-2 p-3.5 pt-2.5">
          {TILES.map((t) => {
            const n = t.of(counts);
            return (
              <button key={t.id} type="button" onClick={() => onKind(t.id)} aria-pressed={kind === t.id} title={t.hint}
                className={`group flex items-center gap-2.5 rounded-lg border px-3 py-2.5 text-start transition-all hover:-translate-y-px hover:bg-accent/50 ${kind === t.id ? t.ring : ""}`}>
                <span className={`h-9 w-1 shrink-0 rounded-full ${t.dot} ${n === 0 ? "opacity-30" : ""}`} aria-hidden="true" />
                <span className="min-w-0"><span className={`block text-xl font-semibold tabular-nums leading-tight ${n === 0 ? "text-muted-foreground" : t.num}`}>{n.toLocaleString()}</span><span className="block text-xs text-muted-foreground">{t.label}</span></span>
              </button>
            );
          })}
        </div>
        {tags > 0 && <div className="flex h-1.5 overflow-hidden bg-muted" role="img" aria-label={`${counts.added} added, ${counts.modified} modified, ${counts.removed} removed`}><span className="bg-emerald-500" style={{ width: share(counts.added) }} /><span className="bg-amber-500" style={{ width: share(counts.modified) }} /><span className="bg-purple-500" style={{ width: share(counts.removed) }} /></div>}
        {footer && <div className="border-t bg-muted/20 px-3.5 py-2">{footer}</div>}
      </section>

      {counts.total === 0 && !badRange && (
        <div className="space-y-2 rounded-lg border p-4 text-center text-sm text-muted-foreground">
          <p>Nothing matches these filters. Widen the dates, choose another area, or clear the search.</p>
          {onShowAll && <button type="button" onClick={onShowAll} className="text-xs font-medium text-primary hover:underline">Show all stored edits</button>}
        </div>
      )}
      {badRange && <p role="alert" className="rounded-lg border border-amber-400/50 bg-amber-50 p-3 text-center text-sm dark:bg-amber-950/30">Fix the dates above to see the changes.</p>}

      {showRankings && topEditors.length > 0 && (
        <section aria-label="Who is editing" className="rounded-xl border p-3.5">
          <h3 className="mb-2.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">Most active editors</h3>
          <ul className="space-y-2">
            {topEditors.map((e) => (
              <li key={e.editor}>
                <button type="button" onClick={() => onEditor(e.editor)} className="flex w-full items-center gap-2.5 text-start hover:opacity-85" title="Show only this editor's changes">
                  <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary/15 text-[11px] font-bold text-primary" aria-hidden="true">{initials(e.editor)}</span>
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-1.5 text-xs"><b className="min-w-0 flex-1 truncate text-sm">{e.editor}</b>{e.new && <Badge tone="info" icon={false}>New</Badge>}{e.sensitive > 0 && <Badge tone="bad" icon={false}>{e.sensitive} sensitive</Badge>}<span className="tabular-nums text-muted-foreground">{e.in_window.toLocaleString()}</span></span>
                    <span className="mt-1 block h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden="true"><span className="block h-full rounded-full bg-primary/70" style={{ width: `${Math.max(3, (e.in_window / maxEd) * 100)}%` }} /></span>
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      {showRankings && topSets.length > 0 && (
        <section aria-label="Biggest changesets" className="rounded-xl border p-3.5">
          <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">Biggest changesets</h3>
          <ul className="divide-y">
            {topSets.map((r) => (
              <li key={r.changeset}>
                <button type="button" onClick={() => onChangeset(r.changeset, r)} className="w-full py-2 text-start hover:opacity-85" title="Open this changeset">
                  <span className="flex items-baseline gap-2 text-xs"><b className="min-w-0 flex-1 truncate text-sm">{r.editor || "unknown"}</b><span className="tabular-nums">{r.edits.toLocaleString()} edits</span></span>
                  <span className="line-clamp-1 text-xs italic text-muted-foreground">{r.comment ? `“${r.comment}”` : "no comment"}</span>
                  <span className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground"><span>#{r.changeset}</span><span>{ago(r.last)}</span>{r.sensitive > 0 && <Badge tone="bad" icon={false}>{r.sensitive} sensitive</Badge>}{r.max_move_m > 200 && <Badge tone="warn" icon={false}>Moved {distanceText(r.max_move_m)}</Badge>}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
