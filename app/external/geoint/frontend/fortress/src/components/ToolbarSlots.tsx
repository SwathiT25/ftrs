import type { ToolbarRightProps } from "@app/modules/types";
import { useOptionalSession } from "@app/access/SessionContext";
import { AlertsBell } from "./AlertsBell";
import { FortressScanIndicator } from "./FortressScanIndicator";

/** Legacy build-time switch for the scan UI (used only when there is no access control; default hidden). */
const DAILY_SCAN_UI_ENABLED = import.meta.env.VITE_FORTRESS_DAILY_SCAN_UI_ENABLED === "true";

/**
 * Scan progress indicator (placed before the built-in Settings button): administrators only.
 * With access control active this follows the signed-in account's scan permissions (only the administrator roles hold
 * them); without access control the legacy build flag applies and the default is hidden.
 */
export function BeforeSettings(props: ToolbarRightProps) {
  const session = useOptionalSession();
  const showScan = session ? session.can("geoint.scan.view") : DAILY_SCAN_UI_ENABLED;
  return (
    <>
      {props.fortressVisible && showScan ? <FortressScanIndicator /> : null}
    </>
  );
}

/** The alerts bell (placed after the built-in Settings button). */
export function AfterSettings(props: ToolbarRightProps) {
  const session = useOptionalSession();
  if (session && !session.can("geoint.alerts.view")) return null;
  return <AlertsBell buttonClassName={props.buttonClassName} buttonSize={props.buttonSize} iconClassName={props.iconClassName} />;
}
