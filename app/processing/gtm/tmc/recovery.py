"""Durable recovery state machine and the gates that guard each transition.

    HALTED -> QA_VALIDATED -> CONTENT_VERSIONS_RESOLVED -> EVENTS_REFRESHED -> MAPPING_VALIDATED -> METRICS_BUILT -> COMPLETE

State lives in tmc.recovery_event (append-only; the current state of a run is its latest event). A transition
  * is allowed only to the NEXT state (no skipping); repeating a state already reached is a no-op, so a resumed run starts from the last
    verified state;
  * runs its check, and the stage's own database writes (stage_fn) share ONE transaction with the event row, so a crash can leave
    neither a stage done without its event nor an event without its stage;
  * COMPLETE is the only place the FINAL watermark (cycle_final_until) moves, in the same transaction as the event.
`can_clear_halt` is what makes `run_cycle.py --clear-halt` refuse a halt caused by a QA failure until the recovery gates hold.
"""

import json
from datetime import datetime, timezone

import psycopg

from config.settings import get_logger

log = get_logger("recovery")

STATES = ("HALTED", "QA_VALIDATED", "CONTENT_VERSIONS_RESOLVED", "EVENTS_REFRESHED", "MAPPING_VALIDATED", "METRICS_BUILT", "COMPLETE")
ORDER = {s: i for i, s in enumerate(STATES)}
FINAL_KEY = "cycle_final_until"


class RecoveryError(RuntimeError):
    pass


class IllegalTransition(RecoveryError):
    pass


class GateFailed(RecoveryError):
    def __init__(self, state, result):
        super().__init__(f"gate for {state} failed: {json.dumps(result, default=str)[:400]}")
        self.state, self.result = state, result


def _v(r, key, idx=0):
    return r[key] if isinstance(r, dict) else r[idx]


def current_state(conn, schema, run_id):
    with conn.cursor() as cur:
        cur.execute(f"SELECT to_state FROM {schema}.recovery_event WHERE run_id = %s ORDER BY seq DESC LIMIT 1", (run_id,))
        r = cur.fetchone()
    return _v(r, "to_state") if r else None


def history(conn, schema, run_id):
    with conn.cursor() as cur:
        cur.execute(f"SELECT seq, from_state, to_state, check_name, check_result, at FROM {schema}.recovery_event WHERE run_id = %s ORDER BY seq", (run_id,))
        return cur.fetchall()


def _insert_event(cur, schema, run_id, frm, to, check_name, result):
    cur.execute(f"""INSERT INTO {schema}.recovery_event (run_id, from_state, to_state, check_name, check_result)
                    VALUES (%s, %s, %s, %s, %s::jsonb)""", (run_id, frm, to, check_name, json.dumps(result, default=str)))


def start(conn, schema, run_id, reason):
    """record that a run is halted and needs recovery (idempotent)"""
    if current_state(conn, schema, run_id) is not None:
        return False
    with conn.cursor() as cur:
        _insert_event(cur, schema, run_id, None, "HALTED", "halt", dict(reason=reason))
    conn.commit()
    return True


def advance(conn, schema, run_id, to_state, check_name, check_fn, stage_fn=None):
    """-> dict(already=True) | dict(state, result). Raises IllegalTransition / GateFailed (nothing is written then)."""
    if to_state not in ORDER or to_state in ("HALTED", "COMPLETE"):
        raise IllegalTransition(f"use start()/complete() for {to_state}")
    cur_state = current_state(conn, schema, run_id)
    conn.rollback()
    cur_i = ORDER.get(cur_state, -1)
    if cur_i >= ORDER[to_state]:
        return dict(already=True, state=cur_state)
    if cur_i + 1 != ORDER[to_state] and not (cur_state is None and to_state == "QA_VALIDATED"):     # a normal (never halted) run starts here
        raise IllegalTransition(f"run {run_id}: {cur_state} -> {to_state} skips {STATES[cur_i + 1]}")
    try:
        if stage_fn is not None:
            stage_fn(conn)                                              # the stage's writes: same transaction as the event below
        result = check_fn(conn)
        if stage_fn is not None and conn.info.transaction_status != psycopg.pq.TransactionStatus.INTRANS:
            raise RecoveryError("a gate check ended the transaction that holds the stage's writes (a check must never commit or roll back)")
        if not result.get("passed"):
            conn.rollback()
            raise GateFailed(to_state, result)
        with conn.cursor() as cur:
            _insert_event(cur, schema, run_id, cur_state, to_state, check_name, result)
        conn.commit()
    except GateFailed:
        raise
    except Exception:
        conn.rollback()
        raise
    return dict(already=False, state=to_state, result=result)


def complete(conn, schema, run_id, upper):
    """METRICS_BUILT -> COMPLETE, and the final watermark moves in the SAME transaction (monotonically)"""
    cur_state = current_state(conn, schema, run_id)
    conn.rollback()
    if cur_state == "COMPLETE":
        return dict(already=True)
    if cur_state != "METRICS_BUILT":
        raise IllegalTransition(f"run {run_id}: {cur_state} -> COMPLETE (needs METRICS_BUILT)")
    try:
        with conn.cursor() as cur:
            _insert_event(cur, schema, run_id, cur_state, "COMPLETE", "complete", dict(final_watermark=upper))
            cur.execute(f"""INSERT INTO {schema}.pipeline_watermark (stage, value) VALUES (%s, %s)
                            ON CONFLICT (stage) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
                            WHERE {schema}.pipeline_watermark.value < EXCLUDED.value""", (FINAL_KEY, upper))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return dict(already=False, final_watermark=upper)


def pending_upper(conn, schema, run_id):
    """the upper bound the halted run was classified up to, from its own durable pending record (cycle_pending); None if there is
    no record for THIS run. The final watermark must come from here, never from the clock: a later 'now' would claim backlog that no
    run has classified."""
    with conn.cursor() as cur:
        cur.execute(f"SELECT value FROM {schema}.pipeline_watermark WHERE stage = 'cycle_pending'")
        r = cur.fetchone()
    conn.rollback()
    if not r:
        return None
    try:
        rec = json.loads(_v(r, "value"))
    except (TypeError, ValueError):
        return None
    return rec.get("upper") if rec.get("run_id") == run_id else None


def final_watermark(conn, schema):
    with conn.cursor() as cur:
        cur.execute(f"SELECT value FROM {schema}.pipeline_watermark WHERE stage = %s", (FINAL_KEY,))
        r = cur.fetchone()
    conn.rollback()
    return _v(r, "value") if r else None


def record_regression_qa(conn, schema, run_id, result):
    """a historical run re-validated under the current QA rule (not a halted run): recorded as QA_VALIDATED with its own check name"""
    with conn.cursor() as cur:
        _insert_event(cur, schema, run_id, None, "QA_VALIDATED", "regression_qa", result)
    conn.commit()


def parse_halt(value):
    """the halt record: JSON (kind, run_id, reason) or the legacy plain string"""
    if not value:
        return None
    try:
        d = json.loads(value)
        if isinstance(d, dict):
            return d
    except (TypeError, ValueError):
        pass
    kind = "qa" if "QA" in str(value) else "failures"
    import re
    m = re.search(r"run (\d+)", str(value))
    return dict(kind=kind, run_id=int(m.group(1)) if m else None, reason=str(value))


def can_clear_halt(conn, schema, halt_value, regression_runs=()):
    """-> (ok, reasons). A halt caused by a QA failure may only be cleared when the failed run has reached MAPPING_VALIDATED (so its
    content versions are resolved, events refreshed and mappings validated under the current rule) and every regression run has a
    passing regression QA event. Halts from repeated transient failures stay clearable."""
    halt = parse_halt(halt_value)
    if halt is None:
        return True, []
    if halt.get("kind") != "qa":
        return True, []
    reasons = []
    run_id = halt.get("run_id")
    st = current_state(conn, schema, run_id) if run_id is not None else None
    conn.rollback()
    if st is None or ORDER[st] < ORDER["MAPPING_VALIDATED"]:
        reasons.append(f"run {run_id} is at {st or 'no recovery state'}; needs MAPPING_VALIDATED or later")
    for rr in regression_runs:
        with conn.cursor() as cur:
            cur.execute(f"""SELECT check_result FROM {schema}.recovery_event WHERE run_id = %s AND check_name = 'regression_qa'
                            ORDER BY seq DESC LIMIT 1""", (rr,))
            r = cur.fetchone()
        conn.rollback()
        res = _v(r, "check_result") if r else None
        if not res or not res.get("passed"):
            reasons.append(f"regression run {rr} has no passing regression QA recorded")
        elif res.get("validity_unresolved"):
            reasons.append(f"regression run {rr} still has {res['validity_unresolved']} unresolved article(s)")
    return (not reasons), reasons


# ---------------------------------------------------------------- gate checks (each returns a dict with `passed`)
def check_qa_validated(report):
    """report = the parsed reports/stage2_qa_run<N>.json. Reproducibility must pass; current-data validity is reported separately."""
    v = report.get("current_data_validity", {})
    return dict(passed=bool(report.get("passed")), reproducibility="PASS" if report.get("passed") else "FAIL",
                current_data_validity=v.get("status"), content_changed=v.get("content_changed_detected"),
                note="reproducibility PASS does not mean the content-changed labels are valid for current content")


def check_content_resolved(conn, schema, run_ids, skipped=None):
    """usable inside advance(): reads only, never ends the transaction.
    Two kinds of articles can be unresolved for a reason that is not a defect, and both stay INELIGIBLE (the view never serves a stale label), so
    tolerating them cannot expose a wrong label:
      * plane conflicts: the source row changed and the index copy has not been re-synced yet (a live writer always leaves a few in flight);
      * SKIPPED articles (`skipped` = {reason: [keys]} from prepare_reclassification): the current text cannot be classified right now (index text
        disagrees with the source, no document in the index, content below the floor, no URL). They are reported with their reason and retried every cycle.
    Together they are tolerated up to the plane gate's own rate (MAX_CONFLICT_RATE of the labelled articles). Every other blocker, and every
    reclassifiable article that was not skipped, still fails the gate."""
    from tmc import resolve
    from tmc.ingest import plane_parity
    u = resolve.unresolved_keys(conn, schema, run_ids=run_ids or None)
    blocked = {k: len(v) for k, v in u["blocked"].items() if k != "source_missing"}
    conflicts = blocked.pop("plane_conflict", 0)
    skipped = skipped or {}
    skipped_keys = {tuple(k) for ks in skipped.values() for k in ks}
    reclass = [tuple(k) for k in u["reclassifiable"]]
    left = [k for k in reclass if k not in skipped_keys]
    parked = len(reclass) - len(left)
    with conn.cursor() as cur:
        cur.execute(f"SELECT count(DISTINCT (source_table, article_id)) AS n FROM {schema}.v_article_label_all")
        n_labelled = _v(cur.fetchone(), "n")
    tolerated = int(plane_parity.MAX_CONFLICT_RATE * n_labelled)
    within = conflicts + parked <= tolerated
    single = _single_label_violations(conn, schema)
    return dict(passed=not left and not blocked and within and single == 0, reclassifiable_unresolved=len(left),
                blocked=dict(blocked, **({"plane_conflict": conflicts} if conflicts and not within else {})),
                plane_conflicts_ineligible=conflicts, skipped_ineligible={r: len(v) for r, v in skipped.items() if v}, skipped_in_unresolved=parked,
                plane_conflicts_tolerated_up_to=tolerated,
                source_missing_reported=len(u["blocked"].get("source_missing", [])), single_label_violations=single)


def _single_label_violations(conn, schema):
    with conn.cursor() as cur:
        cur.execute(f"""SELECT count(*) AS n FROM (SELECT 1 FROM {schema}.v_article_label_current
                         GROUP BY source_table, article_id, model_version HAVING count(*) > 1) x""")
        return _v(cur.fetchone(), "n")


def check_events_refreshed(conn, schema, run_ids, keys=None):
    """usable inside advance(). With KEYS (the articles whose eligibility changed): no event linked to them may be left without an eligible in-scope
    article. Without keys: the global count (slow; pre-existing rows are included, so it is only meaningful against a baseline). Plus the
    SQL-vote vs Python-vote parity sample."""
    from tmc.events import aggregate
    if keys is not None:
        unsupported, scope = aggregate.unsupported_for_keys(conn, schema, keys), "events touched by the refresh"
    else:
        unsupported, scope = aggregate.unsupported_event_labels(conn, schema), "all events (includes rows that pre-date this work)"
    par = aggregate.parity_sample(conn, schema, run_ids) if run_ids else dict(events_checked=0, mismatches=0)
    return dict(passed=unsupported == 0 and par["mismatches"] == 0, event_labels_without_eligible_support=unsupported, scope=scope, parity=par)


def check_mapping_validated(conn, schema, run_ids):
    from tmc.events import aggregate
    with conn.cursor() as cur:
        cur.execute(f"""SELECT count(*) AS n FROM {schema}.run_log WHERE stage = 'map' AND status = 'ok'
                         AND (config->'classify_run_ids') @> %s::jsonb""", (json.dumps(list(run_ids)),))
        mapped = _v(cur.fetchone(), "n")
    par = aggregate.parity_sample(conn, schema, run_ids)
    return dict(passed=mapped >= 1 and par["mismatches"] == 0, map_runs_covering=mapped, parity=par)


def check_metrics_built(conn, schema, build_id):
    with conn.cursor() as cur:
        cur.execute(f"""SELECT version_id, n_changed_during_build, budget FROM {schema}.publication_version
                         WHERE build_id = %s AND status = 'published' ORDER BY version_id DESC LIMIT 1""", (build_id,))
        r = cur.fetchone()
    if not r:
        return dict(passed=False, reason="no published version for this build")
    n, b = _v(r, "n_changed_during_build", 1), _v(r, "budget", 2)
    return dict(passed=n <= b, version_id=_v(r, "version_id", 0), changed_during_build=n, budget=b)


def check_freshness(conn, schema, tables, specs=None):
    """digests are current: after a freshness pass an immediate candidate scan finds nothing to verify"""
    import psycopg

    from tmc.ingest import freshness as fr
    out = {}
    for t in tables:
        spec = (specs or {}).get(t) or fr.source_spec(t)
        fr.reconcile(conn, schema, t, spec=spec, source="gate")
        conn.rollback()
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with conn.cursor() as cur:
            if spec.get("mutable", True):
                cand, _, info = fr.candidate_windows(cur, schema, t, spec)
            else:
                cand, info = [], dict(note="insert-only table: counters checked by the pass")
        conn.rollback()
        out[t] = dict(candidates_after_pass=len(cand), **{k: v for k, v in info.items() if k in ("windows_now", "snapshot_xmax", "note")})
    return dict(passed=all(v["candidates_after_pass"] == 0 for v in out.values()), tables=out,
                checked_at=datetime.now(timezone.utc).isoformat())
