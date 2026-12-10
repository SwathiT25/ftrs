import { useEffect, useMemo, useState } from "react";
import { formatDate, formatDatesInText } from "@app/lib/date-format";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@geoint/ui";
import { LoaderCircle, ScanLine } from "lucide-react";
import { OPEN_FORTRESS_SCAN_EVENT } from "../lib/fortress";
import { CancelScanButton, ItemProgress, percent, useScanStatus, value } from "./ScanProgress";

export function FortressScanIndicator() {
  const status = useScanStatus();
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const openProgress = () => setOpen(true);
    window.addEventListener(OPEN_FORTRESS_SCAN_EVENT, openProgress);
    return () => window.removeEventListener(OPEN_FORTRESS_SCAN_EVENT, openProgress);
  }, []);

  const current = status?.current_run;
  const run = current?.run;
  const items = useMemo(() => current?.items ?? [], [current]);
  if (!current || !run) return null;

  const overall = percent(run);
  const currentLocation = value(run, "current_location_name");
  const stage = value(run, "stage") || "scanning";

  return (
    <>
      <Button
        aria-label="View scan progress"
        className="h-8 max-w-56 gap-1.5 border border-primary/30 bg-primary/10 px-2 text-xs text-primary hover:bg-primary/20"
        onClick={() => setOpen(true)}
        size="sm"
        title="View scan progress"
        variant="ghost"
      >
        <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
        <span className="hidden truncate sm:inline">Scanning</span>
        <span>{overall.toFixed(0)}%</span>
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[min(85vh,760px)] max-w-2xl" bodyClassName="min-h-0 flex-1 gap-0 overflow-x-hidden overflow-y-auto p-0">
          <DialogHeader className="border-b px-5 py-4">
            <DialogTitle className="flex items-center gap-2"><ScanLine className="h-4 w-4 text-primary" />{value(run, "run_label") || "Scan in progress"}</DialogTitle>
            <DialogDescription>
              {run.compare_two_dates ? `${formatDate(value(run, "requested_before_date"), "")} → ${formatDate(value(run, "requested_after_date"), "")}` : formatDate(value(run, "logical_local_date"), "")} · {stage}{currentLocation ? ` · ${currentLocation}` : ""}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 p-4">
            <div className="flex justify-end"><CancelScanButton run={run} /></div>
            <div className="rounded-md border bg-muted/30 p-3">
              <div className="mb-2 flex items-center justify-between text-sm font-medium"><span>{formatDatesInText(String(value(run, "current_message") || "Scanning locations"))}</span><span>{overall.toFixed(0)}%</span></div>
              <div className="h-2 overflow-hidden rounded-full bg-muted"><div className="h-full bg-primary transition-all" style={{ width: `${overall}%` }} /></div>
              <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground"><span>Total: {String(run.total_locations ?? items.length)}</span><span>Completed: {String(run.succeeded_locations ?? 0)}</span><span>Failed: {String(run.failed_locations ?? 0)}</span><span>Baseline missing: {String(run.baseline_missing_locations ?? 0)}</span></div>
            </div>
            <div className="rounded-md border">
              {items.map((item) => <ItemProgress item={item} key={item.item_id} />)}
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
