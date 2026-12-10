import { useEffect, useState } from "react";
import { Button, Input, Label, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { RefreshCw } from "lucide-react";
import { ErrorNote, PageLoading, TableScroll, useLoad, useNotice } from "../ui";
import { accessApi } from "../../access/client";
import { listDownloadQuotas, setDownloadQuota } from "../change-items";

/** Daily download allowances: one for everybody and one for each person. */
export default function DownloadQuotaPanel() {
  const notice = useNotice();
  const quotas = useLoad(() => listDownloadQuotas(), []);
  const people = useLoad(() => accessApi.users({ limit: 200 }), []);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [newKey, setNewKey] = useState("");
  const [newLimit, setNewLimit] = useState("100");

  useEffect(() => {
    if (!quotas.data) return;
    const next = Object.fromEntries(quotas.data.limits.map((row) => [row.scope_key, String(row.daily_limit)]));
    for (const u of people.data?.items ?? []) {
      const key = `user:${u.email}`;
      if (!(key in next)) next[key] = "100";
    }
    setDraft(next);
  }, [quotas.data, people.data]);

  const save = async (scopeKey: string) => {
    const value = Number(draft[scopeKey]);
    if (!Number.isInteger(value) || value < 0) { notice.show("Enter a whole number of 0 or more."); return; }
    try {
      await setDownloadQuota(scopeKey, value);
      notice.show(`${scopeKey === "global" ? "Overall" : scopeKey} limit set to ${value} per day.`);
      quotas.reload();
    } catch (error) {
      notice.show(error instanceof Error ? error.message : "Could not save the limit.");
    }
  };

  const addUser = async () => {
    const key = newKey.trim().startsWith("user:") ? newKey.trim() : `user:${newKey.trim()}`;
    const value = Number(newLimit);
    if (newKey.trim().length < 2 || !Number.isInteger(value) || value < 0) { notice.show("Give a person and a whole number of 0 or more."); return; }
    try {
      await setDownloadQuota(key, value);
      notice.show(`${key} limit set to ${value} per day.`);
      setNewKey("");
      quotas.reload();
    } catch (error) {
      notice.show(error instanceof Error ? error.message : "Could not save the limit.");
    }
  };

  const usedOf = (key: string) => quotas.data?.usage_by_scope[key] ?? 0;
  const limitOf = (key: string) => quotas.data?.limits.find((l) => l.scope_key === key)?.daily_limit ?? 100;
  const global = quotas.data ? { used: quotas.data.usage.global, limit: limitOf("global") } : null;

  return (
    <section className="space-y-4" aria-label="Download quotas">
      <p className="text-sm text-muted-foreground">Each download uses one credit from the person and one from the overall allowance. Caps reset every UTC day.</p>
      {global && (
        <div className="grid gap-3 sm:grid-cols-3">
          <div className="rounded-lg border bg-card p-3"><p className="text-xs text-muted-foreground">Overall limit (today)</p><p className="text-xl font-semibold tabular-nums">{global.limit}</p></div>
          <div className="rounded-lg border bg-card p-3"><p className="text-xs text-muted-foreground">Used overall</p><p className="text-xl font-semibold tabular-nums">{global.used}</p></div>
          <div className="rounded-lg border bg-card p-3"><p className="text-xs text-muted-foreground">Remaining overall</p><p className={`text-xl font-semibold tabular-nums ${global.limit - global.used <= 0 ? "text-destructive" : "text-emerald-600 dark:text-emerald-400"}`}>{Math.max(0, global.limit - global.used)}</p></div>
        </div>
      )}
      <ErrorNote error={quotas.error} onRetry={() => quotas.reload()} />
      {!quotas.data && quotas.loading && <PageLoading label="Loading download limits…" />}

      {quotas.data && (
        <TableScroll>
          <Table>
            <TableHeader>
              <TableRow><TableHead>Person / scope</TableHead><TableHead className="text-right">Used</TableHead><TableHead className="text-right">Remaining</TableHead><TableHead>Limit / day</TableHead><TableHead><span className="sr-only">Save</span></TableHead></TableRow>
            </TableHeader>
            <TableBody>
              {quotas.data.limits.map((row) => {
                const used = usedOf(row.scope_key);
                const remaining = Math.max(0, row.daily_limit - used);
                return (
                  <TableRow key={row.scope_key}>
                    <TableCell className="font-medium">{row.scope_key === "global" ? "Everyone (overall)" : row.scope_key}</TableCell>
                    <TableCell className="text-right tabular-nums">{used}</TableCell>
                    <TableCell className={`text-right tabular-nums font-medium ${remaining <= 0 ? "text-destructive" : ""}`}>{remaining}</TableCell>
                    <TableCell>
                      <Input type="number" min={0} aria-label={`Daily limit for ${row.scope_key}`} value={draft[row.scope_key] ?? String(row.daily_limit)} onChange={(event) => setDraft((current) => ({ ...current, [row.scope_key]: event.target.value }))} className="w-28" />
                    </TableCell>
                    <TableCell><Button type="button" size="sm" variant="outline" onClick={() => void save(row.scope_key)}>Save</Button></TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </TableScroll>
      )}

      {people.data?.items && people.data.items.length > 0 && (
        <div>
          <p className="mb-2 text-sm font-medium">Every person's daily allowance</p>
          <TableScroll>
            <Table>
              <TableHeader><TableRow><TableHead>Person</TableHead><TableHead className="text-right">Used</TableHead><TableHead className="text-right">Left</TableHead><TableHead>Limit / day</TableHead><TableHead><span className="sr-only">Save</span></TableHead></TableRow></TableHeader>
              <TableBody>
                {people.data.items.map((u) => {
                  const key = `user:${u.email}`;
                  const limit = quotas.data?.limits.find((l) => l.scope_key === key)?.daily_limit ?? 100;
                  const used = usedOf(key);
                  const remaining = Math.max(0, limit - used);
                  return (
                    <TableRow key={u.user_id}>
                      <TableCell>{u.email}</TableCell>
                      <TableCell className="text-right tabular-nums">{used}</TableCell>
                      <TableCell className={`text-right tabular-nums font-medium ${remaining <= 0 ? "text-destructive" : ""}`}>{remaining}</TableCell>
                      <TableCell>
                        <Input type="number" min={0} aria-label={`Daily limit for ${u.email}`} value={draft[key] ?? String(limit)} onChange={(event) => setDraft((current) => ({ ...current, [key]: event.target.value }))} className="w-28" />
                      </TableCell>
                      <TableCell><Button type="button" size="sm" variant="outline" onClick={() => void save(key)}>Save</Button></TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </TableScroll>
        </div>
      )}
      {notice.node}
      <div className="flex flex-wrap items-end gap-3 rounded-md border p-3">
        <div className="min-w-48 flex-1">
          <Label htmlFor="quota-user">Person (user key or e-mail)</Label>
          <Input id="quota-user" value={newKey} onChange={(event) => setNewKey(event.target.value)} placeholder="user:alice@example.org" />
        </div>
        <div className="w-32">
          <Label htmlFor="quota-limit">Per day</Label>
          <Input id="quota-limit" type="number" min={0} value={newLimit} onChange={(event) => setNewLimit(event.target.value)} />
        </div>
        <Button type="button" onClick={() => void addUser()}>Set person limit</Button>
        <Button type="button" variant="outline" onClick={() => quotas.reload()}><RefreshCw className="me-2 h-4 w-4" aria-hidden="true" />Refresh</Button>
      </div>
    </section>
  );
}
