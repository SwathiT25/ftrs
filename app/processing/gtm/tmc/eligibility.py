"""Eligibility policy for the legacy same-body flagged class (policy A) and its automatic re-approval triggers.

The class: legacy labels (no fingerprint) whose body hash still equals the source's, but whose source row carries a version
signal AFTER classification (about 35,000 labels). They stay eligible as `legacy_heuristic` only while the active
tmc.eligibility_policy row is `approved`, not expired (valid_until) and evaluated recently (evaluated_at within 8 days). That
rule lives in the view (tmc/schema_v5.py: v_legacy_policy_ok), so an outdated or tripped approval can never keep the class eligible.

This module evaluates the triggers on audit numbers and appends rows; it never edits a row and never re-approves: a
`reapproval_required` row is superseded only by an explicit approve() (scripts/policy_approve.py, a decision by a person).
"""

import json
from datetime import datetime, timedelta, timezone

POLICY = "legacy_same_body_flagged"
CHOICE = "A"
EVALUATION_MAX_AGE_DAYS = 8
DEFAULT_VALID_DAYS = 30

# id -> (description, predicate(metrics) -> (fired, observed))
def _t1(m): return (not 1500 <= m["stale_count"] <= 2200, m["stale_count"])
def _t2(m): return (not 30000 <= m["flagged_count"] <= 40000, m["flagged_count"])
def _t3(m): return (m["flagged_change_rate"] > 0.001 or m["flagged_change_upper"] > 0.005, (m["flagged_change_rate"], m["flagged_change_upper"]))
def _t4(m): return (m["unflagged_change_upper"] > 0.005, m["unflagged_change_upper"])
def _t5(m): return (m["sensitivity_lower"] < 0.95, m["sensitivity_lower"])
def _t6(m): return (m["plane_parity"] < 1.0 or m["source_coverage"] < 1.0, (m["plane_parity"], m["source_coverage"]))
def _t7(m): return (m["nontrusted_mutations"] > 0, m["nontrusted_mutations"])
def _t8(m): return (m["title_edit_rate"] > 0.003, m["title_edit_rate"])


TRIGGERS = {
    "T1": ("exact stale count outside [1500, 2200]", _t1),
    "T2": ("exact same-body flagged count outside [30000, 40000]", _t2),
    "T3": ("flagged same-body category-change rate above 0.1% or upper 95% bound above 0.5%", _t3),
    "T4": ("unflagged control change-rate upper 95% bound above 0.5%", _t4),
    "T5": ("version-signal sensitivity lower 95% bound below 95% on exact data", _t5),
    "T6": ("plane parity or source coverage below 100% (conflicts count as failures)", _t6),
    "T7": ("a non-trusted source table shows an update or delete", _t7),
    "T8": ("title-only edit rate (old vs new copy pairs) above 0.3%", _t8),
}
FAILSAFES = {"F-A": "approval expired (valid_until passed)", "F-B": f"evaluation overdue (older than {EVALUATION_MAX_AGE_DAYS} days)"}
REQUIRED_METRICS = ("stale_count", "flagged_count", "flagged_change_rate", "flagged_change_upper", "unflagged_change_upper",
                    "sensitivity_lower", "plane_parity", "source_coverage", "nontrusted_mutations", "title_edit_rate")


def evaluate(metrics):
    """-> list of fired triggers [(id, description, observed)]. Missing metrics are an error: an unevaluated trigger is not a pass."""
    missing = [k for k in REQUIRED_METRICS if metrics.get(k) is None]
    if missing:
        raise ValueError(f"cannot evaluate the policy triggers, missing metrics: {missing}")
    fired = []
    for tid, (desc, pred) in TRIGGERS.items():
        hit, observed = pred(metrics)
        if hit:
            fired.append((tid, desc, observed))
    return fired


def active_policy(cur, schema):
    cur.execute(f"""SELECT * FROM {schema}.eligibility_policy WHERE policy_name = %s ORDER BY seq DESC LIMIT 1""", (POLICY,))
    return cur.fetchone()


def policy_ok(cur, schema):
    cur.execute(f"SELECT ok FROM {schema}.v_legacy_policy_ok")
    r = cur.fetchone()
    return bool(r["ok"] if isinstance(r, dict) else r[0])


def approve(conn, schema, approved_by, evidence, valid_days=DEFAULT_VALID_DAYS, reason="explicit approval", now=None):
    """an explicit decision by a person: the ONLY way a reapproval_required row is superseded"""
    if not approved_by or not str(approved_by).strip():
        raise ValueError("approved_by is required")
    now = now or datetime.now(timezone.utc)
    with conn.cursor() as cur:
        cur.execute(f"""INSERT INTO {schema}.eligibility_policy
                        (policy_name, choice, status, approved_by, approved_at, valid_until, evaluated_at, evidence, reason)
                        VALUES (%s, %s, 'approved', %s, %s, %s, %s, %s::jsonb, %s) RETURNING seq""",
                    (POLICY, CHOICE, approved_by, now, now + timedelta(days=valid_days), now, json.dumps(evidence, default=str), reason))
        return cur.fetchone()


def record_evaluation(conn, schema, metrics, evidence=None, now=None):
    """append the outcome of an evaluation.
    * any trigger fired      -> a `reapproval_required` row (the class leaves v_article_scoped at once);
    * none fired, approved   -> a heartbeat row that carries the SAME approver and valid_until with a new evaluated_at (satisfies F-B);
    * none fired, not approved (reapproval_required or no policy) -> nothing is restored: only a person can approve.
    -> dict(status, fired, action)"""
    now = now or datetime.now(timezone.utc)
    fired = evaluate(metrics)
    with conn.cursor() as cur:
        cur.execute(f"SELECT * FROM {schema}.eligibility_policy WHERE policy_name = %s ORDER BY seq DESC LIMIT 1", (POLICY,))
        cur_row = cur.fetchone()
        ev = dict(evidence or {}, metrics=metrics)
        if fired:
            vu = cur_row["valid_until"] if cur_row else now
            cur.execute(f"""INSERT INTO {schema}.eligibility_policy
                            (policy_name, choice, status, valid_until, evaluated_at, evidence, trigger_values, reason)
                            VALUES (%s, %s, 'reapproval_required', %s, %s, %s::jsonb, %s::jsonb, %s)""",
                        (POLICY, CHOICE, vu, now, json.dumps(ev, default=str),
                         json.dumps([dict(id=i, rule=d, observed=o) for i, d, o in fired], default=str),
                         "trigger(s) fired: " + ",".join(i for i, _, _ in fired)))
            return dict(status="reapproval_required", fired=[i for i, _, _ in fired], action="appended reapproval_required")
        if cur_row and cur_row["status"] == "approved":
            cur.execute(f"""INSERT INTO {schema}.eligibility_policy
                            (policy_name, choice, status, approved_by, approved_at, valid_until, evaluated_at, evidence, reason)
                            VALUES (%s, %s, 'approved', %s, %s, %s, %s, %s::jsonb, 'evaluation passed: heartbeat, approval unchanged')""",
                        (POLICY, CHOICE, cur_row["approved_by"], cur_row["approved_at"], cur_row["valid_until"], now,
                         json.dumps(ev, default=str)))
            return dict(status="approved", fired=[], action="heartbeat")
        return dict(status=cur_row["status"] if cur_row else "none", fired=[], action="none (only an explicit approval can restore)")


def flag_same_body(conn, schema, source_table, spec):
    """record, append-only, the legacy labels whose body is unchanged but whose source version signal is after classification.
    The version columns are NAIVE timestamps in MIXED conventions (UTC or IST, per writer), so the comparison reads them as UTC: the
    conservative reading, which can only over-flag (never miss a row flagged under the IST reading).
    Server-side; returns the number of rows newly flagged. Run by the audit, in a REPEATABLE READ transaction."""
    from tmc.ingest.source_plane import body_hash_sql
    if not spec.get("mutable", True):
        return 0         # insert-only table: validity comes from immutability; its version column is uninformative (mixed time zones)
    ver = spec["version"].format(a="s")
    with conn.cursor() as cur:
        cur.execute(f"""INSERT INTO {schema}.legacy_flag (source_table, article_id, model_version, version_signal, classified_at)
                        SELECT b.source_table, b.article_id, b.model_version, {ver}, b.classified_at
                          FROM {schema}.article_label b JOIN {spec['table']} s ON s.{spec['id']} = b.article_id
                         WHERE b.source_table = %s AND b.classification_input_hash IS NULL
                           AND {body_hash_sql('s.' + spec['content'])} = b.content_hash
                           AND {ver} > (b.classified_at AT TIME ZONE 'UTC')
                        ON CONFLICT DO NOTHING""", (source_table,))
        return cur.rowcount
