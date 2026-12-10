/** Opening a temporary comparison in the customer's before/after review viewer (with the correction and feedback flow). No React in here. */
import { getActiveCustomer } from "../../modules/registry";
import type { Analysis } from "./uploads";

/** A comparison can be reviewed on the map once it has finished and its pictures have a position (pictures with none have no place on the map). */
export const reviewable = (a: Pick<Analysis, "status" | "stats">): boolean => a.status === "completed" && Boolean(a.stats.located);

/** Whether the active customer can open a comparison in its review viewer. */
export const hasAnalysisReview = (): boolean => Boolean(getActiveCustomer()?.featureHooks?.openAnalysisReview);

/** Open the comparison in the review viewer. True when it opened (false: no viewer, or the person chose to stay on an unsaved review). */
export async function openAnalysisReview(analysisId: string): Promise<boolean> {
  const hook = getActiveCustomer()?.featureHooks?.openAnalysisReview;
  if (!hook) return false;
  return (await hook(analysisId)) !== false;
}
