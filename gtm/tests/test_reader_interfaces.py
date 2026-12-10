"""Static guard: no module reads article_label directly except the ones allowed below. History / provenance readers use
v_article_label_all; readers that need ELIGIBLE labels use v_article_scoped / v_article_label_current. A direct read of the base table
would silently miss revision labels or serve a stale label."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
READ = re.compile(r"(?:FROM|JOIN)\s+(?:\{[^}]*\}|[\w]+)\.article_label\b(?!_)", re.I)
ALLOWED = {
    "scripts/classify_articles.py": "INSERT of first-time labels and the fingerprint column check",
    "scripts/migrate_v5.py": "the migration inspects and verifies the base table",
    "scripts/make_staging.py": "builds the staging copy",
    "tmc/schema_v5.py": "view definitions (the single place the sidecar is composed with the base table)",
    "tmc/schema.py": "DDL application",
    "tmc/ingest/freshness.py": "labelled_sql: cheap EXISTS probes on the base AND the revision table",
    "tmc/publication.py": "row estimate for the publication budget",
    "tmc/eligibility.py": "flag_same_body: legacy (fingerprint-less) base labels by definition",
    "analysis/stage2_qa.py": "append-only probe tries UPDATE/DELETE on the base table",
    "analysis/stale_label_audit.py": "pre-v5 fallback relation name (production before the migration)",
    "gtm/rehearsal.py": "rehearsal tooling: read-only comparison of the BASE classification output, staging vs production, for the same articles",
    "scripts/monitor_pipeline.py": "read-only health check: looks base labels up BY PRIMARY KEY from the small observations table (the eligibility views cost minutes at production scale)",
}


# NOTE (GDELT_Topic_Metrics_Pipeline): the offline evaluation scripts of the original folder (build_window_population, build_eval_population,
# build_gpt_batches, baseline_metrics, measure_at_scale) are not shipped here, so they are not listed; every module that IS shipped is still guarded.
def py_files():
    for p in ROOT.rglob("*.py"):
        rel = p.relative_to(ROOT).as_posix()
        if rel.startswith((".venv", "tests/", "reports", ".git")):
            continue
        if rel.startswith("extras/"):          # relocated reference code (TM_V2 verifier, training); NOT pipeline modules. See extras/README.md caveat.
            continue
        yield rel, p


def test_no_unlisted_module_reads_the_base_label_table_directly():
    offenders = {}
    for rel, p in py_files():
        if rel in ALLOWED:
            continue
        hits = [i + 1 for i, line in enumerate(p.read_text().splitlines()) if READ.search(line)]
        if hits:
            offenders[rel] = hits
    assert not offenders, f"direct reads of article_label outside the allowlist (use v_article_label_all / v_article_scoped): {offenders}"


def test_the_allowlist_has_no_stale_entries():
    present = {rel for rel, _ in py_files()}
    assert set(ALLOWED) <= present


def test_history_readers_use_the_all_view_and_eligible_readers_use_the_scoped_views():
    expect_all = ["tmc/mapping/link.py", "tmc/events/aggregate.py", "scripts/map_events.py", "scripts/classify_articles.py",
                  "scripts/run_cycle.py", "analysis/stage2_qa.py",
                  "tmc/resolve.py"]
    for rel in expect_all:
        assert "v_article_label_all" in (ROOT / rel).read_text(), rel
    for rel in ("tmc/events/aggregate.py",):
        assert "v_article_scoped" in (ROOT / rel).read_text(), rel
