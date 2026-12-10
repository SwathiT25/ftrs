/** The Regions tab of a person in the night-light workspace: which night-light region groups and single regions they were given. (Managers and administrators see every region whatever is ticked here.) */
import { useEffect, useMemo, useState } from "react";
import { Button } from "@geoint/ui";
import { ErrorNote, MultiPicker, Spinner, useAction, useLoad } from "@app/admin/ui";
import { fetchGroups, fetchRegions, fetchUserGrants, saveUserGrants } from "./api";

export default function NightUserRegionsEditor({ userId, onSaved }: { userId: string; onSaved: () => void }) {
  const data = useLoad(async () => { const [grants, groups, regions] = await Promise.all([fetchUserGrants(userId), fetchGroups(), fetchRegions()]); return { grants, groups, regions }; }, [userId], 0);
  const [groups, setGroups] = useState<Set<string>>(new Set());
  const [regions, setRegions] = useState<Set<string>>(new Set());
  const [saved, setSaved] = useState("");
  const { busy, error, run } = useAction();
  useEffect(() => { if (data.data) { setGroups(new Set(data.data.grants.groups.map(String))); setRegions(new Set(data.data.grants.regions.map(String))); } }, [data.data]);
  const groupItems = useMemo(() => (data.data?.groups ?? []).map((g) => ({ id: String(g.group_id), label: g.name, hint: `${g.region_ids.length} region${g.region_ids.length === 1 ? "" : "s"}` })), [data.data]);
  const regionItems = useMemo(() => (data.data?.regions ?? []).map((r) => ({ id: String(r.region_id), label: r.name, hint: `#${r.region_id}` })), [data.data]);
  const save = async () => {
    const r = await run(() => saveUserGrants(userId, { groups: [...groups].map(Number), regions: [...regions].map(Number) }));
    if (r.ok) { setSaved("Saved."); onSaved(); }
  };
  if (data.loading && !data.data) return <Spinner />;
  return (
    <div className="space-y-4">
      <ErrorNote error={data.error ?? error} onRetry={data.reload} />
      <p className="text-xs text-muted-foreground">Night-light regions this person may see. A manager or an administrator sees every region whatever is chosen here. A person also keeps the areas they add themselves.</p>
      <MultiPicker label="Region groups" items={groupItems} selected={groups} onChange={(n) => { setGroups(n); setSaved(""); }} maxHeightClass="max-h-40" />
      <MultiPicker label="Single regions" items={regionItems} selected={regions} onChange={(n) => { setRegions(n); setSaved(""); }} maxHeightClass="max-h-56" />
      <div className="flex items-center justify-end gap-3">{saved && <span className="text-xs text-emerald-600" role="status">{saved}</span>}<Button onClick={() => void save()} disabled={busy}>{busy ? "Saving…" : "Save regions"}</Button></div>
    </div>
  );
}
