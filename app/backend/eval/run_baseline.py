"""Baseline harness for the social-media pipeline (post-consolidation: Scout ->
[route] -> direct_answer / Analyst).

Times each of the 2 remaining LLM-calling stages plus the total, and records
quality signals (`revisions_made`, `unsupported_claims_removed`, citation counts,
scope-filter cosine distribution) per query, so this run can be diffed against a
future one (a different model, a prompt change, ...).

Does NOT modify any pipeline file: it monkeypatches `scout.run_scout` and
`analyst.analyze` directly (not via `orchestrator.<name>` - orchestrator.py calls
these as `scout.run_scout(...)` / `analyst.analyze(...)`, i.e. attribute lookups on
the `scout`/`analyst` module objects, not names in orchestrator's own globals, so
patching has to target those modules themselves) with timing wrappers before
calling the unmodified `answer_query()`, then restores the originals.

Requires a reachable backend: the same Postgres/vLLM/FAISS index `app.config` reads
env vars for. This harness does not stand up or mock that stack - it is meant to be
run by whoever has access to it, against the eval set in eval_set.jsonl (seeded with
~25 queries here; grow it towards the 100-200 the consolidation brief calls for).

Usage:
    cd backend && python -m eval.run_baseline
    cd backend && python -m eval.run_baseline path/to/other_eval_set.jsonl -o report.json
"""
import argparse
import json
import time
from pathlib import Path

from app.agents import analyst, orchestrator, scout

# stage label -> (module, attribute name). Both modules are patched directly,
# since orchestrator.py holds a reference to the module, not to these functions
# by name - see module docstring.
STAGE_TARGETS = {
    "scout": (scout, "run_scout"),
    "analysis": (analyst, "analyze"),
}

_current_timings: dict = {}
_originals: dict = {}


def _time_stage(name, fn):
    def wrapped(*args, **kwargs):
        t0 = time.perf_counter()
        try:
            return fn(*args, **kwargs)
        finally:
            _current_timings[name] = time.perf_counter() - t0
    return wrapped


def install_timers() -> None:
    for name, (module, attr) in STAGE_TARGETS.items():
        _originals[name] = getattr(module, attr)
        setattr(module, attr, _time_stage(name, _originals[name]))


def restore_timers() -> None:
    for name, original in _originals.items():
        module, attr = STAGE_TARGETS[name]
        setattr(module, attr, original)
    _originals.clear()


def load_eval_set(path) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def run(eval_path, out_path) -> dict:
    queries = load_eval_set(eval_path)
    install_timers()
    rows = []
    try:
        for q in queries:
            _current_timings.clear()
            t0 = time.perf_counter()
            result = orchestrator.answer_query(
                q["query"], conversation_history=q.get("conversation_history") or None,
            )
            total = time.perf_counter() - t0
            rows.append({
                "id": q["id"],
                "category": q.get("category"),
                "total_seconds": round(total, 3),
                "stage_seconds": {k: round(v, 3) for k, v in _current_timings.items()},
                "success": result.get("success"),
                "stage_failed": result.get("stage"),
                "route": result.get("route"),
                "needs_analysis": result.get("needs_analysis"),
                "evidence_sufficiency": result.get("evidence_sufficiency"),
                "revisions_made": result.get("revisions_made", []),
                "unsupported_claims_removed": result.get("unsupported_claims_removed", []),
                "citation_count": len(result.get("citations", [])),
                "scope_scores": result.get("run_stats", {}).get("scout", {}).get("scope_scores", []),
            })
            print(f"  {q['id']:<24} total={total:6.2f}s route={result.get('route')} success={result.get('success')}")
    finally:
        restore_timers()

    summary = _summarize(rows)
    report = {"rows": rows, "summary": summary}
    Path(out_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
    _print_summary(summary)
    return report


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100)
    f, c = int(k), min(int(k) + 1, len(ordered) - 1)
    if f == c:
        return ordered[f]
    return ordered[f] + (ordered[c] - ordered[f]) * (k - f)


def _summarize(rows: list[dict]) -> dict:
    summary: dict = {"total_queries": len(rows)}
    for stage in [*STAGE_TARGETS.keys(), "total"]:
        values = (
            [r["total_seconds"] for r in rows]
            if stage == "total"
            else [r["stage_seconds"][stage] for r in rows if stage in r["stage_seconds"]]
        )
        if not values:
            continue
        summary[stage] = {"p50": round(_percentile(values, 50), 3),
                           "p95": round(_percentile(values, 95), 3),
                           "n": len(values)}

    summary["by_route"] = {
        route: sum(1 for r in rows if r["route"] == route)
        for route in {r["route"] for r in rows if r["route"]}
    }

    # Scope-filter histogram: every kept+dropped cosine score seen, so it's a real
    # distribution rather than an assumption about whether the floor fires.
    all_scores = [s for r in rows for s in r["scope_scores"]]
    kept_cosines = sorted(s["cosine"] for s in all_scores if s["kept"])
    dropped_cosines = sorted(s["cosine"] for s in all_scores if not s["kept"])
    summary["scope_filter_total_scored"] = len(all_scores)
    summary["scope_filter_dropped"] = len(dropped_cosines)
    summary["scope_filter_kept_cosines"] = kept_cosines
    summary["scope_filter_dropped_cosines"] = dropped_cosines

    summary["revisions_made_total"] = sum(len(r["revisions_made"]) for r in rows)
    summary["unsupported_claims_removed_total"] = sum(len(r["unsupported_claims_removed"]) for r in rows)
    summary["evidence_sufficiency_counts"] = {
        level: sum(1 for r in rows if r["evidence_sufficiency"] == level)
        for level in {r["evidence_sufficiency"] for r in rows if r["evidence_sufficiency"]}
    }
    summary["failures"] = sum(1 for r in rows if not r["success"])
    summary["failures_by_stage"] = {
        stage: sum(1 for r in rows if r["stage_failed"] == stage)
        for stage in {r["stage_failed"] for r in rows if r["stage_failed"]}
    }
    return summary


def _print_summary(summary: dict) -> None:
    print(f"\n{'stage':<16}{'p50 (s)':>10}{'p95 (s)':>10}{'n':>6}")
    for stage in [*STAGE_TARGETS.keys(), "total"]:
        if stage not in summary:
            continue
        s = summary[stage]
        print(f"{stage:<16}{s['p50']:>10}{s['p95']:>10}{s['n']:>6}")
    print(
        f"\nqueries={summary['total_queries']} by_route={summary['by_route']} "
        f"failures={summary['failures']} ({summary['failures_by_stage']})\n"
        f"revisions_made_total={summary['revisions_made_total']} "
        f"unsupported_claims_removed_total={summary['unsupported_claims_removed_total']}\n"
        f"evidence_sufficiency={summary['evidence_sufficiency_counts']}\n"
        f"scope_filter: {summary['scope_filter_dropped']}/{summary['scope_filter_total_scored']} dropped | "
        f"kept_cosines={summary['scope_filter_kept_cosines']}\n"
        f"dropped_cosines={summary['scope_filter_dropped_cosines']}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Pipeline baseline latency/quality harness")
    parser.add_argument("eval_set", nargs="?", default=str(Path(__file__).parent / "eval_set.jsonl"))
    parser.add_argument("-o", "--out", default=str(Path(__file__).parent / "baseline_report.json"))
    args = parser.parse_args()
    run(args.eval_set, args.out)
