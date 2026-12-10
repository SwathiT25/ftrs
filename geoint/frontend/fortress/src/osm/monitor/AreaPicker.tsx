import { useEffect, useId, useMemo, useRef, useState } from "react";
import { Check, ChevronDown, Layers, MapPin, Search, Shield, X } from "lucide-react";
import { Badge } from "@app/admin/ui";
import { ORIGIN_LABEL, areasForSelection, type OsmArea, type OsmBorder } from "../osm";

/**
 * Searchable watched-area selector: "All watched areas", per-area search and edit/sensitive counts.
 */
export default function AreaPicker({
  areas,
  borders = [],
  loading,
  value,
  onSelect,
}: {
  areas: OsmArea[];
  borders?: OsmBorder[];
  loading: boolean;
  value: string;
  onSelect: (name: string) => void;
}) {
  const listId = useId();
  const rootRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);

  const sorted = useMemo(
    () => [...areas].sort((a, b) => Number(b.active) - Number(a.active) || b.sensitive - a.sensitive || b.changes - a.changes || a.name.localeCompare(b.name)),
    [areas],
  );
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return q
      ? sorted.filter(
          (a) =>
            a.name.toLowerCase().includes(q) ||
            (a.origin && ORIGIN_LABEL[a.origin].toLowerCase().includes(q)),
        )
      : sorted;
  }, [sorted, query]);

  const selectedAreas = useMemo(() => (value !== "All" ? areasForSelection(areas, value) : []), [areas, value]);
  const selectedArea = selectedAreas.length === 1 ? selectedAreas[0] : null;
  const selectedLabel = value === "All" ? "All areas" : value;
  const selectedTotals = useMemo(
    () => selectedAreas.reduce((acc, a) => ({ changes: acc.changes + a.changes, sensitive: acc.sensitive + a.sensitive }), { changes: 0, sensitive: 0 }),
    [selectedAreas],
  );

  useEffect(() => setActive(0), [query]);
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [open]);

  const choose = (name: string) => {
    setQuery("");
    setOpen(false);
    onSelect(name);
  };

  const maxOptionIndex = filtered.length;
  const onKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setOpen(true);
      setActive((i) => Math.min(maxOptionIndex, i + 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActive((i) => Math.max(0, i - 1));
    } else if (event.key === "Enter" && open) {
      event.preventDefault();
      event.stopPropagation();
      if (active === 0) choose("All");
      else if (filtered[active - 1]) choose(filtered[active - 1].name);
    } else if (event.key === "Escape") {
      setOpen(false);
    }
  };

  if (value !== "All") {
    return (
      <div className="flex items-center gap-2 rounded-lg border border-primary/40 bg-primary/10 px-3 py-2">
        <Check className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-medium">{selectedLabel}</p>
          <p className="truncate text-xs tabular-nums text-muted-foreground">
            {selectedArea
              ? `${selectedArea.changes.toLocaleString()} changes${selectedArea.sensitive ? ` · ${selectedArea.sensitive.toLocaleString()} sensitive` : ""}${selectedArea.geometry ? " · boundary plotted" : ""}`
              : `${selectedAreas.length} watched area${selectedAreas.length === 1 ? "" : "s"} · ${selectedTotals.changes.toLocaleString()} changes${selectedTotals.sensitive ? ` · ${selectedTotals.sensitive.toLocaleString()} sensitive` : ""}`}
          </p>
        </div>
        <button
          type="button"
          onClick={() => onSelect("All")}
          className="rounded-md px-2 py-1 text-xs font-medium text-muted-foreground hover:bg-background hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          All areas
        </button>
      </div>
    );
  }

  return (
    <div ref={rootRef} className="relative">
      <div
        onClick={() => {
          inputRef.current?.focus();
          setOpen(true);
        }}
        className="flex cursor-pointer items-center gap-2 rounded-lg border border-input bg-background px-3 py-2 focus-within:ring-2 focus-within:ring-ring"
      >
        <Search className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
        <input
          ref={inputRef}
          type="text"
          role="combobox"
          aria-expanded={open}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-label="Search watched areas"
          placeholder={loading ? "Loading areas…" : `All watched areas (${areas.length}) — pick one…`}
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          onKeyDown={onKeyDown}
          className="min-w-0 flex-1 bg-transparent text-xs outline-none placeholder:text-muted-foreground"
        />
        {query && (
          <button
            type="button"
            aria-label="Clear area search"
            onClick={(e) => {
              e.stopPropagation();
              setQuery("");
              inputRef.current?.focus();
            }}
            className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        )}
        <button
          type="button"
          aria-label="Toggle watched areas list"
          onClick={(e) => {
            e.stopPropagation();
            setOpen((o) => !o);
            inputRef.current?.focus();
          }}
          className="-me-1 rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
        >
          <ChevronDown className={`h-4 w-4 transition-transform ${open ? "rotate-180" : ""}`} aria-hidden="true" />
        </button>
      </div>
      {open && (
        <ul id={listId} role="listbox" aria-label="Watched areas" className="absolute left-0 right-0 top-full z-30 mt-1 max-h-64 overflow-y-auto rounded-lg border border-border bg-popover p-1 shadow-xl">
          <li
            role="option"
            aria-selected={active === 0}
            onPointerEnter={() => setActive(0)}
            onClick={() => choose("All")}
            className={`flex cursor-pointer items-center justify-between gap-2 rounded-md px-3 py-2 text-xs ${active === 0 ? "bg-accent text-accent-foreground" : "hover:bg-accent/50"}`}
          >
            <span className="flex items-center gap-2 font-medium">
              <Layers className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
              All watched areas
            </span>
            <span className="tabular-nums text-muted-foreground">{areas.length}</span>
          </li>
          {filtered.length ? (
            filtered.map((a, idx) => {
              const optIdx = 1 + idx;
              return (
                <li
                  key={a.area_id}
                  role="option"
                  aria-selected={active === optIdx}
                  onPointerEnter={() => setActive(optIdx)}
                  onClick={() => choose(a.name)}
                  className={`flex cursor-pointer items-center justify-between gap-2 rounded-md px-3 py-2 text-xs ${active === optIdx ? "bg-accent text-accent-foreground" : "hover:bg-accent/50"}`}
                >
                  <span className="flex min-w-0 items-center gap-1.5">
                    <MapPin className={`h-3.5 w-3.5 shrink-0 ${a.sensitive > 0 ? "text-red-500" : "text-muted-foreground"}`} aria-hidden="true" />
                    <span className="truncate font-medium">{a.name}</span>
                    {!a.active && <Badge tone="neutral" icon={false}>Paused</Badge>}
                  </span>
                  <span className="shrink-0 tabular-nums text-muted-foreground">
                    {a.changes.toLocaleString()}
                    {a.sensitive > 0 ? <span className="ms-1 text-red-500">({a.sensitive} hot)</span> : ""}
                  </span>
                </li>
              );
            })
          ) : (
            <li className="p-3 text-center text-xs text-muted-foreground">{loading ? "Loading areas…" : "No matching watched area"}</li>
          )}
        </ul>
      )}
    </div>
  );
}
