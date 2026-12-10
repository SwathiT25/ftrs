import { Badge, EmptyState, ErrorNote, Spinner, Time, useLoad } from "@app/admin/ui";
import { fetchChangesets, fetchEditors, type ChangesetRow, type Filter } from "./api";
import { distanceText, periodProblem } from "./logic";
import { OutsideLink } from "./links";
import { ago } from "../osm";

const bad = (f: Filter): boolean => periodProblem({ days: f.days, from: f.from ?? "", to: f.to ?? "" }) !== "";

/** The changesets of the chosen area, period and search (one mapping session each): who, their comment, how many edits and objects, how many sensitive. Click a row to open it in the panel. */
export function ChangesetsTable({ filter, onOpen }: { filter: Filter; onOpen: (id: string, row: ChangesetRow) => void }) {
  const rows = useLoad(() => (bad(filter) ? Promise.resolve([] as ChangesetRow[]) : fetchChangesets(filter.region, filter.days, filter.q, filter.kind === "Sensitive", filter.from ?? "", filter.to ?? "")), [filter.region, filter.days, filter.q, filter.kind, filter.from, filter.to], 60_000);
  const list = rows.data ?? [];
  return (
    <div>
      <ErrorNote error={rows.error} onRetry={rows.reload} />
      <table className="w-full text-sm">
        <thead className="sticky top-0 z-[1] bg-background"><tr className="border-b text-left text-xs text-muted-foreground"><th className="px-3 py-2">Last edit</th><th className="px-3 py-2">Changeset</th><th className="px-3 py-2">Editor</th><th className="px-3 py-2">Comment</th><th className="px-3 py-2 text-end">Edits</th><th className="px-3 py-2 text-end">Objects</th><th className="px-3 py-2">Area</th></tr></thead>
        <tbody>
          {rows.loading && !rows.data && <tr><td colSpan={7} className="p-4"><Spinner /></td></tr>}
          {rows.data && list.length === 0 && <tr><td colSpan={7} className="p-2"><EmptyState title="No changesets" hint="Nothing stored matches these filters." /></td></tr>}
          {list.map((r) => (
            <tr key={r.changeset} className="cursor-pointer border-b align-top last:border-0 hover:bg-accent/40" onClick={() => onOpen(r.changeset, r)}>
              <td className="whitespace-nowrap px-3 py-2"><Time iso={r.last} /><span className="block text-xs text-muted-foreground">{ago(r.last)}</span></td>
              <td className="px-3 py-2"><span className="font-medium text-primary">#{r.changeset}</span>{r.sensitive > 0 && <Badge tone="bad" className="ms-2" icon={false}>{r.sensitive} sensitive</Badge>}{r.max_move_m > 200 && <Badge tone="warn" className="ms-1" icon={false}>Moved {distanceText(r.max_move_m)}</Badge>}</td>
              <td className="px-3 py-2">{r.editor}</td>
              <td className="max-w-[28rem] px-3 py-2"><span className="line-clamp-2 italic text-muted-foreground" title={r.comment}>{r.comment ? `“${r.comment}”` : "no comment"}</span></td>
              <td className="px-3 py-2 text-end tabular-nums">{r.edits}</td>
              <td className="px-3 py-2 text-end tabular-nums">{r.objects}</td>
              <td className="px-3 py-2">{r.areas}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Who is editing. "New" = the monitor saw this editor for the first time inside the period. Click a name to see only their changes. */
export function EditorsTable({ filter, onShow }: { filter: Filter; onShow: (editor: string) => void }) {
  const rows = useLoad(() => (bad(filter) ? Promise.resolve([]) : fetchEditors(filter.region, filter.days, filter.q, filter.from ?? "", filter.to ?? "")), [filter.region, filter.days, filter.q, filter.from, filter.to], 60_000);
  const list = rows.data ?? [];
  return (
    <div>
      <ErrorNote error={rows.error} onRetry={rows.reload} />
      <p className="px-3 py-1.5 text-xs text-muted-foreground">{list.length} editor{list.length === 1 ? "" : "s"}{list.some((r) => r.new) ? ` · ${list.filter((r) => r.new).length} new to the monitor` : ""}. “New” = first seen by the monitor inside the period.</p>
      <table className="w-full text-sm">
        <thead className="sticky top-0 z-[1] bg-background"><tr className="border-b text-left text-xs text-muted-foreground"><th className="px-3 py-2">Editor</th><th className="px-3 py-2 text-end">Edits in period</th><th className="px-3 py-2 text-end">All stored</th><th className="px-3 py-2 text-end">Sensitive</th><th className="px-3 py-2 text-end">Objects</th><th className="px-3 py-2 text-end">Changesets</th><th className="px-3 py-2">Last edit</th><th className="px-3 py-2">Areas</th></tr></thead>
        <tbody>
          {rows.loading && !rows.data && <tr><td colSpan={8} className="p-4"><Spinner /></td></tr>}
          {rows.data && list.length === 0 && <tr><td colSpan={8} className="p-2"><EmptyState title="No editors" hint="Nothing stored matches these filters." /></td></tr>}
          {list.map((r) => (
            <tr key={r.editor} className="border-b last:border-0">
              <td className="px-3 py-2"><button type="button" className="font-medium text-primary hover:underline" title="Show this editor's changes" onClick={() => onShow(r.editor)}>{r.editor}</button>{r.new && <Badge tone="info" className="ms-2" icon={false}>New</Badge>}<OutsideLink href={r.url} className="ms-2 text-xs text-muted-foreground">OSM profile</OutsideLink></td>
              <td className="px-3 py-2 text-end tabular-nums">{r.in_window}</td>
              <td className="px-3 py-2 text-end tabular-nums">{r.edits}</td>
              <td className="px-3 py-2 text-end tabular-nums">{r.sensitive ? <Badge tone="bad" icon={false}>{r.sensitive}</Badge> : 0}</td>
              <td className="px-3 py-2 text-end tabular-nums">{r.objects}</td>
              <td className="px-3 py-2 text-end tabular-nums">{r.changesets}</td>
              <td className="whitespace-nowrap px-3 py-2 text-xs text-muted-foreground">{ago(r.last)}</td>
              <td className="px-3 py-2 text-xs">{r.areas}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
