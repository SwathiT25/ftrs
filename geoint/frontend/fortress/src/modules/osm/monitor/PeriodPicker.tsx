import { DateInput } from "../../../components/DateInput";
import { isCustomPeriod, isoDay, periodProblem, type Period } from "./logic";

const QUICK_PRESETS: [number, string][] = [[1, "24h"], [7, "7d"], [30, "30d"], [90, "90d"], [0, "All"]];

/** Segmented time range selector with presets (24h .. All) and Custom From/To DateInput pickers. */
export default function PeriodPicker({ value, onChange }: { value: Period; onChange: (p: Period) => void }) {
  const custom = isCustomPeriod(value);
  const today = isoDay(new Date());
  const problem = periodProblem(value);
  const pickPreset = (days: number) => onChange({ days, from: "", to: "" });
  const pickCustom = () => {
    const week = new Date(Date.now() - 7 * 86_400_000);
    onChange({ days: 0, from: value.from || isoDay(week), to: value.to || today });
  };
  return (
    <div className="space-y-2">
      <div role="radiogroup" aria-label="Time range" className="inline-flex w-full rounded-lg border border-input bg-muted/50 p-0.5 text-xs">
        {QUICK_PRESETS.map(([n, label]) => {
          const active = !custom && value.days === n;
          return (
            <button
              key={n}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => pickPreset(n)}
              className={`flex-1 rounded-md px-1.5 py-1 font-medium transition-colors ${active ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground"}`}
            >
              {label}
            </button>
          );
        })}
        <button
          type="button"
          role="radio"
          aria-checked={custom}
          onClick={pickCustom}
          className={`flex-1 rounded-md px-2 py-1 font-medium transition-colors ${custom ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground"}`}
        >
          Custom
        </button>
      </div>
      {custom && (
        <div className="grid grid-cols-2 gap-2">
          <div className="flex min-w-0 flex-col gap-1">
            <span className="text-[11px] font-medium text-muted-foreground">From</span>
            <DateInput aria-label="From date" value={value.from} max={value.to || today} onChange={(from) => onChange({ days: 0, from, to: value.to })} />
          </div>
          <div className="flex min-w-0 flex-col gap-1">
            <span className="text-[11px] font-medium text-muted-foreground">To</span>
            <DateInput aria-label="To date" value={value.to} min={value.from || undefined} max={today} onChange={(to) => onChange({ days: 0, from: value.from, to })} />
          </div>
        </div>
      )}
      {problem && <p role="alert" className="text-xs text-destructive">{problem}</p>}
    </div>
  );
}
