import { useMemo, useState } from "react";
import { Button, Input } from "@geoint/ui";
import { Eye, Play, RefreshCw } from "lucide-react";
import { Badge, EmptyState, ErrorNote, PageHeader, Spinner, TableScroll, Tabs, useAction, useLoad, useNotice } from "@app/admin/ui";
import { useCan } from "@app/access/SessionContext";
import { AircraftSettings } from "./AircraftSettings";
import { PictureCheck } from "./PictureCheck";
import { PlaceAircraft } from "./PlaceAircraft";
import { bulkIds, countNow, countText, fetchPlaces, fetchStatus, modelLine, switchPlace, switchPlaces, trendTone, visibleText, type PlaceRow } from "./flight";

type Tab = "places" | "picture" | "settings";

/** The deep link of an alert or e-mail: #/aircraft?place=<id>&run=<id>. */
function fromHash(hash: string): { place: number | null; run: string } {
  const q = new URLSearchParams(hash.split("?")[1] ?? "");
  const place = Number(q.get("place"));
  const run = q.get("run") ?? "";
  return { place: Number.isInteger(place) && place > 0 ? place : null, run: /^[0-9a-f]{32}$/.test(run) ? run : "" };
}

/** Aircraft counted in the pictures of watched places: switch places on, see the counts, check the boxes, count a picture you upload. */
export default function AircraftPage() {
  const canConfigure = useCan("geoint.scan.configure");
  const canRun = useCan("geoint.scan.run");
  const status = useLoad(fetchStatus, [], 60_000);
  const places = useLoad(fetchPlaces, [], 20_000);
  const act = useAction();
  const notice = useNotice();
  const start = useMemo(() => fromHash(window.location.hash), []);
  const [tab, setTab] = useState<Tab>("places");
  const [open, setOpen] = useState<number | null>(start.place);
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [search, setSearch] = useState("");
  const rows = (places.data ?? []).filter((p) => p.location_name.toLowerCase().includes(search.trim().toLowerCase()));
  const line = modelLine(status.data ?? null);
  const current = (places.data ?? []).find((p) => p.location_id === open);

  const reload = () => { status.reload(); places.reload(); };
  const toggle = async (p: PlaceRow) => { const r = await act.run(() => switchPlace(p.location_id, !p.enabled)); if (r.ok) reload(); };
  const bulk = async (enable: boolean) => {
    const ids = bulkIds(rows, picked, enable);
    if (!ids.length) return;
    const r = await act.run(() => switchPlaces(ids, enable));
    if (r.ok) { notice.show(`${r.value.changed} place${r.value.changed === 1 ? "" : "s"} switched ${enable ? "on" : "off"}.`); setPicked(new Set()); reload(); }
  };
  const count = async (p: PlaceRow) => { const r = await act.run(() => countNow(p.location_id)); if (r.ok) { notice.show(`Counting ${p.location_name}…`); window.setTimeout(places.reload, 5000); } };
  const pickAll = (on: boolean) => setPicked(on ? new Set(rows.map((r) => r.location_id)) : new Set());

  if (open !== null) return <PlaceAircraft locationId={open} name={current?.location_name ?? `Place ${open}`} initialRun={start.place === open ? start.run : ""} onBack={() => { setOpen(null); places.reload(); }} />;

  return (
    <div className="space-y-6">
      <PageHeader title="Aircraft" description="Aircraft counted in the satellite pictures of the places you switch on. Each daily scan counts the newest picture, compares it with the last clear count, and raises an alert when it rises."
        actions={<Button variant="outline" onClick={reload}><RefreshCw className="me-2 h-4 w-4" aria-hidden="true" />Refresh</Button>} />
      {notice.node}
      <ErrorNote error={places.error ?? status.error ?? act.error} />
      <div role="status" className={`rounded-md border p-3 text-sm ${line.tone === "bad" ? "border-destructive/40 bg-destructive/10" : line.tone === "warn" ? "border-amber-400/50 bg-amber-50 text-amber-950 dark:bg-amber-950 dark:text-amber-100" : "bg-muted/30"}`}>{line.text}</div>
      <Tabs<Tab> label="Aircraft sections" value={tab} onChange={setTab} tabs={[{ id: "places", label: "Places" }, { id: "picture", label: "Count a picture" }, { id: "settings", label: "Settings" }]} />

      {tab === "places" && (
        <div className="space-y-3" role="tabpanel" aria-label="Places">
          <div className="flex flex-wrap items-center gap-2">
            <Input className="w-64" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search places…" aria-label="Search places" />
            <span className="grow" />
            {canConfigure && <>
              <Button size="sm" variant="outline" onClick={() => void bulk(true)} disabled={act.busy || bulkIds(rows, picked, true).length === 0}>Switch on selected</Button>
              <Button size="sm" variant="outline" onClick={() => void bulk(false)} disabled={act.busy || bulkIds(rows, picked, false).length === 0}>Switch off selected</Button>
            </>}
          </div>
          {places.loading && !places.data && <Spinner />}
          {places.data && rows.length === 0 && <EmptyState title="No place found" hint={search ? "No place matches the search." : "Add places first."} />}
          {rows.length > 0 && (
            <TableScroll>
              <table className="w-full text-sm">
                <thead><tr>{canConfigure && <th className="w-8 px-3"><input type="checkbox" className="h-4 w-4 accent-[hsl(var(--primary))]" aria-label="Select all places" checked={picked.size === rows.length} onChange={(e) => pickAll(e.target.checked)} /></th>}
                  <th className="px-3 text-start">Place</th><th className="px-3 text-start">Counting</th><th className="px-3 text-start">Latest count</th><th className="px-3 text-start">Picture</th><th className="px-3 text-start">Actions</th></tr></thead>
                <tbody>
                  {rows.map((p) => (
                    <tr key={p.location_id} className="align-top">
                      {canConfigure && <td className="px-3 py-2"><input type="checkbox" className="h-4 w-4 accent-[hsl(var(--primary))]" aria-label={`Select ${p.location_name}`} checked={picked.has(p.location_id)} onChange={(e) => setPicked((s) => { const n = new Set(s); if (e.target.checked) n.add(p.location_id); else n.delete(p.location_id); return n; })} /></td>}
                      <td className="px-3 py-2 font-medium">{p.location_name}</td>
                      <td className="px-3 py-2">{canConfigure
                        ? <button type="button" role="switch" aria-checked={p.enabled} aria-label={`Count aircraft at ${p.location_name}`} disabled={act.busy} onClick={() => void toggle(p)} className={`rounded-full border px-3 py-0.5 text-xs ${p.enabled ? "border-primary bg-primary text-primary-foreground" : "hover:bg-accent"}`}>{p.enabled ? "On" : "Off"}</button>
                        : <Badge tone={p.enabled ? "ok" : "neutral"}>{p.enabled ? "On" : "Off"}</Badge>}</td>
                      <td className="px-3 py-2">{p.latest ? <Badge tone={trendTone(p)}>{countText(p)}</Badge> : <span className="text-muted-foreground">{p.last_status === "no_model" ? "No model" : p.last_status === "failed" ? `Failed: ${p.last_error ?? ""}` : p.enabled ? "waiting for the next scan" : "off"}</span>}</td>
                      <td className="px-3 py-2 text-xs text-muted-foreground">{p.latest ? `${p.latest.picture_date} · ${visibleText(p.latest.visible_percent)}` : "-"}</td>
                      <td className="px-3 py-2"><div className="flex gap-1">
                        <Button size="sm" variant="outline" onClick={() => setOpen(p.location_id)}><Eye className="me-1 h-4 w-4" aria-hidden="true" />Open</Button>
                        {canRun && p.enabled && <Button size="sm" variant="outline" onClick={() => void count(p)} disabled={act.busy}><Play className="me-1 h-4 w-4" aria-hidden="true" />Count now</Button>}
                      </div></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableScroll>
          )}
        </div>
      )}
      {tab === "picture" && <PictureCheck defaultConfidence={status.data?.settings.min_confidence ?? 0.4} />}
      {tab === "settings" && (status.data ? <AircraftSettings settings={status.data.settings} canEdit={canConfigure} onSaved={reload} /> : <Spinner />)}
    </div>
  );
}
