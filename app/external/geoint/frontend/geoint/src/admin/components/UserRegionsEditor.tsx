import { Suspense, useEffect, useMemo, useState } from "react";
import { useSession } from "../../access/SessionContext";
import { DateTimeInput } from "../../components/DateInput";
import { Button, Input, Select } from "@geoint/ui";
import { Info } from "lucide-react";
import { accessApi } from "../../access/client";
import type { UserRegions } from "../../access/types";
import { useCustomerSlot } from "../../modules/registry";
import { toApiIso, toLocalInput } from "../format";
import { AdminScopeEditor } from "./AdminScopeEditor";
import { Checkbox, ErrorNote, Field, MultiPicker, Section, Spinner, useAction, useLoad, type PickerItem } from "../ui";

/** Edit one user's region access: region groups (with optional expiry) and directly granted locations. */
export function UserRegionsEditor({ userId, onSaved }: { userId: string; onSaved?: () => void }) {
  const { can } = useSession();
  const canSave = can("geoint.admin.regions");        // someone who may only look is not offered a Save that the server would refuse
  const Tools = useCustomerSlot("admin.group-tools");
  const state = useLoad(
    async () => {
      const [ur, regions, groups] = await Promise.all([accessApi.userRegions(userId), accessApi.regions(), accessApi.groups()]);
      return { ur, regions: regions.items, groups: groups.items };
    },
    [userId],
  );
  const [groupExp, setGroupExp] = useState<Map<string, string>>(new Map());
  const [direct, setDirect] = useState<Set<string>>(new Set());
  const [directExp, setDirectExp] = useState<Map<string, string>>(new Map());
  const [saved, setSaved] = useState<UserRegions | null>(null);
  const [filterGroup, setFilterGroup] = useState("");
  const [filterIds, setFilterIds] = useState<Set<number> | null>(null);
  const [filterError, setFilterError] = useState<unknown>(null);
  const [message, setMessage] = useState<string | null>(null);
  const { busy, error, run } = useAction();

  const ur = saved ?? state.data?.ur ?? null;
  useEffect(() => {
    const src = state.data?.ur;
    if (!src) return;
    setSaved(null);
    // A grant whose date has passed no longer gives access. It is left out of the form, so saving never trips over it (the server refuses past dates).
    const live = (iso: string | null | undefined) => !iso || Date.parse(iso) > Date.now();
    const groups = src.groups.filter((g) => live(g.expires_at));
    const direct = src.direct.filter((d) => live(d.expires_at));
    setGroupExp(new Map(groups.map((g) => [g.group_id, toLocalInput(g.expires_at)])));
    setDirect(new Set(direct.map((d) => String(d.location_id))));
    setDirectExp(new Map(direct.map((d) => [String(d.location_id), d.expires_at ?? ""])));
  }, [state.data]);

  useEffect(() => {
    if (!filterGroup) {
      setFilterIds(null);
      return;
    }
    let live = true;
    accessApi.group(filterGroup).then(
      (g) => live && (setFilterIds(new Set(g.location_ids)), setFilterError(null)),
      (e: unknown) => live && setFilterError(e),
    );
    return () => {
      live = false;
    };
  }, [filterGroup]);

  const regions = state.data?.regions ?? [];
  const groups = state.data?.groups ?? [];
  const items: PickerItem[] = useMemo(
    () => regions.filter((r) => !filterIds || filterIds.has(r.location_id)).map((r) => ({ id: String(r.location_id), label: r.location_name, hint: `#${r.location_id}` })),
    [regions, filterIds],
  );

  if (state.loading && !state.data) return <Spinner />;
  if (state.error && !state.data) return <ErrorNote error={state.error} onRetry={state.reload} />;
  if (!ur) return null;

  const total = regions.length;
  const sees = ur.region_scope === "all" ? total : ur.effective_location_ids.length;

  const save = async () => {
    setMessage(null);
    const groupsBody = [...groupExp.entries()].map(([group_id, exp]) => ({ group_id, expires_at: toApiIso(exp) }));
    const directBody = [...direct].map((id) => ({ location_id: Number(id), expires_at: directExp.get(id) || null }));
    const r = await run(() => accessApi.setUserRegions(userId, { direct: directBody, groups: groupsBody }));
    if (r.ok) {
      setSaved(r.value);
      setMessage("Region access saved.");
      onSaved?.();
    }
  };

  return (
    <div className="space-y-4">
      {ur.region_scope === "all" && (
        <div className="flex items-start gap-2 rounded-md border border-border bg-card px-3 py-2 text-sm">
          <Info className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>This user holds a role with all-region scope and sees every location. The grants below only apply if that role is removed.</span>
        </div>
      )}
      <p className="text-sm" role="status">
        <strong>Effective access:</strong> sees {sees} of {total} locations.
      </p>

      {ur.region_scope === "all" && <AdminScopeEditor userId={userId} regionScope={ur.region_scope} />}

      <Section title="Region groups" description="Granting a group gives access to all of its locations.">
        {groups.length === 0 ? (
          <p className="text-sm text-muted-foreground">No region groups exist yet.</p>
        ) : (
          <ul className="space-y-1">
            {groups.map((g) => {
              const on = groupExp.has(g.group_id);
              return (
                <li key={g.group_id} className="flex flex-wrap items-center gap-x-4 gap-y-1">
                  <div className="min-w-48 flex-1">
                    <Checkbox
                      checked={on}
                      onChange={(v) => setGroupExp((m) => { const n = new Map(m); if (v) n.set(g.group_id, ""); else n.delete(g.group_id); return n; })}
                      label={g.name}
                      hint={`${g.member_count} locations`}
                    />
                  </div>
                  {on && (
                    <Field label="Expires (optional)" className="w-56">
                      {(id) => <DateTimeInput id={id} value={groupExp.get(g.group_id) ?? ""} onChange={(v) => setGroupExp((m) => new Map(m).set(g.group_id, v))} />}
                    </Field>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </Section>

      <Section title="Individual locations">
        <MultiPicker
          label="Locations"
          items={items}
          selected={direct}
          onChange={setDirect}
          extraFilter={
            <div className="w-48">
              <label htmlFor="region-group-filter" className="sr-only">Filter by group</label>
              <Select id="region-group-filter" value={filterGroup} onChange={(e) => setFilterGroup(e.target.value)}>
                <option value="">All groups</option>
                {groups.map((g) => <option key={g.group_id} value={g.group_id}>{g.name}</option>)}
              </Select>
            </div>
          }
        />
        <ErrorNote error={filterError} />
        {Tools && (
          <Suspense fallback={null}>
            <Tools onAdd={(ids) => setDirect((d) => new Set([...d, ...ids.map(String)]))} onPlacesChanged={state.reload} />
          </Suspense>
        )}
      </Section>

      <ErrorNote error={error} />
      {message && <p role="status" className="text-sm text-emerald-700 dark:text-emerald-400">{message}</p>}
      <div className="flex justify-end">
        <Button type="button" onClick={() => void save()} disabled={busy || !canSave} title={canSave ? undefined : "You can see this person's places but not change them"}>{busy ? "Saving..." : "Save region access"}</Button>
      </div>
    </div>
  );
}
