import { DateInput } from "../../components/DateInput";
import { Field } from "../../admin/ui";
import { FIRST_ARCHIVE_DAY, todayIso } from "./changescan";

/** The two dates every change detection needs. */
export function PastPresentDates({ past, present, onPast, onPresent, disabled }: { past: string; present: string; onPast: (v: string) => void; onPresent: (v: string) => void; disabled?: boolean }) {
  return (
    <div className="grid grid-cols-2 gap-2" data-testid="cd-dates">
      <Field label="Past date" hint="The earlier picture.">{(id) => <DateInput id={id} value={past} min={FIRST_ARCHIVE_DAY} max={todayIso()} onChange={onPast} disabled={disabled} />}</Field>
      <Field label="Present date" hint="The newer picture.">{(id) => <DateInput id={id} value={present} min={FIRST_ARCHIVE_DAY} max={todayIso()} onChange={onPresent} disabled={disabled} />}</Field>
    </div>
  );
}
