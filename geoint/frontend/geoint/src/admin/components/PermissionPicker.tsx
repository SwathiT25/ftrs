import { useId, useMemo, useState } from "react";
import { Button, Input, Label } from "@geoint/ui";
import type { PermissionInfo } from "../../access/types";
import { Checkbox } from "../ui";
import { plainCategory, plainPermission } from "../plain";

/** Permissions grouped by category with search and per-category select all. */
export function PermissionPicker({
  permissions,
  selected,
  onChange,
  disabled,
  label = "What this role may do",
}: {
  permissions: PermissionInfo[];
  selected: ReadonlySet<string>;
  onChange: (next: Set<string>) => void;
  disabled?: boolean;
  label?: string;
}) {
  const [q, setQ] = useState("");
  const searchId = useId();
  const needle = q.trim().toLowerCase();
  const groups = useMemo(() => {
    const map = new Map<string, PermissionInfo[]>();
    for (const p of permissions) {
      const plain = plainPermission(p.permission_id, p.description);
      if (needle && !p.permission_id.toLowerCase().includes(needle) && !plain.name.toLowerCase().includes(needle) && !plain.help.toLowerCase().includes(needle) && !plainCategory(p.category).toLowerCase().includes(needle)) continue;
      const list = map.get(p.category) ?? [];
      list.push(p);
      map.set(p.category, list);
    }
    return [...map.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [permissions, needle]);

  const set = (ids: string[], on: boolean) => {
    const next = new Set(selected);
    for (const id of ids) {
      if (on) next.add(id);
      else next.delete(id);
    }
    onChange(next);
  };

  return (
    <fieldset className="space-y-2" disabled={disabled}>
      <legend className="text-sm font-medium">
        {label} <span className="font-normal text-muted-foreground">({selected.size} selected)</span>
      </legend>
      <div>
        <Label htmlFor={searchId} className="sr-only">Search permissions</Label>
        <Input id={searchId} type="search" placeholder="Search…" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      <div className="max-h-72 space-y-3 overflow-auto rounded-md border border-border p-2">
        {groups.length === 0 && <p className="p-2 text-sm text-muted-foreground">No permissions match.</p>}
        {groups.map(([cat, list]) => {
          const ids = list.map((p) => p.permission_id);
          const all = ids.every((id) => selected.has(id));
          return (
            <div key={cat}>
              <div className="flex items-center justify-between gap-2">
                <h4 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{plainCategory(cat)}</h4>
                <Button type="button" size="sm" variant="ghost" onClick={() => set(ids, !all)}>
                  {all ? "Clear category" : "Select category"}
                </Button>
              </div>
              {list.map((p) => (
                <Checkbox
                  key={p.permission_id}
                  checked={selected.has(p.permission_id)}
                  onChange={(v) => set([p.permission_id], v)}
                  label={<span className="text-sm">{plainPermission(p.permission_id, p.description).name}</span>}
                  hint={<>{plainPermission(p.permission_id, p.description).help} <span className="font-mono text-[10px] opacity-60">{p.permission_id}</span></>}
                />
              ))}
            </div>
          );
        })}
      </div>
    </fieldset>
  );
}
