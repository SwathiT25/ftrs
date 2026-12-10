/**
 * Bell-icon alerts button for the top toolbar: shows an unread-count badge,
 * a dropdown listing alerts (newest first, marked read on open), and a small
 * config dialog to set the From/To email addresses used when the backend
 * automatically emails a new alert (see backend/.../app/alerts.py).
 */

import { formatDate, formatDateTime } from "@app/lib/date-format";
import { isAircraftAlert, isMissingImageryNotice, isNightLightAlert, isOsmChangeAlert, missingNoticeTitle, osmEditCount } from "../lib/alerts";
import { useCallback, useEffect, useRef, useState } from "react";
import { useActiveWorkspace } from "@app/modules/workspace";
import { useTranslation } from "react-i18next";
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
  Input,
  Label,
  cn,
} from "@geoint/ui";
import { AlertTriangle, Bell, CheckCircle2, Clock3, Mail, Plus, Settings2, Trash2 } from "lucide-react";
import {
  fetchAlertConfig,
  fetchAlerts,
  fetchUnreadCount,
  markAlertsRead,
  updateAlertConfig,
} from "../lib/alerts";
import type { Alert } from "../types/alerts";
import { useAlertEmailConfigUi } from "../lib/permissions";
import { AlertDetailDialog } from "./AlertDetailDialog";
import { AllAlertsDialog } from "./AllAlertsDialog";
import { EmailAlertsDialog } from "./EmailAlertsDialog";

const POLL_INTERVAL_MS = 30_000;

export interface AlertsBellProps {
  buttonClassName?: string;
  buttonSize?: "default" | "sm" | "lg" | "icon" | null;
  iconClassName?: string;
}

export function AlertsBell({ buttonClassName, buttonSize = "icon", iconClassName }: AlertsBellProps) {
  const ALERT_EMAIL_UI_ENABLED = useAlertEmailConfigUi();
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [loading, setLoading] = useState(false);

  const [configOpen, setConfigOpen] = useState(false);
  const [toEmails, setToEmails] = useState<string[]>([""]);
  const [ccEmails, setCcEmails] = useState<string[]>([]);
  const [configSaving, setConfigSaving] = useState(false);
  const [configError, setConfigError] = useState<string | null>(null);

  const [selectedAlert, setSelectedAlert] = useState<Alert | null>(null);
  const [detailOpen, setDetailOpen] = useState(false);
  const [allOpen, setAllOpen] = useState(false);
  const [mailOpen, setMailOpen] = useState(false);

  const pollRef = useRef<number | null>(null);

  // each workspace has its own alerts: night light shows only its own, satellite imagery everything else
  const ws = useActiveWorkspace();
  const scope = ((ws.def?.alertKinds?.[0] ?? "not_nightlight") as "nightlight" | "not_nightlight");
  const refreshUnreadCount = useCallback(() => {
    fetchUnreadCount(scope)
      .then(setUnreadCount)
      .catch((err: { status?: number }) => {
        // Non-fatal: the badge just stays stale until the next poll. A signed-out session stops the poll.
        if (err?.status === 401 && pollRef.current !== null) {
          window.clearInterval(pollRef.current);
          pollRef.current = null;
        }
      });
  }, []);

  useEffect(() => {
    refreshUnreadCount();
    pollRef.current = window.setInterval(refreshUnreadCount, POLL_INTERVAL_MS);
    return () => {
      if (pollRef.current !== null) {
        window.clearInterval(pollRef.current);
      }
    };
  }, [refreshUnreadCount, scope]);

  const handleOpenChange = useCallback((next: boolean) => {
    setOpen(next);
    if (!next) return;
    setLoading(true);
    fetchAlerts({ limit: 8, kind: scope })
      .then((list) => {
        // Unread stays unread until it is opened (or "Mark all read" is pressed): looking at the list is not reading it.
        setAlerts(list);
        refreshUnreadCount();
      })
      .catch(() => {
        setAlerts([]);
      })
      .finally(() => setLoading(false));
  }, [refreshUnreadCount, scope]);

  const handleRowClick = useCallback((alert: Alert) => {
    setSelectedAlert(alert);
    setDetailOpen(true);
    setOpen(false);
    if (!alert.is_read) {
      // Show it as read straight away; put it back if the server could not record it.
      setAlerts((prev) => prev.map((a) => (a.alert_id === alert.alert_id ? { ...a, is_read: true } : a)));
      setUnreadCount((n) => Math.max(0, n - 1));
      markAlertsRead([alert.alert_id])
        .then(refreshUnreadCount)
        .catch(() => {
          setAlerts((prev) => prev.map((a) => (a.alert_id === alert.alert_id ? { ...a, is_read: false } : a)));
          refreshUnreadCount();
        });
    }
  }, [refreshUnreadCount, scope]);

  const markAllRead = useCallback(() => {
    setAlerts((prev) => prev.map((a) => ({ ...a, is_read: true })));
    setUnreadCount(0);
    markAlertsRead().then(refreshUnreadCount).catch(refreshUnreadCount);
  }, [refreshUnreadCount, scope]);

  const openConfig = useCallback(() => {
    setConfigError(null);
    fetchAlertConfig()
      .then((cfg) => {
        setToEmails(cfg.to_emails.length ? cfg.to_emails : [""]);
        setCcEmails(cfg.cc_emails?.length ? cfg.cc_emails : []);
      })
      .catch(() => {
        setToEmails([""]);
        setCcEmails([]);
      });
    setConfigOpen(true);
  }, []);

  const saveConfig = useCallback(() => {
    const toRecipients = toEmails.map((email) => email.trim()).filter(Boolean);
    const ccRecipients = ccEmails.map((email) => email.trim()).filter(Boolean);
    if (!toRecipients.length) {
      setConfigError(t("alerts.toRequired", "Add at least one To email address."));
      return;
    }
    const invalid = [...toRecipients, ...ccRecipients].find((email) => !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email));
    if (invalid) {
      setConfigError(t("alerts.invalidEmail", "\"{{email}}\" doesn't look like a valid email address.", { email: invalid }));
      return;
    }
    setConfigSaving(true);
    setConfigError(null);
    updateAlertConfig({
      from_email: "",
      to_emails: toRecipients,
      cc_emails: ccRecipients,
    })
      .then(() => setConfigOpen(false))
      .catch(() => setConfigError(t("alerts.saveFailed", "Failed to save alert email configuration.")))
      .finally(() => setConfigSaving(false));
  }, [ccEmails, t, toEmails]);

  const updateRecipient = (index: number, value: string) => {
    setToEmails((current) => current.map((email, itemIndex) => (itemIndex === index ? value : email)));
    setConfigError(null);
  };

  const addRecipient = () => {
    setToEmails((current) => [...current, ""]);
    setConfigError(null);
  };

  const removeRecipient = (index: number) => {
    setToEmails((current) => current.length === 1 ? [""] : current.filter((_, itemIndex) => itemIndex !== index));
    setConfigError(null);
  };

  const updateCcRecipient = (index: number, value: string) => {
    setCcEmails((current) => current.map((email, itemIndex) => (itemIndex === index ? value : email)));
    setConfigError(null);
  };

  const addCcRecipient = () => {
    setCcEmails((current) => [...current, ""]);
    setConfigError(null);
  };

  const removeCcRecipient = (index: number) => {
    setCcEmails((current) => current.filter((_, itemIndex) => itemIndex !== index));
    setConfigError(null);
  };

  return (
    <>
      <DropdownMenu onOpenChange={handleOpenChange} open={open}>
        <DropdownMenuTrigger asChild>
          <Button
            aria-label={t("toolbar.command.viewAlerts", "Alerts")}
            className={cn("relative", buttonClassName)}
            size={buttonSize ?? "icon"}
            title={t("toolbar.command.viewAlerts", "Alerts")}
            variant="ghost"
          >
            <Bell className={iconClassName ?? "h-3.5 w-3.5"} />
            {unreadCount > 0 && (
              <span className="absolute -end-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-destructive px-1 text-[10px] font-semibold leading-none text-destructive-foreground">
                {unreadCount > 99 ? "99+" : unreadCount}
              </span>
            )}
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-[min(24rem,calc(100vw-1rem))] overflow-hidden rounded-xl p-0 shadow-xl">
          <div className="flex items-start justify-between gap-3 border-b bg-muted/30 px-3 py-3">
            <div className="min-w-0">
              <div className="flex items-center gap-1.5 text-sm font-semibold">
                <Bell className="h-4 w-4 text-primary" aria-hidden="true" />
                {t("alerts.title", "Alerts")}
                {unreadCount > 0 && <span className="rounded-full bg-destructive/15 px-1.5 py-0.5 text-[11px] font-semibold leading-none text-destructive">{unreadCount > 99 ? "99+" : unreadCount}</span>}
              </div>
              <p className="mt-1 text-xs text-muted-foreground">
                {unreadCount > 0 ? t("alerts.unreadSummary", "{{count}} unread alert(s)", { count: unreadCount }) : t("alerts.allCaughtUp", "You are all caught up")}
              </p>
            </div>
            <div className="flex shrink-0 items-center gap-1">
              {unreadCount > 0 && <Button className="h-7 px-2 text-xs" onClick={markAllRead} size="sm" variant="ghost">{t("alerts.markAllRead", "Mark all read")}</Button>}
              {ALERT_EMAIL_UI_ENABLED ? <Button
              aria-label={t("alerts.configure", "Configure alert emails")}
              className="h-7 w-7"
              onClick={(event) => {
                event.preventDefault();
                openConfig();
              }}
              size="icon"
              title={t("alerts.configure", "Configure alert emails")}
              variant="ghost"
            >
              <Settings2 className="h-3.5 w-3.5" />
            </Button> : null}
          </div>
          </div>
          <div className="max-h-[22rem] overflow-y-auto p-1.5">
            {loading && (
              <div className="space-y-2 p-2" role="status" aria-label={t("alerts.loading", "Loading alerts…")}>
                {["w-4/5", "w-3/5", "w-2/3"].map((width) => <div key={width} className="rounded-lg border border-border p-3"><div className={cn("h-3 animate-pulse rounded bg-muted", width)} /><div className="mt-2 h-2 w-1/2 animate-pulse rounded bg-muted/70" /></div>)}
              </div>
            )}
            {!loading && alerts.length === 0 && (
              <div className="flex flex-col items-center gap-2 px-3 py-10 text-center">
                <span className="flex h-10 w-10 items-center justify-center rounded-full bg-emerald-500/10"><CheckCircle2 className="h-5 w-5 text-emerald-600 dark:text-emerald-400" /></span>
                <p className="text-sm font-medium">{t("alerts.empty", "No alerts yet")}</p>
                <p className="max-w-56 text-xs text-muted-foreground">{t("alerts.emptyHint", "New change alerts will appear here.")}</p>
              </div>
            )}
            {!loading &&
              alerts.map((alert) => (
                <button
                  className={cn(
                    "group flex w-full items-start gap-2 rounded-lg border border-transparent px-2.5 py-2.5 text-start transition-colors hover:border-border hover:bg-accent/50",
                    !alert.is_read && "border-primary/10 bg-primary/5",
                  )}
                  key={alert.alert_id}
                  onClick={() => handleRowClick(alert)}
                  type="button"
                >
                  <span aria-hidden="true" className={cn("mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg", alert.changed_area_percent >= 10 ? "bg-destructive/10 text-destructive" : alert.changed_area_percent >= 2 ? "bg-amber-500/10 text-amber-600 dark:text-amber-400" : "bg-primary/10 text-primary")}>
                    {alert.changed_area_percent >= 10 ? <AlertTriangle className="h-3.5 w-3.5" /> : alert.changed_area_percent >= 2 ? <Clock3 className="h-3.5 w-3.5" /> : <Bell className="h-3.5 w-3.5" />}
                  </span>
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm leading-5">
                      {isMissingImageryNotice(alert) ? (
                        <span className="font-semibold">{missingNoticeTitle(alert, formatDate(alert.after_date, "?"))}</span>
                      ) : isOsmChangeAlert(alert) || isAircraftAlert(alert) || isNightLightAlert(alert) ? (
                        <span className="font-semibold">{alert.location_name}</span>
                      ) : (
                        <>
                          <span className="font-semibold">{alert.location_name}</span>{" "}
                          {t("alerts.heading", "has found area change on {{date}}", {
                            date: formatDate(alert.after_date, "?"),
                          })}
                        </>
                      )}
                    </p>
                    <div className="mt-1 flex items-center justify-between gap-2 text-xs text-muted-foreground">
                      <span
                        className={cn(
                          "rounded px-1.5 py-0.5 font-medium leading-none",
                          alert.changed_area_percent >= 10
                            ? "bg-destructive/15 text-destructive"
                            : alert.changed_area_percent >= 2
                              ? "bg-amber-500/15 text-amber-700 dark:text-amber-400"
                              : "bg-muted text-muted-foreground",
                        )}
                      >
                        {isNightLightAlert(alert) ? `${osmEditCount(alert)}% light` : isAircraftAlert(alert) ? `${osmEditCount(alert)} aircraft` : isOsmChangeAlert(alert) ? `${osmEditCount(alert)} OSM edit${osmEditCount(alert) === 1 ? "" : "s"}` : <>{alert.changed_area_percent.toFixed(2)}% {t("alerts.change", "change")}</>}
                      </span>
                      <span className="shrink-0">{formatDateTime(alert.created_at)}</span>
                    </div>
                  </div>
                  {!alert.is_read && <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-primary" aria-label={t("alerts.unread", "Unread")} />}
                </button>
              ))}
          </div>
          <div className="flex items-center gap-1 border-t bg-muted/20 p-1.5">
            <Button
              className="flex-1"
              onClick={() => {
                setOpen(false);
                setAllOpen(true);
              }}
              size="sm"
              variant="ghost"
            >
              {t("alerts.viewAll", "View all alerts")}
            </Button>
            <Button aria-label="E-mail me alerts" onClick={() => { setOpen(false); setMailOpen(true); }} size="sm" title="Get these alerts in your own e-mail" variant="ghost"><Mail className="h-4 w-4" /></Button>
          </div>
        </DropdownMenuContent>
      </DropdownMenu>

      <AlertDetailDialog alert={selectedAlert} onOpenChange={setDetailOpen} open={detailOpen} />
      <EmailAlertsDialog open={mailOpen} onOpenChange={setMailOpen} />
      <AllAlertsDialog onAlertsMarkedRead={refreshUnreadCount} onOpenChange={setAllOpen} open={allOpen} />

      {ALERT_EMAIL_UI_ENABLED ? <Dialog onOpenChange={setConfigOpen} open={configOpen}>
        <DialogContent className="w-[min(92vw,560px)] max-w-none">
          <DialogHeader>
            <DialogTitle>{t("alerts.configTitle", "Alert Email Configuration")}</DialogTitle>
            <DialogDescription>
              {t(
                "alerts.configDescription",
                "Alerts are sent automatically whenever a new change is detected with a non-zero changed area.",
              )}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 py-2">
            <div className="space-y-1.5">
              <Label>{t("alerts.toEmails", "To email address(es)")}</Label>
              <div className="space-y-2">
                {toEmails.map((email, index) => (
                  <div className="flex items-center gap-2" key={`alert-recipient-${index}`}>
                    <Input
                      aria-label={`Alert recipient ${index + 1}`}
                      id={`alert-to-email-${index}`}
                      onChange={(event) => updateRecipient(index, event.target.value)}
                      placeholder="a@example.com"
                      type="email"
                      value={email}
                    />
                    <Button
                      aria-label={`Remove alert recipient ${index + 1}`}
                      className="shrink-0"
                      onClick={() => removeRecipient(index)}
                      size="icon"
                      type="button"
                      variant="ghost"
                    >
                      <Trash2 className="h-4 w-4" />
                    </Button>
                  </div>
                ))}
              </div>
              <div className="flex items-center justify-between gap-3">
                <p className="text-xs text-muted-foreground">
                  {t("alerts.toEmailsHint", "Add each recipient separately.")}
                </p>
                <Button onClick={addRecipient} size="sm" type="button" variant="outline">
                  <Plus className="me-1.5 h-3.5 w-3.5" />
                  {t("alerts.addRecipient", "Add recipient")}
                </Button>
              </div>
            </div>
            <div className="space-y-1.5 border-t pt-3">
              <Label>{t("alerts.ccEmails", "Cc email address(es)")}</Label>
              {ccEmails.length > 0 && (
                <div className="space-y-2">
                  {ccEmails.map((email, index) => (
                    <div className="flex items-center gap-2" key={`alert-cc-${index}`}>
                      <Input
                        aria-label={`Alert Cc recipient ${index + 1}`}
                        id={`alert-cc-email-${index}`}
                        onChange={(event) => updateCcRecipient(index, event.target.value)}
                        placeholder="reviewer@example.com"
                        type="email"
                        value={email}
                      />
                      <Button
                        aria-label={`Remove alert Cc recipient ${index + 1}`}
                        className="shrink-0"
                        onClick={() => removeCcRecipient(index)}
                        size="icon"
                        type="button"
                        variant="ghost"
                      >
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                  ))}
                </div>
              )}
              <div className="flex items-center justify-between gap-3">
                <p className="text-xs text-muted-foreground">
                  {t("alerts.ccEmailsHint", "Cc recipients receive a copy of every alert email.")}
                </p>
                <Button onClick={addCcRecipient} size="sm" type="button" variant="outline">
                  <Plus className="me-1.5 h-3.5 w-3.5" />
                  {t("alerts.addCc", "Add Cc")}
                </Button>
              </div>
            </div>
            {configError && <p className="text-xs text-destructive">{configError}</p>}
          </div>
          <div className="flex justify-end gap-2 border-t px-6 py-4 -mx-6 -mb-6">
            <Button onClick={() => setConfigOpen(false)} variant="ghost">
              {t("common.cancel", "Cancel")}
            </Button>
            <Button disabled={configSaving} onClick={saveConfig}>
              {t("common.save", "Save")}
            </Button>
          </div>
        </DialogContent>
      </Dialog> : null}
    </>
  );
}
