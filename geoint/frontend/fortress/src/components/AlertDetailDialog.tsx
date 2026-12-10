/**
 * Center modal showing the full details of a single alert (opened by clicking
 * a row in the bell dropdown or the full alerts table).
 */

import { formatDate, formatDateTime } from "@app/lib/date-format";
import { aircraftPageUrl, isAircraftAlert, isMissingImageryNotice, isNightLightAlert, isOsmChangeAlert, missingNoticeTitle, missingRegionsOf, nightLightPageUrl, osmEditCount, osmPageUrl } from "../lib/alerts";
import { Download, ExternalLink } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button, Dialog, DialogContent, DialogHeader, DialogTitle } from "@geoint/ui";
import { alertExportUrl, alertReviewUrl, changeRunIdOf } from "../lib/alerts";
import { confirmLeaveReview, openReview } from "../review/loader";
import type { Alert } from "../types/alerts";

export interface AlertDetailDialogProps {
  alert: Alert | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Called when the review is opened from here, so a parent window (the full alerts list) can step aside and show the map. */
  onReviewOpened?: () => void;
}

function Field({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="text-sm font-medium">{value}</div>
    </div>
  );
}

export function AlertDetailDialog({ alert, open, onOpenChange, onReviewOpened }: AlertDetailDialogProps) {
  const { t } = useTranslation();
  if (!alert) return null;

  if (isMissingImageryNotice(alert)) {
    const regions = missingRegionsOf(alert);
    return (
      <Dialog onOpenChange={onOpenChange} open={open}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>{missingNoticeTitle(alert, formatDate(alert.after_date, "?"))}</DialogTitle>
          </DialogHeader>
          <div className="space-y-3 py-2 text-sm">
            <p>The system kept checking until the end of the day, and these regions still had no complete imagery. No change check was made for them. The next daily scan includes them again.</p>
            <ul className="max-h-64 list-disc space-y-0.5 overflow-y-auto ps-5" aria-label="Regions without imagery">
              {regions.map((name) => <li key={name}>{name}</li>)}
            </ul>
            <p className="text-xs text-muted-foreground">
              {t("alerts.emailStatus", "Email status")}: {alert.email_sent ? "Sent" : alert.email_error ? `Not sent (${alert.email_error})` : "Not sent"}
            </p>
          </div>
        </DialogContent>
      </Dialog>
    );
  }

  if (isNightLightAlert(alert)) {
    return (
      <Dialog onOpenChange={onOpenChange} open={open}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>{alert.location_name}</DialogTitle>
          </DialogHeader>
          <div className="space-y-3 py-2 text-sm">
            <p>The light seen from space over this place on {formatDate(alert.after_date, "?")} moved {osmEditCount(alert)}% away from its own recent normal. The Night lights panel shows the night on the map and the place's light history.</p>
            <p className="text-xs text-muted-foreground">
              {t("alerts.emailStatus", "Email status")}: {alert.email_sent ? "Sent" : alert.email_error ? `Not sent (${alert.email_error})` : "Not sent"}
            </p>
          </div>
          <div className="flex justify-end border-t pt-3">
            <Button asChild size="sm"><a href={nightLightPageUrl(alert.deep_link)} onClick={() => onOpenChange(false)}><ExternalLink className="me-1.5 h-4 w-4" />Open the Night lights panel</a></Button>
          </div>
        </DialogContent>
      </Dialog>
    );
  }

  if (isAircraftAlert(alert)) {
    return (
      <Dialog onOpenChange={onOpenChange} open={open}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>{alert.location_name}</DialogTitle>
          </DialogHeader>
          <div className="space-y-3 py-2 text-sm">
            <p>{osmEditCount(alert)} aircraft were counted in the satellite picture of {formatDate(alert.after_date, "?")}{alert.before_date ? `, more than in the last clear count of ${formatDate(alert.before_date, "?")}` : ""}. The Aircraft page shows each box on the map, so you can confirm it or reject a false one.</p>
            <p className="text-xs text-muted-foreground">
              {t("alerts.emailStatus", "Email status")}: {alert.email_sent ? "Sent" : alert.email_error ? `Not sent (${alert.email_error})` : "Not sent"}
            </p>
          </div>
          <div className="flex justify-end border-t pt-3">
            <Button asChild size="sm"><a href={aircraftPageUrl(alert.deep_link)} onClick={() => onOpenChange(false)}><ExternalLink className="me-1.5 h-4 w-4" />Open the Aircraft page</a></Button>
          </div>
        </DialogContent>
      </Dialog>
    );
  }

  if (isOsmChangeAlert(alert)) {
    return (
      <Dialog onOpenChange={onOpenChange} open={open}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>{alert.location_name}</DialogTitle>
          </DialogHeader>
          <div className="space-y-3 py-2 text-sm">
            <p>OpenStreetMap contributors edited this area. {osmEditCount(alert)} edit{osmEditCount(alert) === 1 ? "" : "s"} matched this rule between {formatDate(alert.before_date, "?")} and {formatDate(alert.after_date, "?")}. The OSM page lists each change with its editor, tags and a link to the object on openstreetmap.org.</p>
            <p className="text-xs text-muted-foreground">
              {t("alerts.emailStatus", "Email status")}: {alert.email_sent ? "Sent" : alert.email_error ? `Not sent (${alert.email_error})` : "Not sent"}
            </p>
          </div>
          <div className="flex justify-end border-t pt-3">
            <Button asChild size="sm"><a href={osmPageUrl(alert.deep_link)} onClick={() => onOpenChange(false)}><ExternalLink className="me-1.5 h-4 w-4" />Open the OSM page</a></Button>
          </div>
        </DialogContent>
      </Dialog>
    );
  }

  return (
    <Dialog onOpenChange={onOpenChange} open={open}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>
            {t("alerts.detailTitle", "{{region}} has found area change on {{date}}", {
              region: alert.location_name,
              date: formatDate(alert.after_date, "?"),
            })}
          </DialogTitle>
        </DialogHeader>
        <div className="grid grid-cols-2 gap-x-4 gap-y-3 py-2">
          <Field label={t("alerts.region", "Region")} value={alert.location_name} />
          <Field
            label={t("alerts.detected", "Detected at")}
            value={formatDateTime(alert.created_at)}
          />
          <Field label={t("alerts.beforeDate", "Before date")} value={formatDate(alert.before_date, "—")} />
          <Field label={t("alerts.afterDate", "After date")} value={formatDate(alert.after_date, "—")} />
          <Field
            label={t("alerts.totalArea", "Total area")}
            value={`${(alert.total_area_sq_m / 1e6).toFixed(2)} km²`}
          />
          <Field
            label={t("alerts.changedArea", "Changed area")}
            value={`${(alert.changed_area_sq_m / 1e6).toFixed(4)} km²`}
          />
          <Field
            label={t("alerts.change", "Change")}
            value={`${alert.changed_area_percent.toFixed(2)}%`}
          />
          <Field
            label={t("alerts.emailStatus", "Email status")}
            value={
              alert.email_sent
                ? t("alerts.emailSent", "Sent")
                : alert.email_error
                  ? t("alerts.emailFailed", "Failed: {{error}}", { error: alert.email_error })
                  : t("alerts.emailNotSent", "Not sent (no SMTP configured)")
            }
          />
        </div>
        <div className="flex justify-end border-t pt-3">
          {alert.deep_link ? (
            // Opens in the page that is already running, through the one viewer every result uses (no reload); the link itself still works
            // when opened from an e-mail or copied: it carries the same id.
            <Button asChild size="sm" className="me-2">
              <a href={alertReviewUrl(alert.deep_link)} onClick={(e) => {
                const id = changeRunIdOf(alert.deep_link);
                if (!id || e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;
                e.preventDefault();
                void confirmLeaveReview().then((ok) => {
                  if (!ok) return;
                  onOpenChange(false);
                  onReviewOpened?.();
                  void openReview({ kind: "run", changeRunId: id }, "alert");
                });
              }}><ExternalLink className="me-1.5 h-4 w-4" />Open before/after review</a>
            </Button>
          ) : null}
          <Button asChild size="sm" variant="outline">
            <a download href={alertExportUrl(alert.alert_id)} title={t("alerts.exportHint", "Download change data, imagery, and summary as a zip")}>
              <Download className="me-1.5 h-4 w-4" />{t("alerts.export", "Export ZIP")}
            </a>
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
