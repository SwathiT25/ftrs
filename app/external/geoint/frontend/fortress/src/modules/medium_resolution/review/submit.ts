import { getReview } from "./store";
import { getMapController } from "./store";
import { submitSample } from "./api";
import type { EditorState } from "./editor/state";
import { decisionOf, toSampleFeatures } from "./editor/state";
import type { EditTarget, SampleBody, SampleDecision } from "./types";

const newKey = (): string => (typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `k${Date.now()}${Math.random().toString(16).slice(2)}`);

/** The corrected result, with everything needed to use it for training later: who is added by the server; this carries what, where and how. */
export function buildSample(editor: EditorState, decision: SampleDecision, note: string, target: EditTarget = getReview().target, editLockToken = ""): SampleBody {
  const r = getReview();
  const m = r.manifest!;
  const map = getMapController()?.getMap();
  return {
    edit_lock_token: editLockToken,
    idempotency_key: newKey(),
    source_kind: r.source,
    change_run_id: m.key.change_run_id ?? null,
    file_id: m.key.file_id ?? null,
    location_id: m.location.id,
    location_name: m.location.name,
    before_date: m.dates.before,
    after_date: m.dates.after,
    model: m.model.name,
    threshold: m.model.threshold,
    before_mosaic_id: m.imagery.before.mosaic_id != null ? String(m.imagery.before.mosaic_id) : null,
    after_mosaic_id: m.imagery.after.mosaic_id != null ? String(m.imagery.after.mosaic_id) : null,
    decision,
    kind: target === "change" ? "change" : "cloud",
    side: target === "cloudBefore" ? "before" : target === "cloudAfter" ? "after" : null,
    features: toSampleFeatures(editor),
    ops: editor.ops.slice(-3000),
    note: note.trim(),
    client: { viewer: "review-2", target, zoom: map ? Number(map.getZoom().toFixed(2)) : null, change_state: m.change.state, cloud_state: m.cloud.state, ua: typeof navigator !== "undefined" ? navigator.userAgent.slice(0, 160) : null },
  };
}

export async function sendSample(editor: EditorState, note: string, decision: SampleDecision | undefined, editLockToken: string) {
  return submitSample(buildSample(editor, decision ?? decisionOf(editor), note, getReview().target, editLockToken));
}
