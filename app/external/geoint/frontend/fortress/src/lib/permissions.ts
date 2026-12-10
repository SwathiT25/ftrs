import { useOptionalSession } from "@app/access/SessionContext";

/** Legacy build-time switch for the alert-email configuration UI (kept for deployments without access control). */
const LEGACY_ALERT_EMAIL_UI = import.meta.env.VITE_FORTRESS_ALERT_EMAIL_UI_ENABLED === "true";

/** Alert email configuration UI: permission-driven when there is a session, the legacy flag otherwise. */
export function useAlertEmailConfigUi(): boolean {
  const session = useOptionalSession();
  return session ? session.can("geoint.alerts.config") && session.can("geoint.alerts.email") : LEGACY_ALERT_EMAIL_UI;
}

/** May the user email alert digests? (Without access control the button has always been shown.) */
export function useCanSendAlertEmail(): boolean {
  const session = useOptionalSession();
  return session ? session.can("geoint.alerts.email") : true;
}
