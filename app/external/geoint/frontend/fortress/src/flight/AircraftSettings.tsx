import { useEffect, useState } from "react";
import { Button, Input } from "@geoint/ui";
import { ErrorNote, Field, useAction, useNotice } from "@app/admin/ui";
import { SETTING_LABELS, parseSetting, saveSettings, type FlightSettings } from "./flight";

const NUMBER_KEYS: (keyof FlightSettings)[] = ["min_confidence", "alert_increase", "alert_min_count", "min_visible_percent", "alert_recent_days"];
const HINTS: Partial<Record<keyof FlightSettings, string>> = {
  min_confidence: "0.05 to 0.99. Detections below this are not stored.", alert_increase: "0 switches this rule off. The first count of a place is only a baseline, never an alert.",
  alert_min_count: "0 switches this rule off.", min_visible_percent: "A cloudy picture is not used as the earlier count to compare with.", alert_recent_days: "A count of an older picture is history, not an alert.",
};

/** The tunable settings. Everyone can read them; only an administrator can change them (the server enforces that). */
export function AircraftSettings({ settings, canEdit, onSaved }: { settings: FlightSettings; canEdit: boolean; onSaved: () => void }) {
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [flags, setFlags] = useState({ enabled: settings.enabled, alert_enabled: settings.alert_enabled });
  const act = useAction();
  const notice = useNotice();
  useEffect(() => { setDraft(Object.fromEntries(NUMBER_KEYS.map((k) => [k, String(settings[k])]))); setFlags({ enabled: settings.enabled, alert_enabled: settings.alert_enabled }); }, [settings]);
  const parsed = Object.fromEntries(NUMBER_KEYS.map((k) => [k, parseSetting(k, draft[k] ?? "")]));
  const bad = NUMBER_KEYS.filter((k) => parsed[k] === null);
  const save = async () => {
    const patch = { ...flags, ...Object.fromEntries(NUMBER_KEYS.map((k) => [k, parsed[k] as number])) };
    const r = await act.run(() => saveSettings(patch));
    if (r.ok) { notice.show("Settings saved."); onSaved(); }
  };
  return (
    <div className="space-y-4" role="tabpanel" aria-label="Aircraft settings">
      {notice.node}
      <ErrorNote error={act.error} />
      <div className="space-y-2">
        {(["enabled", "alert_enabled"] as const).map((k) => (
          <label key={k} className="flex items-center gap-2 text-sm"><input type="checkbox" className="h-4 w-4 accent-[hsl(var(--primary))]" checked={flags[k]} disabled={!canEdit} onChange={(e) => setFlags({ ...flags, [k]: e.target.checked })} />{SETTING_LABELS[k]}</label>
        ))}
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        {NUMBER_KEYS.map((k) => (
          <Field key={k} label={SETTING_LABELS[k]} hint={HINTS[k]} error={bad.includes(k) ? "Enter a number." : undefined}>{(id) => <Input id={id} inputMode="decimal" value={draft[k] ?? ""} disabled={!canEdit} onChange={(e) => setDraft({ ...draft, [k]: e.target.value })} />}</Field>
        ))}
      </div>
      {canEdit ? <Button onClick={() => void save()} disabled={act.busy || bad.length > 0}>Save settings</Button> : <p className="text-sm text-muted-foreground">Only an administrator can change these.</p>}
    </div>
  );
}
