import { GIAS_FEEDBACK_LABELS, UNLABELED_FEEDBACK_COLOR } from "./labels";

/** Compact legend shared by the user feedback editor and admin correction review. */
export function LabelColorKey() {
  return (
    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 rounded-md border bg-background/60 px-2 py-1.5" role="group" aria-label="Annotation label colours">
      <span className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Label colours</span>
      {GIAS_FEEDBACK_LABELS.map((label) => (
        <span key={label.id} className="inline-flex items-center gap-1 text-[11px] text-foreground/90" title={label.name}>
          <i className="h-2.5 w-2.5 rounded-full ring-1 ring-black/25" style={{ backgroundColor: label.color }} aria-hidden="true" />
          {label.name}
        </span>
      ))}
      <span className="inline-flex items-center gap-1 text-[11px] text-muted-foreground" title="This shape has no recognized label">
        <i className="h-2.5 w-2.5 rounded-full ring-1 ring-black/25" style={{ backgroundColor: UNLABELED_FEEDBACK_COLOR }} aria-hidden="true" />
        Unlabeled
      </span>
    </div>
  );
}
