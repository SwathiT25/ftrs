/**
 * Full alerts page: filterable, paginated table view (opened via "View all
 * alerts" at the bottom of the bell dropdown).
 */

import { useActiveWorkspace } from "@app/modules/workspace";
import { formatDate, formatDateTime } from "@app/lib/date-format";
import { askConfirm } from "@app/lib/confirm-ask";
import { isAircraftAlert, isMissingImageryNotice, isNightLightAlert, isNoticeAlert, isOsmChangeAlert, missingNoticeTitle, osmEditCount } from "../lib/alerts";
import { DateInput } from "./DateInput";
import { CheckCircle2, Download, Mail, SlidersHorizontal, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  Input,
  Label,
  Select,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  cn,
} from "@geoint/ui";
import {
  alertExportUrl,
  fetchAlertLocations,
  fetchAlerts,
  fetchAlertsCount,
  markAlertsRead,
  sendAlertsEmail,
} from "../lib/alerts";
import type { Alert, AlertLocation, AlertsFilter } from "../types/alerts";
import { useCanSendAlertEmail } from "../lib/permissions";
import { AlertDetailDialog } from "./AlertDetailDialog";

const PAGE_SIZE = 25;

export interface AllAlertsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onAlertsMarkedRead?: () => void;
}

export function AllAlertsDialog({ open, onOpenChange, onAlertsMarkedRead }: AllAlertsDialogProps) {
  const ws = useActiveWorkspace();
  const nightScope = ws.def?.alertKinds?.[0] === "nightlight";                 // night light: only its own alerts, the type filter is locked
  const { t } = useTranslation();
  const canSendEmail = useCanSendAlertEmail();
  const [locations, setLocations] = useState<AlertLocation[]>([]);
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [totalCount, setTotalCount] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const [page, setPage] = useState(0);

  const [locationId, setLocationId] = useState<string>("all");
  const [kind, setKind] = useState<"all" | "border" | "places" | "osm" | "aircraft" | "nightlight">("all");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [minPercent, setMinPercent] = useState("");
  const [unreadOnly, setUnreadOnly] = useState(false);

  const [selectedAlert, setSelectedAlert] = useState<Alert | null>(null);
  const [detailOpen, setDetailOpen] = useState(false);

  const [emailSending, setEmailSending] = useState(false);
  const [emailMessage, setEmailMessage] = useState<{ type: "success" | "error"; text: string } | null>(
    null,
  );
  const [selectedIds, setSelectedIds] = useState<Set<number>>(() => new Set());

  const filter: AlertsFilter = useMemo(
    () => ({
      location_id: locationId !== "all" ? Number(locationId) : undefined,
      kind: nightScope ? "nightlight" : kind !== "all" ? kind : "not_nightlight",
      start_date: startDate || undefined,
      end_date: endDate || undefined,
      min_percent: minPercent !== "" ? Number(minPercent) : undefined,
      unread_only: unreadOnly || undefined,
      limit: PAGE_SIZE,
      offset: page * PAGE_SIZE,
    }),
    [locationId, kind, nightScope, startDate, endDate, minPercent, unreadOnly, page],
  );

  const load = useCallback(() => {
    setLoading(true);
    Promise.all([fetchAlerts(filter), fetchAlertsCount(filter)])
      .then(([list, count]) => {
        setAlerts(list);
        setTotalCount(count);
        setLoadFailed(false);
      })
      .catch(() => {
        setAlerts([]);
        setTotalCount(0);
        setLoadFailed(true);                      // say so, instead of showing "No alerts yet"
      })
      .finally(() => setLoading(false));
  }, [filter]);

  useEffect(() => {
    if (!open) return;
    fetchAlertLocations()
      .then(setLocations)
      .catch(() => setLocations([]));
  }, [open]);

  useEffect(() => {
    if (open) load();
  }, [open, load]);

  useEffect(() => {
    if (!open) setEmailMessage(null);
  }, [open]);

  // The success toast dismisses itself; an error stays until the next send
  // attempt (or the dialog closes) so it isn't missed.
  useEffect(() => {
    if (emailMessage?.type !== "success") return;
    const timer = window.setTimeout(() => setEmailMessage(null), 5000);
    return () => window.clearTimeout(timer);
  }, [emailMessage]);

  // Selection is page/filter-scoped: once the visible rows change, stale ids
  // pointing at rows that are no longer on screen would silently narrow a
  // later "select all" or leave the checkbox in an inconsistent state.
  useEffect(() => {
    setSelectedIds(new Set());
  }, [filter]);

  const toggleSelected = useCallback((alertId: number, checked: boolean) => {
    setSelectedIds((current) => {
      const next = new Set(current);
      if (checked) next.add(alertId);
      else next.delete(alertId);
      return next;
    });
  }, []);

  const allOnPageSelected = alerts.length > 0 && alerts.every((a) => selectedIds.has(a.alert_id));

  const toggleSelectAll = useCallback(
    (checked: boolean) => {
      setSelectedIds(checked ? new Set(alerts.map((a) => a.alert_id)) : new Set());
    },
    [alerts],
  );

  const resetFilters = useCallback(() => {
    setLocationId("all");
    setKind("all");
    setStartDate("");
    setEndDate("");
    setMinPercent("");
    setUnreadOnly(false);
    setPage(0);
  }, []);

  const handleSendEmail = useCallback(async () => {
    const hasSelection = selectedIds.size > 0;
    const howMany = hasSelection ? selectedIds.size : totalCount;
    // Nothing selected means every alert that matches the filters: say how many before sending, it goes to the configured recipients.
    if (!(await askConfirm({ title: "Email these alerts?", message: `Email ${howMany} alert${howMany === 1 ? "" : "s"} to the alert recipients?`, confirmLabel: "Send e-mail" }))) return;
    setEmailSending(true);
    setEmailMessage(null);
    sendAlertsEmail(
      hasSelection
        ? { alert_ids: [...selectedIds] }
        : {
            location_id: filter.location_id,
            kind: filter.kind,
            start_date: filter.start_date,
            end_date: filter.end_date,
            min_percent: filter.min_percent,
            unread_only: filter.unread_only,
          },
    )
      .then((result) => {
        setEmailMessage({
          type: "success",
          text: t(
            "alerts.digestSent",
            "Email sent to {{count}} recipient(s) with {{alerts}} alert(s).",
            { count: result.sent_to.length, alerts: result.alert_count },
          ),
        });
        if (hasSelection) setSelectedIds(new Set());
      })
      .catch((err: unknown) => {
        setEmailMessage({
          type: "error",
          text: err instanceof Error ? err.message : t("alerts.digestFailed", "Failed to send email."),
        });
      })
      .finally(() => setEmailSending(false));
  }, [filter, selectedIds, t, totalCount]);

  const handleRowClick = useCallback(
    (alert: Alert) => {
      setSelectedAlert(alert);
      setDetailOpen(true);
      if (!alert.is_read) {
        markAlertsRead([alert.alert_id])
          .then(() => {
            setAlerts((prev) =>
              prev.map((a) => (a.alert_id === alert.alert_id ? { ...a, is_read: true } : a)),
            );
            onAlertsMarkedRead?.();
          })
          .catch(() => {
            // Non-fatal: the row just stays "unread" until the next refresh.
          });
      }
    },
    [onAlertsMarkedRead],
  );

  const pageCount = Math.max(1, Math.ceil(totalCount / PAGE_SIZE));
  const activeFilterCount = [
    locationId !== "all",
    startDate !== "",
    endDate !== "",
    minPercent !== "",
    unreadOnly,
  ].filter(Boolean).length;

  return (
    <>
      <Dialog onOpenChange={onOpenChange} open={open}>
        <DialogContent
          bodyClassName="relative flex min-h-0 flex-1 flex-col gap-4 p-4 sm:p-6"
          className="h-[85vh] w-[calc(100vw-2rem)] max-w-6xl"
        >
          <DialogHeader className="border-b pb-3">
            <DialogTitle className="text-lg">{t("alerts.allTitle", "All Alerts")}</DialogTitle>
            <DialogDescription>
              {t("alerts.allDescription", "Review, filter, and export detected change alerts.")}
            </DialogDescription>
          </DialogHeader>

          {emailMessage && (
            <div
              className={cn(
                "absolute end-4 top-4 z-20 flex max-w-sm items-start gap-2 rounded-md border p-3 text-sm shadow-lg",
                emailMessage.type === "success"
                  ? "border-emerald-600/30 bg-emerald-50 text-emerald-900 dark:bg-emerald-950 dark:text-emerald-200"
                  : "border-destructive/30 bg-destructive/10 text-destructive",
              )}
              role="status"
            >
              {emailMessage.type === "success" ? (
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
              ) : (
                <Mail className="mt-0.5 h-4 w-4 shrink-0" />
              )}
              <span className="flex-1">{emailMessage.text}</span>
              <button
                aria-label={t("common.dismiss", "Dismiss")}
                className="shrink-0 opacity-70 hover:opacity-100"
                onClick={() => setEmailMessage(null)}
                type="button"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          )}

          <div className="rounded-xl border border-border bg-muted/20 p-2.5 shadow-sm">
            <div className="flex flex-wrap items-end gap-2">
              <div className="flex min-h-9 shrink-0 items-center gap-2 px-1">
                <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-primary/10 text-primary">
                  <SlidersHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
                </span>
                <span className="text-xs font-semibold">{t("alerts.filterHeading", "Filters")}</span>
                {activeFilterCount > 0 && <span className="rounded-full bg-primary/15 px-1.5 py-0.5 text-[10px] font-semibold text-primary">{activeFilterCount}</span>}
              </div>
              <div className="grid min-w-0 flex-1 gap-2 sm:grid-cols-2 lg:grid-cols-[minmax(8rem,1fr)_minmax(9rem,1.2fr)_repeat(3,minmax(8.5rem,1fr))]">
                <div className="min-w-0 space-y-0.5">
                  <Label className="text-[10px]" htmlFor="alerts-filter-kind">{t("alerts.kind", "Scan type")}</Label>
                  <Select id="alerts-filter-kind" disabled={nightScope} value={nightScope ? "nightlight" : kind} onChange={(event) => { setKind(event.target.value as "all" | "border" | "places" | "osm" | "aircraft" | "nightlight"); setPage(0); }}>
                    <option value="all">{t("alerts.kindAll", "All alerts")}</option>
                    <option value="places">{t("alerts.kindPlaces", "Monitored places")}</option>
                    <option value="border">{t("alerts.kindBorder", "Border scans")}</option>
                    <option value="osm">{t("alerts.kindOsm", "OpenStreetMap changes")}</option>
                    <option value="aircraft">{t("alerts.kindAircraft", "Aircraft counts")}</option>
                    {nightScope && <option value="nightlight">{t("alerts.kindNightLight", "Night light")}</option>}
                  </Select>
                </div>
                <div className="min-w-0 space-y-0.5">
                  <Label className="text-[10px]" htmlFor="alerts-filter-region">{t("alerts.region", "Region")}</Label>
                <Select
                  id="alerts-filter-region"
                  onChange={(event) => {
                    setLocationId(event.target.value);
                    setPage(0);
                  }}
                  value={locationId}
                >
                  <option value="all">{t("alerts.allRegions", "All regions")}</option>
                  {locations.map((loc) => (
                    <option key={loc.location_id} value={loc.location_id}>
                      {loc.location_name}
                    </option>
                  ))}
                </Select>
                </div>
                <div className="min-w-0 space-y-0.5">
                <Label className="text-[10px]" htmlFor="alerts-filter-start">{t("alerts.fromDate", "From")}</Label>
                <DateInput
                  id="alerts-filter-start"
                  onChange={(iso) => {
                    setStartDate(iso);
                    setPage(0);
                  }}
                  max={endDate || undefined}
                  value={startDate}
                />
                </div>
                <div className="min-w-0 space-y-0.5">
                <Label className="text-[10px]" htmlFor="alerts-filter-end">{t("alerts.toDate", "To")}</Label>
                <DateInput
                  id="alerts-filter-end"
                  onChange={(iso) => {
                    setEndDate(iso);
                    setPage(0);
                  }}
                  min={startDate || undefined}
                  value={endDate}
                />
                </div>
                <div className="min-w-0 space-y-0.5">
                <Label className="text-[10px]" htmlFor="alerts-filter-percent">{t("alerts.minChange", "Min change")}</Label>
                <Input
                  id="alerts-filter-percent"
                  min={0}
                  onChange={(event) => {
                    setMinPercent(event.target.value);
                    setPage(0);
                  }}
                  placeholder="0"
                  step="0.01"
                  type="number"
                  value={minPercent}
                />
                </div>
              </div>
              <label className="flex min-h-9 shrink-0 items-center gap-2 px-1 text-xs">
                <input
                  checked={unreadOnly}
                  onChange={(event) => {
                    setUnreadOnly(event.target.checked);
                    setPage(0);
                  }}
                  type="checkbox"
                />
                {t("alerts.unreadOnly", "Unread only")}
              </label>
              <div className="flex shrink-0 items-center gap-1">
                {selectedIds.size > 0 && <span className="me-1 text-[10px] text-muted-foreground">{selectedIds.size} selected</span>}
                {canSendEmail ? <Button
                  aria-label={emailSending ? t("alerts.sending", "Sending…") : t("alerts.sendEmail", "Email")}
                  className="h-9 px-2.5"
                  disabled={emailSending || (selectedIds.size === 0 && totalCount === 0)}
                  onClick={handleSendEmail}
                  size="sm"
                  title={
                    selectedIds.size > 0
                      ? t("alerts.sendEmailSelectedHint", "Email the checked alerts to the configured recipients")
                      : t(
                          "alerts.sendEmailHint",
                          "Email a digest of the alerts matching the filters above to the configured recipients",
                        )
                  }
                  variant="outline"
                >
                  <Mail className="h-3.5 w-3.5" />
                  <span className="hidden sm:inline">{emailSending
                    ? t("alerts.sending", "Sending…")
                    : selectedIds.size > 0
                      ? t("alerts.sendEmailSelected", "Email selected ({{count}})", { count: selectedIds.size })
                      : t("alerts.sendEmail", "Email")}</span>
                </Button> : null}
                <Button className="h-9 px-2.5" onClick={resetFilters} size="sm" variant="ghost">
                  {t("alerts.resetFilters", "Reset")}
                </Button>
              </div>
            </div>
          </div>

          {/* overflow-x-hidden: the shared Table component's own wrapper div is
              overflow-auto (both axes) by default -- table-fixed with column
              widths summing to exactly 100% keeps the table itself from ever
              growing past its container, so this only needs to suppress a
              stray horizontal scrollbar, never a real one. */}
          <div className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden rounded-xl border border-border bg-card shadow-sm">
            <Table className="w-full table-fixed">
              <TableHeader className="sticky top-0 z-10 bg-card/95 backdrop-blur">
                <TableRow>
                  <TableHead className="w-[4%]">
                    <input
                      aria-label={t("alerts.selectAll", "Select all")}
                      checked={allOnPageSelected}
                      onChange={(event) => toggleSelectAll(event.target.checked)}
                      type="checkbox"
                    />
                  </TableHead>
                  <TableHead className="w-[18%]">{t("alerts.region", "Region")}</TableHead>
                  <TableHead className="w-[16%]">{t("alerts.period", "Period")}</TableHead>
                  <TableHead className="w-[16%] text-end">{t("alerts.area", "Area (total / changed)")}</TableHead>
                  <TableHead className="w-[8%] text-end">{t("alerts.change", "Change")}</TableHead>
                  <TableHead className="w-[16%]">{t("alerts.detected", "Detected at")}</TableHead>
                  <TableHead className="w-[10%]">{t("common.status", "Status")}</TableHead>
                  <TableHead className="w-[12%]">{t("alerts.export", "Export")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {!loading && alerts.length === 0 && (
                  <TableRow>
                    <TableCell className="py-8 text-center text-muted-foreground" colSpan={8}>
                      {loadFailed ? "The alerts could not be loaded. Check the connection and try again."
                        : startDate && endDate && startDate > endDate ? "The From date is after the To date."
                          : t("alerts.empty", "No alerts yet")}
                    </TableCell>
                  </TableRow>
                )}
                {alerts.map((alert) => (
                  <TableRow
                    className={cn(
                      "group cursor-pointer transition-colors hover:bg-accent/40",
                      !alert.is_read && "bg-primary/[0.025]",
                    )}
                    key={alert.alert_id}
                    onClick={() => handleRowClick(alert)}
                  >
                    <TableCell onClick={(event) => event.stopPropagation()}>
                      <input
                        aria-label={t("alerts.selectRow", "Select this alert")}
                        checked={selectedIds.has(alert.alert_id)}
                        onChange={(event) => toggleSelected(alert.alert_id, event.target.checked)}
                        type="checkbox"
                      />
                    </TableCell>
                    <TableCell className="truncate font-medium" title={alert.location_name}>
                      <span className="inline-flex max-w-full items-center gap-2">
                        {!alert.is_read && <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-primary" aria-hidden="true" />}
                        <span className="truncate">{isMissingImageryNotice(alert) ? missingNoticeTitle(alert, formatDate(alert.after_date, "?")) : alert.location_name}</span>
                      </span>
                    </TableCell>
                    <TableCell className="truncate text-xs text-muted-foreground">
                      {isMissingImageryNotice(alert) ? formatDate(alert.after_date, "—") : formatDate(alert.before_date, "—") + " → " + formatDate(alert.after_date, "—")}
                    </TableCell>
                    <TableCell className="text-end text-xs tabular-nums">
                      {isNoticeAlert(alert) ? "—" : <>{(alert.total_area_sq_m / 1e6).toFixed(2)} /{" "}{(alert.changed_area_sq_m / 1e6).toFixed(4)} km²</>}
                    </TableCell>
                    <TableCell className="text-end tabular-nums">
                      <span className={cn(
                        "font-semibold",
                        alert.changed_area_percent >= 10
                          ? "text-destructive"
                          : alert.changed_area_percent >= 2
                            ? "text-amber-600 dark:text-amber-400"
                            : "text-primary",
                      )}>
                        {isMissingImageryNotice(alert) ? "—" : isNightLightAlert(alert) ? `${osmEditCount(alert)}%` : isAircraftAlert(alert) ? `${osmEditCount(alert)} aircraft` : isOsmChangeAlert(alert) ? `${osmEditCount(alert)} edits` : `${alert.changed_area_percent.toFixed(2)}%`}
                      </span>
                    </TableCell>
                    <TableCell className="truncate text-xs text-muted-foreground">
                      {formatDateTime(alert.created_at)}
                    </TableCell>
                    <TableCell>
                      <span
                        className={cn(
                          "inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11px] font-medium",
                          alert.is_read ? "bg-muted text-muted-foreground" : "bg-primary/15 text-primary",
                        )}
                      >
                        <span className={cn("h-1.5 w-1.5 rounded-full", alert.is_read ? "bg-muted-foreground/50" : "bg-primary")} aria-hidden="true" />
                        {alert.is_read ? t("alerts.read", "Read") : t("alerts.unread", "Unread")}
                      </span>
                    </TableCell>
                    <TableCell>
                      {isNoticeAlert(alert) ? null : <a
                        className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-xs text-muted-foreground hover:bg-accent hover:text-foreground"
                        download
                        href={alertExportUrl(alert.alert_id)}
                        onClick={(event) => event.stopPropagation()}
                        title={t("alerts.exportHint", "Download change data, imagery, and summary as a zip")}
                      >
                        <Download className="h-3.5 w-3.5" />
                        {t("alerts.export", "Export")}
                      </a>}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card px-3 py-2 text-sm text-muted-foreground">
            <span>
              {t("alerts.paginationSummary", "Showing {{from}}–{{to}} of {{total}}", {
                from: totalCount === 0 ? 0 : page * PAGE_SIZE + 1,
                to: Math.min(totalCount, page * PAGE_SIZE + alerts.length),
                total: totalCount,
              })}
            </span>
            <div className="flex items-center gap-2">
              <Button
                disabled={page <= 0}
                onClick={() => setPage((p) => Math.max(0, p - 1))}
                size="sm"
                variant="outline"
              >
                {t("common.previous", "Previous")}
              </Button>
              <span>
                {t("alerts.pageOf", "Page {{page}} of {{pageCount}}", { page: page + 1, pageCount })}
              </span>
              <Button
                disabled={page + 1 >= pageCount}
                onClick={() => setPage((p) => p + 1)}
                size="sm"
                variant="outline"
              >
                {t("common.next", "Next")}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      <AlertDetailDialog alert={selectedAlert} onOpenChange={setDetailOpen} onReviewOpened={() => onOpenChange(false)} open={detailOpen} />
    </>
  );
}
