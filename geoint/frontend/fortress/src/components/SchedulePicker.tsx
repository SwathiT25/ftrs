import { useId } from "react";

export type ScheduleValue = { frequency: "daily" | "weekly" | "monthly"; weekdays: number[]; monthday: number };

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const ALL = [0, 1, 2, 3, 4, 5, 6];
const CHOICES = [["daily", "Daily"], ["weekly", "Weekly"], ["monthly", "Monthly"]] as const;
const input = "peer absolute inset-0 z-10 m-0 h-full w-full cursor-pointer opacity-0 disabled:cursor-not-allowed";
const choice = "flex min-h-10 items-center justify-center rounded-md px-3 text-sm font-medium text-muted-foreground transition-colors peer-checked:bg-background peer-checked:text-foreground peer-checked:shadow-sm peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-ring peer-disabled:opacity-50";

export const scheduleOf = (o: { frequency?: string; weekdays?: number[]; monthday?: number }): ScheduleValue => ({
  frequency: o.frequency === "weekly" || o.frequency === "monthly" ? o.frequency : "daily",
  weekdays: o.weekdays ?? ALL,
  monthday: o.monthday ?? 1,
});

/** Compact, keyboard-accessible schedule controls shared by places and operations. */
export function SchedulePicker({ value, onChange, disabled }: { value: ScheduleValue; onChange: (next: ScheduleValue) => void; disabled?: boolean }) {
  const id = useId();
  const summary = value.frequency === "daily" ? "Every day"
    : value.frequency === "weekly" ? (value.weekdays.length ? `Every week on ${DAYS.filter((_, i) => value.weekdays.includes(i)).join(", ")}` : "Choose at least one weekday")
    : value.monthday === -1 ? "On the last day of every month"
    : `On day ${value.monthday} of every month${value.monthday > 28 ? ", or the last available day" : ""}`;

  return (
    <fieldset className="min-w-0 space-y-4" disabled={disabled} data-testid="schedule-picker">
      <legend className="mb-2 text-sm font-medium">Scan frequency</legend>
      <div className="grid w-full max-w-sm grid-cols-3 gap-1 rounded-lg border bg-muted/40 p-1">
        {CHOICES.map(([frequency, label]) => (
          <label key={frequency} className="relative min-w-0 cursor-pointer">
            <input className={input} type="radio" name={`${id}-frequency`} value={frequency} checked={value.frequency === frequency}
              onChange={() => onChange({ ...value, frequency, weekdays: frequency === "weekly" && value.frequency !== "weekly" && value.weekdays.length === 7 ? [0] : value.weekdays })} />
            <span className={choice}>{label}</span>
          </label>
        ))}
      </div>

      {value.frequency === "weekly" && (
        <fieldset className="min-w-0 space-y-2">
          <legend className="mb-2 text-sm font-medium">Scan on</legend>
          <div className="grid max-w-sm grid-cols-7 gap-1">
            {DAYS.map((day, i) => (
              <label key={day} className="relative min-w-0 cursor-pointer">
                <input type="checkbox" className={input} aria-label={day} checked={value.weekdays.includes(i)}
                  onChange={(e) => onChange({ ...value, weekdays: e.target.checked ? [...value.weekdays, i].sort((a, b) => a - b) : value.weekdays.filter((d) => d !== i) })} />
                <span className="flex min-h-10 items-center justify-center rounded-md border text-xs font-medium text-muted-foreground transition-colors peer-checked:border-primary/50 peer-checked:bg-primary/10 peer-checked:text-primary peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-ring peer-disabled:opacity-50">{day.slice(0, 3)}</span>
              </label>
            ))}
          </div>
          <p className="text-xs leading-relaxed text-muted-foreground">Choose one or more weekdays.</p>
        </fieldset>
      )}

      {value.frequency === "monthly" && (
        <div className="max-w-sm space-y-2">
          <label htmlFor={`${id}-monthday`} className="block text-sm font-medium">Day of the month</label>
          <select id={`${id}-monthday`} className="h-10 w-full min-w-0 rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50" value={value.monthday} aria-describedby={`${id}-month-hint`} onChange={(e) => onChange({ ...value, monthday: Number(e.target.value) })}>
            {Array.from({ length: 31 }, (_, i) => i + 1).map((day) => <option key={day} value={day}>Day {day}</option>)}
            <option value={-1}>Last day of the month</option>
          </select>
          <p id={`${id}-month-hint`} className="text-xs leading-relaxed text-muted-foreground">{value.monthday === -1 ? "Follows the length of each month automatically." : value.monthday > 28 ? "In shorter months, the scan runs on the last available day." : "Runs once each calendar month."}</p>
        </div>
      )}
      <p className={`max-w-sm text-xs leading-relaxed ${value.frequency === "weekly" && !value.weekdays.length ? "text-destructive" : "text-muted-foreground"}`} role="status" aria-live="polite"><span className="font-medium text-foreground">Repeats: </span>{summary}.</p>
    </fieldset>
  );
}
