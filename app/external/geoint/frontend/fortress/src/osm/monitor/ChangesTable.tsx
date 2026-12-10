import { useEffect, useRef } from "react";
import { Button } from "@geoint/ui";
import { History, MapPin } from "lucide-react";
import { Badge, Spinner, Time } from "@app/admin/ui";
import type { Change } from "./api";
import { changeKey, distanceText, type SortKey } from "./logic";
import TagChanges from "./TagChanges";
import { ago } from "../osm";

export const isDemo = (c: Pick<Change, "name">): boolean => c.name.startsWith("[DEMO]");

/** Every change as a table (the "attribute table" under the map). A row is linked to the map: click it and the map flies there; click a point on the map and its row is scrolled into view and highlighted. */
export default function ChangesTable({ rows, loading, selectedKey, onSelect, onHistory, onChangeset, onEditor, sort, onSort }: {
  rows: Change[]; loading: boolean; selectedKey: string | null; onSelect: (c: Change) => void; onHistory: (c: Change) => void; onChangeset: (id: string) => void; onEditor: (name: string) => void;
  sort: SortKey; onSort: (s: SortKey) => void;
}) {
  const body = useRef<HTMLTableSectionElement>(null);
  useEffect(() => {                                                 // a point clicked on the map: bring its row into view (and make sure it is among the rows drawn)
    if (!selectedKey) return;
    body.current?.querySelector<HTMLElement>(`[data-key="${CSS.escape(selectedKey)}"]`)?.scrollIntoView({ block: "nearest" });
  }, [selectedKey]);                                                // eslint-disable-line react-hooks/exhaustive-deps

  // a click on a column heading sorts by it; a second click on Time flips newest / oldest
  const head = (label: string, key: SortKey | null, flip?: SortKey) => {
    const on = key !== null && (sort === key || sort === flip);
    return <th className="px-3 py-2" aria-sort={on ? (sort === "oldest" ? "ascending" : "descending") : "none"}>{key === null ? label : (
      <button type="button" className={`inline-flex items-center gap-1 ${on ? "text-foreground" : "hover:text-foreground"}`} onClick={() => onSort(flip && sort === key ? flip : key)} title={`Sort by ${label.toLowerCase()}`}>{label}{on && <span aria-hidden="true">{sort === "oldest" ? "▲" : "▼"}</span>}</button>)}</th>;
  };
  return (
    <div>
      <table className="w-full text-sm">
        <thead className="sticky top-0 z-[1] bg-background"><tr className="border-b text-left text-xs text-muted-foreground">{head("Time", "newest", "oldest")}{head("Object", "object")}{head("Editor", "editor")}{head("What changed (most moved)", "moved")}{head("Region", null)}{head("Position", null)}<th className="px-3 py-2"><span className="sr-only">Actions</span></th></tr></thead>
        <tbody ref={body}>
          {loading && rows.length === 0 && <tr><td colSpan={7} className="p-4"><Spinner /></td></tr>}
          {!loading && rows.length === 0 && <tr><td colSpan={7} className="p-6 text-center text-muted-foreground">No changes match the filters.</td></tr>}
          {rows.map((c) => (
            <tr key={changeKey(c)} data-key={changeKey(c)} onClick={() => onSelect(c)} className={`cursor-pointer border-b align-top last:border-0 hover:bg-accent/40 ${changeKey(c) === selectedKey ? "bg-accent" : ""}`}>
              <td className="whitespace-nowrap px-3 py-2"><Time iso={c.ts} /><span className="block text-xs text-muted-foreground">{ago(c.ts)}</span></td>
              <td className="px-3 py-2"><button type="button" className="font-medium text-primary hover:underline" title="Open its version history" onClick={(e) => { e.stopPropagation(); onHistory(c); }}>{c.type}/{c.osm_id}</button> <span className="text-xs text-muted-foreground">v{c.version}</span>{c.name && <span className="block">{c.name}</span>}</td>
              <td className="px-3 py-2">{c.editor ? <button type="button" className="text-primary hover:underline" title="Show only this editor's changes" onClick={(e) => { e.stopPropagation(); onEditor(c.editor); }}>{c.editor}</button> : <span className="text-muted-foreground">unknown</span>}
                {c.comment && <span className="block max-w-[14rem] truncate text-xs italic text-muted-foreground" title={c.comment}>“{c.comment}”</span>}
                {c.changeset && !isDemo(c) && <button type="button" className="block text-xs text-primary hover:underline" onClick={(e) => { e.stopPropagation(); onChangeset(c.changeset); }}>changeset {c.changeset}</button>}</td>
              <td className="px-3 py-2">{c.sensitive && <Badge tone="bad" icon={false}>Sensitive</Badge>}{c.displacement > 0 && <Badge tone="warn" icon={false} className="ms-1">Moved {distanceText(c.displacement)}</Badge>}<div className="mt-1 max-w-[34rem]"><TagChanges text={c.tag_changes} type={c.type} /></div></td>
              <td className="px-3 py-2">{c.region}</td>
              <td className="whitespace-nowrap px-3 py-2 text-xs">{c.lat !== null && c.lon !== null ? <span className="inline-flex items-center gap-1 text-muted-foreground"><MapPin className="h-3.5 w-3.5" aria-hidden="true" />{Number(c.lat).toFixed(4)}, {Number(c.lon).toFixed(4)}</span> : <span className="text-muted-foreground">none</span>}</td>
              <td className="px-3 py-2"><Button size="sm" variant="outline" disabled={isDemo(c)} title={isDemo(c) ? "Demo rows have no real history" : "Version history"} onClick={(e) => { e.stopPropagation(); onHistory(c); }}><History className="me-1.5 h-4 w-4" aria-hidden="true" />History</Button></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
