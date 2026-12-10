import { formatDate, formatDateTime } from "../../lib/date-format";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@geoint/ui";
import { ExternalLink, History } from "lucide-react";
import { Badge, ErrorNote, Spinner, useLoad } from "../../admin/ui";
import { getActiveCustomer } from "../../modules/registry";
import { areaUsedText, fetchScanHistory, foundText, kindText, pictureText, scanReason, statusChip, type ScanHistoryRow } from "./scanhistory";
import { openReviewOnMap } from "./review-link";

const day = (v: string) => formatDate(v);

function Row({ row, onOpen }: { row: ScanHistoryRow; onOpen: ((changeRunId: string) => void) | null }) {
  const chip = statusChip(row.status);
  const reason = scanReason(row);
  const found = foundText(row.change);
  return (
    <li className="space-y-1 p-3 text-sm" data-testid="history-row">
      <div className="flex flex-wrap items-center gap-2">
        <strong>{row.scan_date ? day(row.scan_date) : "-"}</strong>
        <span className="text-muted-foreground">{kindText(row.kind)}{row.compared_two_dates ? " · two chosen dates" : ""}</span>
        <Badge tone={chip.tone}>{chip.label}</Badge>
        {row.finished_at && <span className="text-xs text-muted-foreground">{formatDateTime(row.finished_at, "")}</span>}
      </div>
      {reason && <p className="text-destructive">{reason}</p>}
      <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-2">
        <div><dt className="text-xs text-muted-foreground">Area used</dt><dd>{areaUsedText(row.aoi)}</dd></div>
        <div><dt className="text-xs text-muted-foreground">Pictures used</dt><dd>
          {row.before_picture ? <>Before: {pictureText(row.before_picture, day)}<br /></> : null}
          After: {pictureText(row.after_picture, day)}
        </dd></div>
      </dl>
      {row.change ? (
        <div className="flex flex-wrap items-center gap-2">
          <span><span className="text-xs text-muted-foreground">Found: </span>{found}</span>
          {onOpen ? <Button size="sm" variant="outline" onClick={() => onOpen(row.change!.change_run_id)}><ExternalLink className="mr-1 h-3.5 w-3.5" aria-hidden="true" />Open before/after review</Button> : <span className="text-xs text-muted-foreground">Result {row.change.change_run_id.slice(0, 8)}</span>}
        </div>
      ) : <p className="text-xs text-muted-foreground">Nothing was compared in this scan.</p>}
    </li>
  );
}

type Place = { location_id: number; location_name: string };

/** The scans of one place, newest first (shared by the dialog and the Administration page). `onOpened` runs once a result's review has opened. */
export function ScanHistoryList({ place, onOpened }: { place: Place; onOpened?: () => void }) {
  const history = useLoad(() => fetchScanHistory(place.location_id), [place.location_id]);
  // "Open before/after review" exists only when the customer supplies a way to open a result (featureHooks.openReview); the caller is told once it has begun,
  // unless the customer answers `false` (for example when the person chose to stay on an unsaved review).
  const hook = getActiveCustomer()?.featureHooks?.openReview;
  const open = hook ? (changeRunId: string) => {
    onOpened?.();
    openReviewOnMap(changeRunId);
  } : null;
  const scans = history.data?.scans ?? [];
  return (
    <>
      <ErrorNote error={history.error} onRetry={history.reload} />
      {history.loading && !history.data ? <Spinner /> : scans.length === 0 ? <p className="text-sm text-muted-foreground">This place has not been scanned yet.</p> : (
        <ul className="divide-y rounded-md border" aria-label="Scans">{scans.map((row) => <Row key={row.scan_item_id} row={row} onOpen={open} />)}</ul>
      )}
    </>
  );
}

/** The scans of one place in a dialog (the History button on the Places page). */
export function ScanHistoryDialog({ place, onClose }: { place: Place; onClose: () => void }) {
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90vh] max-w-3xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle><History className="mr-2 inline h-4 w-4" aria-hidden="true" />History of {place.location_name}</DialogTitle>
          <DialogDescription>Every scan of this place, newest first. Only a scan that finished completely moves the "Last good scan" date.</DialogDescription>
        </DialogHeader>
        <ScanHistoryList place={place} onOpened={onClose} />
        <div className="flex justify-end"><Button type="button" variant="outline" onClick={onClose}>Close</Button></div>
      </DialogContent>
    </Dialog>
  );
}
