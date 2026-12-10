import { useState } from "react";
import { Button } from "@geoint/ui";
import { Check, X } from "lucide-react";
import { accessApi } from "../../access/client";
import { Card, ErrorNote, Section, Time, useAction, useLoad } from "../ui";

/** Pending role grants awaiting a second administrator (two-person rule). Renders nothing when there are none. */
export function RoleRequestsPanel({ onDecided, reloadKey }: { onDecided: (msg: string) => void; reloadKey: number }) {
  const reqs = useLoad(() => accessApi.roleRequests("pending"), [reloadKey]);
  const { busy, error, run } = useAction();
  const [active, setActive] = useState<string | null>(null);
  const items = reqs.data?.items ?? [];
  if (items.length === 0 && !reqs.error) return null;
  const decide = async (id: string, approve: boolean, email: string, role: string) => {
    setActive(id);
    const r = await run(() => accessApi.decideRoleRequest(id, approve));
    setActive(null);
    if (r.ok) {
      onDecided(`${approve ? "Approved" : "Rejected"} ${role} for ${email}.`);
      reqs.reload();
    }
  };
  return (
    <Section title="Pending role requests" description="These grants need approval from an administrator other than the requester.">
      <ErrorNote error={reqs.error ?? error} onRetry={reqs.reload} />
      <ul className="space-y-2">
        {items.map((r) => (
          <li key={r.request_id}>
            <Card className="flex flex-wrap items-center justify-between gap-3">
              <div className="min-w-0 text-sm">
                <p><strong>{r.role_label ?? r.role_id}</strong> for <span className="break-all">{r.user_email}</span></p>
                <p className="text-xs text-muted-foreground">Requested by {r.requested_by_email ?? "another administrator"} <Time iso={r.created_at} relative /></p>
              </div>
              <div className="flex gap-2">
                <Button type="button" size="sm" disabled={busy} onClick={() => void decide(r.request_id, true, r.user_email, r.role_id)}>
                  <Check className="me-1 h-4 w-4" aria-hidden="true" />{busy && active === r.request_id ? "Working..." : "Approve"}
                </Button>
                <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void decide(r.request_id, false, r.user_email, r.role_id)}>
                  <X className="me-1 h-4 w-4" aria-hidden="true" />Reject
                </Button>
              </div>
            </Card>
          </li>
        ))}
      </ul>
    </Section>
  );
}
