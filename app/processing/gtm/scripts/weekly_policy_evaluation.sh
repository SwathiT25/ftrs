#!/bin/bash
# Weekly re-evaluation of the legacy same-body policy (read-only audit, then an append-only policy row). REQUIRED: the policy's evaluation must be
# younger than 8 days or the ~34,500 flagged legacy labels leave the metrics (fail-safe F-B). If any trigger fires, the policy flips to
# reapproval_required and a PERSON must decide (scripts/policy_approve.py approve ...); nothing restores it automatically.
#   crontab:  30 2 * * 0  /usr/bin/flock -n /tmp/tmc_policy_eval.lock /home/sherya/Conflict_and_trend_Analysis/Topic_mod_clasf_metics_Pipeline/scripts/weekly_policy_evaluation.sh >> /home/sherya/Conflict_and_trend_Analysis/Topic_mod_clasf_metics_Pipeline/logs/policy_eval.log 2>&1
cd "$(dirname "$0")/.."
export HF_HUB_OFFLINE=1 OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 TMC_ALLOW_PRODUCTION_MIGRATION=1
unset TMC_SCHEMA TMC_SOURCE_TABLES
PY=.venv/bin/python; D=reports/evidence/policy_eval; mkdir -p $D; T=$(date -u +%Y%m%dT%H%M%SZ)
echo "=== $(date -u +%FT%TZ) UTC weekly policy evaluation"
$PY analysis/stale_label_audit.py --section all --n-flagged 5000 --n-unflagged 5000 --out $D/audit_$T.json > $D/audit_$T.log 2>&1 || { echo "AUDIT FAILED (see $D/audit_$T.log); policy NOT evaluated"; exit 1; }
$PY scripts/policy_approve.py --production evaluate --audit-file $D/audit_$T.json | tee $D/evaluate_$T.log | grep -E '"status"|"action"|"fired"'
