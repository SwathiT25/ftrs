import { setAutoScan } from "../lib/borders";
import { PasswordSwitch } from "./PasswordSwitch";

/** The automatic scan switch (OFF until an administrator confirms with their password). */
export function AutoScanSwitch({ enabled, onChange }: { enabled: boolean; onChange: (enabled: boolean) => void }) {
  return (
    <PasswordSwitch
      testId="auto-scan-switch"
      enabled={enabled}
      title="Automatic scanning"
      whenOn="Scans run at the saved time on their scheduled days. Changes that meet your alert rules raise an alert."
      whenOff="Nothing runs on a schedule. Scans you start by hand still work. Turning it on asks for your password."
      dialogTitle="Turn on the automatic scan"
      dialogText="Automatic scans will run using the saved schedule and alert rules. Save any schedule changes before turning this on. Enter your own password to confirm it is you."
      onEnable={(password) => setAutoScan(true, password)}
      onDisable={() => setAutoScan(false)}
      onChanged={onChange}
    />
  );
}
