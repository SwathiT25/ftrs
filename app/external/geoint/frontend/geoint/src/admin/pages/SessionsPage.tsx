import { useState } from "react";
import { Button, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { LogOut, RefreshCw } from "lucide-react";
import { accessApi } from "../../access/client";
import { Badge, Card, ConfirmDialog, EmptyState, ErrorNote, PageHeader, PageLoading, Spinner, TableScroll, Time, useAction, useLoad, useNotice } from "../ui";

/** Global session visibility for a platform/customer administrator. Tokens are never returned. */
export default function SessionsPage() {
  const sessions = useLoad(() => accessApi.adminSessions(), [], 15_000);
  const notice = useNotice();
  const revoke = useAction();
  const [confirm, setConfirm] = useState(false);
  const items = sessions.data?.items ?? [];

  const revokeAll = async () => {
    const result = await revoke.run(() => accessApi.revokeAllSessions(false));
    if (result.ok) {
      notice.show(`Signed out ${result.value.revoked} other session${result.value.revoked === 1 ? "" : "s"}.`);
      sessions.reload();
    }
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title="Sessions"
        description="See active devices across the whole system without exposing session tokens. The emergency action signs out everyone except you."
        actions={<>
          <Button type="button" variant="outline" onClick={sessions.reload} disabled={sessions.loading}><RefreshCw className={`me-2 h-4 w-4 ${sessions.loading ? "animate-spin" : ""}`} aria-hidden="true" />Refresh</Button>
          <Button type="button" variant="destructive" onClick={() => setConfirm(true)} disabled={items.length === 0}><LogOut className="me-2 h-4 w-4" aria-hidden="true" />Sign out other sessions</Button>
        </>}
      />
      {notice.node}
      <ErrorNote error={sessions.error ?? revoke.error} onRetry={sessions.reload} />
      {!sessions.data && sessions.loading && <PageLoading label="Loading sessions…" />}
      {sessions.data && items.length === 0 && <EmptyState title="No active sessions" hint="All users are currently signed out." />}
      {items.length > 0 && (
        <Card className="p-0">
          <TableScroll>
            <Table>
              <TableHeader><TableRow><TableHead>Person</TableHead><TableHead>Device / network</TableHead><TableHead>Last activity</TableHead><TableHead>Expires</TableHead><TableHead>Status</TableHead></TableRow></TableHeader>
              <TableBody>{items.map((item) => (
                <TableRow key={item.id}>
                  <TableCell><div className="font-medium">{item.full_name || item.email}</div><div className="text-xs text-muted-foreground">{item.email}</div></TableCell>
                  <TableCell><div className="max-w-[24rem] break-words text-sm">{item.user_agent || "Unknown device"}</div><div className="text-xs text-muted-foreground">{item.ip || "Unknown address"}</div></TableCell>
                  <TableCell><Time iso={item.last_seen_at} relative /></TableCell>
                  <TableCell><Time iso={item.expires_at} /></TableCell>
                  <TableCell>{item.restricted ? <Badge tone="warn">Restricted: {item.restricted}</Badge> : <Badge tone="ok">Active</Badge>}</TableCell>
                </TableRow>
              ))}</TableBody>
            </Table>
          </TableScroll>
        </Card>
      )}
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Sign out every other session?"
        description="All other browsers and devices will be signed out immediately. Your current session stays active so you can continue administering the system."
        confirmLabel="Sign out others"
        destructive
        typeToConfirm="SIGN OUT"
        onConfirm={revokeAll}
      />
    </div>
  );
}
