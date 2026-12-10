import { formatDateTimeSeconds } from "@app/lib/date-format";
import { Button, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { Card, EmptyState, ErrorNote, PageHeader, Spinner, TableScroll, useLoad } from "@app/admin/ui";
import { call } from "../../../lib/api";
import { describeActivity, operationNameIndex, type Activity } from "./activity";

export default function ActivityPage() {
  const data = useLoad(() => call<Activity[]>("/fortress/audit/events?limit=200"), []);
  const accessPolicyError = data.error instanceof Error && data.error.message === "no_policy"
    ? new Error("The server has no access rule for this activity request. Ask an administrator to update the active route policy, then retry.")
    : data.error;
  const operationNames = operationNameIndex(data.data ?? []);
  return (
    <div className="space-y-4">
      <PageHeader title="Place & scan activity" description="See who added places, changed scan areas, and started or controlled scans." actions={<Button type="button" variant="outline" onClick={data.reload}>Refresh</Button>} />
      <ErrorNote error={accessPolicyError} onRetry={data.reload} />
      {data.loading && !data.data ? <Spinner /> : !data.error && data.data?.length === 0 ? (
        <EmptyState title="No place or scan activity yet" hint="Actions on places and scans will appear here." />
      ) : data.data && data.data.length > 0 ? (
        <Card className="p-0">
          <TableScroll>
            <Table>
              <TableHeader><TableRow><TableHead>When</TableHead><TableHead>Who</TableHead><TableHead>What happened</TableHead></TableRow></TableHeader>
              <TableBody>
                {data.data.map((event) => (
                  <TableRow key={event.audit_id}>
                    <TableCell className="whitespace-nowrap text-xs text-muted-foreground">{event.created_at ? formatDateTimeSeconds(event.created_at) : "—"}</TableCell>
                    <TableCell className="min-w-36 break-all font-medium">{(event.actor ?? "System").replace(/^(user|service):/, "")}</TableCell>
                    <TableCell className="min-w-64 break-words">{describeActivity(event, operationNames)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableScroll>
        </Card>
      ) : null}
    </div>
  );
}
