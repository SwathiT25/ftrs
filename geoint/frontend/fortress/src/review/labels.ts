/**
 * Feedback labels mirrored from the active GIAS Annotator label classes:
 *
 * Keep this list deliberately closed. Review feedback must remain compatible
 * with the annotation dataset, so the correction UI does not offer free-form
 * labels.
 */
export interface FeedbackLabel {
  id: string;
  name: string;
  color: string;
}

export const GIAS_FEEDBACK_LABELS: readonly FeedbackLabel[] = [
  { id: "road", name: "Road", color: "#ca8a04" },
  { id: "infrastructure", name: "Infrastructure", color: "#b91c1c" },
  { id: "Military Deployment", name: "Military Deployment", color: "#15803d" },
  { id: "others", name: "Others", color: "#1d4ed8" },
] as const;

/** Infrastructure red for shapes that have no GIAS class to show. */
export const UNLABELED_FEEDBACK_COLOR = "#b91c1c";

/** Fallback colours for unlabelled, before, and removed geometry. */
export const FEEDBACK_STATUS_COLORS = {
  unchanged: "#b91c1c",
  edited: "#facc15",
  added: "#14532d",
  removed: "#7f1d1d",
} as const;

const byId = new Map(GIAS_FEEDBACK_LABELS.map((label) => [label.id.toLowerCase(), label]));
const byName = new Map(GIAS_FEEDBACK_LABELS.map((label) => [label.name.toLowerCase(), label]));
const byColor = new Map(GIAS_FEEDBACK_LABELS.map((label) => [label.color.toLowerCase(), label]));

/** Resolve a stored model/feedback property to a GIAS class, leaving missing/unknown classes unset. */
export function feedbackLabelForProperties(properties: Record<string, unknown> | null | undefined): FeedbackLabel | null {
  const props = properties ?? {};
  const id = String(props.label_id ?? "").trim().toLowerCase();
  const name = [props.label, props.feature_class, props.class].map((value) => String(value ?? "").trim()).find(Boolean)?.toLowerCase() ?? "";
  const color = String(props.color ?? "").trim().toLowerCase();
  // Older GIAS documentation used "Troop" and early review rows used a
  // hyphenated slug. Keep those aliases while displaying the active class.
  const byIdLabel = byId.get(id) ?? (id === "military-deployment" ? byId.get("military deployment") : undefined);
  const byNameLabel = byName.get(name) ?? (name === "troop" ? byId.get("military deployment") : undefined);
  const byColorLabel = byColor.get(color);
  if (!id && !name) return null;
  if ((id && !byIdLabel) || (name && !byNameLabel) || (byIdLabel && name && byNameLabel !== byIdLabel)) return null;
  const labels = [byIdLabel, byNameLabel, byColorLabel].filter((label): label is FeedbackLabel => Boolean(label));
  if (new Set(labels.map((label) => label.id.toLowerCase())).size > 1) return null;
  return byIdLabel ?? byNameLabel ?? null;
}

export function feedbackLabelById(id: string | null | undefined): FeedbackLabel | null {
  return id ? byId.get(id.trim().toLowerCase()) ?? null : null;
}

/** GIAS class colour is the persistent visual identity; status is shown in the review list. */
export function feedbackMapStyle(properties: Record<string, unknown> | null | undefined) {
  const props = properties ?? {};
  const label = feedbackLabelForProperties(props);
  const status = String(props.status ?? "");
  const removed = status === "ghost-removed" || status === "deleted";
  const before = status === "ghost-before";
  const fill = removed ? FEEDBACK_STATUS_COLORS.removed : label?.color ?? UNLABELED_FEEDBACK_COLOR;
  // The class colour is the identity of a shape from the first look to the saved result; edited and drawn shapes keep it. Only the two
  // outlines drawn for the "show deleted" view are coloured by status. What changed is shown in the shape list instead.
  const stroke = removed
    ? FEEDBACK_STATUS_COLORS.removed
    : before
      ? FEEDBACK_STATUS_COLORS.edited
      : label?.color ?? UNLABELED_FEEDBACK_COLOR;
  return {
    fill,
    stroke,
    fillOpacity: removed ? 0.12 : before ? 0 : label ? 0.28 : 0.2,
    strokeOpacity: removed || before ? 0.95 : 0.9,
    strokeWidth: removed || before ? 1.15 : 1.05,
  };
}
