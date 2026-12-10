"""
Unified Orchestrator, CLI, and Production Background Scheduler for the
Fortress SNSF Social Media Analytics & Risk Profiling Pipeline.

CLI usage (from ``backend/``):
    .venv/bin/python -m social_analytics.runner --all
    .venv/bin/python -m social_analytics.runner --stage metrics
    .venv/bin/python -m social_analytics.runner --stage entities --full-entities
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import text

from social_analytics.db import engine
from social_analytics.schema import ensure_analytics_schema
from social_analytics.post_enrichment import run_post_enrichment
from social_analytics.comment_enrichment import run_comment_enrichment
from social_analytics.metrics_calculator import run_metrics_calculation
from social_analytics.cross_platform import run_cross_platform_detection
from social_analytics.entity_rollup import run_entity_rollup
from social_analytics.risk_profiling import run_risk_profiling_sync

logger = logging.getLogger(__name__)

_ADVISORY_LOCK_KEY = 8842107
_LOCAL_RUN_LOCK = threading.Lock()

STAGE_ORDER = ("posts", "comments", "metrics", "cross_platform", "entities", "risk")


def _record_run_start(stage: str) -> Optional[int]:
    try:
        with engine.begin() as conn:
            return conn.execute(
                text(
                    "INSERT INTO public.analytics_pipeline_runs (stage, status, started_at) "
                    "VALUES (:s, 'running', NOW()) RETURNING id"
                ),
                {"s": stage},
            ).scalar()
    except Exception:
        return None


def _record_run_end(
    run_id: Optional[int],
    status: str,
    duration_sec: float,
    rows_affected: int = 0,
    details: Optional[Dict[str, Any]] = None,
    error: Optional[str] = None,
) -> None:
    if run_id is None:
        return
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE public.analytics_pipeline_runs
                    SET status = :st,
                        finished_at = NOW(),
                        duration_sec = :dur,
                        rows_affected = :rows,
                        details = CAST(:det AS jsonb),
                        error = :err
                    WHERE id = :id
                    """
                ),
                {
                    "id": run_id,
                    "st": status,
                    "dur": round(duration_sec, 2),
                    "rows": int(rows_affected),
                    "det": json.dumps(details or {}, default=str),
                    "err": error,
                },
            )
    except Exception:
        pass


def _execute_stage(stage: str, *, full_entities: bool = False) -> Dict[str, Any]:
    stage_fns: Dict[str, Callable[[], Dict[str, Any]]] = {
        "posts": lambda: run_post_enrichment(),
        "comments": lambda: run_comment_enrichment(),
        "metrics": lambda: run_metrics_calculation(),
        "cross_platform": lambda: run_cross_platform_detection(),
        "entities": lambda: run_entity_rollup(full_rebuild=full_entities),
        "risk": lambda: run_risk_profiling_sync(),
    }
    if stage not in stage_fns:
        raise ValueError(f"Unknown analytics stage: {stage}. Valid: {', '.join(STAGE_ORDER)}")

    run_id = _record_run_start(stage)
    t0 = time.time()
    try:
        res = stage_fns[stage]()
        dur = time.time() - t0
        _record_run_end(run_id, "success", dur, rows_affected=int(res.get("rows_affected", 0)), details=res)
        return {"stage": stage, "status": "success", **res}
    except Exception as exc:
        dur = time.time() - t0
        logger.exception("Analytics pipeline stage '%s' failed", stage)
        _record_run_end(run_id, "failed", dur, error=str(exc))
        return {"stage": stage, "status": "failed", "error": str(exc), "duration_sec": round(dur, 2)}


def run_pipeline(
    stages: Optional[List[str]] = None,
    *,
    full_entities: bool = False,
) -> Dict[str, Any]:
    """Run one or all analytics stages under a PostgreSQL advisory lock."""
    if not _LOCAL_RUN_LOCK.acquire(blocking=False):
        return {"status": "skipped", "reason": "Analytics pipeline is already running in this process."}

    try:
        ensure_analytics_schema()
        with engine.connect() as lock_conn:
            acquired = lock_conn.execute(
                text("SELECT pg_try_advisory_lock(:k)"), {"k": _ADVISORY_LOCK_KEY}
            ).scalar()
            if not acquired:
                return {"status": "skipped", "reason": "Analytics pipeline is already running on another worker."}

            try:
                selected = list(stages) if stages else list(STAGE_ORDER)
                t0 = time.time()
                results = [_execute_stage(s, full_entities=full_entities) for s in selected]
                overall = "success" if all(r.get("status") == "success" for r in results) else "partial_failure"
                return {
                    "status": overall,
                    "started_at": datetime.now(timezone.utc).isoformat(),
                    "duration_sec": round(time.time() - t0, 2),
                    "stages": results,
                }
            finally:
                try:
                    lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _ADVISORY_LOCK_KEY})
                except Exception:
                    pass
    finally:
        _LOCAL_RUN_LOCK.release()


def run_fast_cycle() -> Dict[str, Any]:
    """1-minute fast incremental cycle: posts -> comments -> (metrics if new posts arrived)."""
    if not _LOCAL_RUN_LOCK.acquire(blocking=False):
        return {"status": "skipped", "reason": "Analytics pipeline is already running in this process."}

    try:
        ensure_analytics_schema()
        with engine.connect() as lock_conn:
            acquired = lock_conn.execute(
                text("SELECT pg_try_advisory_lock(:k)"), {"k": _ADVISORY_LOCK_KEY}
            ).scalar()
            if not acquired:
                return {"status": "skipped", "reason": "Analytics pipeline is already running on another worker."}

            try:
                t0 = time.time()
                results: List[Dict[str, Any]] = []
                posts_res = _execute_stage("posts")
                results.append(posts_res)
                comments_res = _execute_stage("comments")
                results.append(comments_res)
                if int(posts_res.get("rows_affected", 0)) > 0:
                    results.append(_execute_stage("metrics"))
                overall = "success" if all(r.get("status") == "success" for r in results) else "partial_failure"
                return {
                    "status": overall,
                    "cycle": "fast",
                    "started_at": datetime.now(timezone.utc).isoformat(),
                    "duration_sec": round(time.time() - t0, 2),
                    "stages": results,
                }
            finally:
                try:
                    lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _ADVISORY_LOCK_KEY})
                except Exception:
                    pass
    finally:
        _LOCAL_RUN_LOCK.release()


def get_pipeline_status() -> Dict[str, Any]:
    """Return latest run per stage and table freshness metrics."""
    ensure_analytics_schema()
    with engine.connect() as conn:
        runs = conn.execute(
            text(
                """
                SELECT DISTINCT ON (stage)
                    stage, status, started_at, finished_at, duration_sec, rows_affected, error
                FROM public.analytics_pipeline_runs
                ORDER BY stage, started_at DESC
                """
            )
        ).fetchall()

        freshness: Dict[str, Any] = {}
        checks = [
            ("post_enrichment", "SELECT COUNT(*), MAX(posted_at) FROM public.post_enrichment"),
            ("comment_enrichment", "SELECT COUNT(*), MAX(scored_at) FROM public.comment_enrichment"),
            ("metrics_daily", "SELECT COUNT(*), MAX(day) FROM public.metrics_daily"),
            ("audience_metrics_daily", "SELECT COUNT(*), MAX(day) FROM public.audience_metrics_daily"),
            ("cross_platform_stories", "SELECT COUNT(*), MAX(origin_time) FROM public.cross_platform_stories"),
            ("cross_platform_url_links", "SELECT COUNT(*), MAX(origin_time) FROM public.cross_platform_url_links"),
            ("cross_platform_semantic_events", "SELECT COUNT(*), MAX(origin_time) FROM public.cross_platform_semantic_events"),
            ("entity_tracking_summary", "SELECT COUNT(*), MAX(post_date) FROM public.entity_tracking_summary"),
            ("entity_aggregate_rollup", "SELECT COUNT(*), MAX(max_date) FROM public.entity_aggregate_rollup"),
            ("entity_risk_profiles", "SELECT COUNT(*), MAX(calculated_at) FROM public.entity_risk_profiles"),
        ]
        for name, sql in checks:
            try:
                cnt, latest = conn.execute(text(sql)).fetchone()
                freshness[name] = {
                    "rows": int(cnt or 0),
                    "latest": latest.isoformat() if hasattr(latest, "isoformat") else (str(latest) if latest else None),
                }
            except Exception as exc:
                freshness[name] = {"error": str(exc)}

    return {
        "scheduler_enabled": os.getenv("SOCIALMON_ANALYTICS_ENABLED", "true").lower() in ("1", "true", "yes"),
        "fast_interval_seconds": max(30, int(os.getenv("SOCIALMON_ANALYTICS_FAST_INTERVAL_SEC", "60"))),
        "heavy_interval_minutes": max(2, int(os.getenv("SOCIALMON_ANALYTICS_HEAVY_INTERVAL_MIN", "5"))),
        "is_running": _LOCAL_RUN_LOCK.locked(),
        "last_runs": [
            {
                "stage": r[0],
                "status": r[1],
                "started_at": r[2].isoformat() if r[2] else None,
                "finished_at": r[3].isoformat() if r[3] else None,
                "duration_sec": r[4],
                "rows_affected": int(r[5] or 0),
                "error": r[6],
            }
            for r in runs
        ],
        "tables": freshness,
    }


async def analytics_scheduler_loop() -> None:
    """Two-tier background loop: 1-min fast incremental (posts/comments/metrics) + 5-min heavy (cross_platform/entities/risk)."""
    enabled = os.getenv("SOCIALMON_ANALYTICS_ENABLED", "true").lower() in ("1", "true", "yes")
    if not enabled:
        logger.info("Social Media analytics background scheduler disabled via SOCIALMON_ANALYTICS_ENABLED.")
        return

    fast_sec = max(30, int(os.getenv("SOCIALMON_ANALYTICS_FAST_INTERVAL_SEC", "60")))
    heavy_sec = max(120, int(os.getenv("SOCIALMON_ANALYTICS_HEAVY_INTERVAL_MIN", "5")) * 60)
    initial_delay = max(10, int(os.getenv("SOCIALMON_ANALYTICS_INITIAL_DELAY_SEC", "30")))
    logger.info(
        "Social Media analytics scheduler armed (initial delay=%ds, fast=%ds, heavy=%dm).",
        initial_delay, fast_sec, heavy_sec // 60,
    )
    await asyncio.sleep(initial_delay)

    last_heavy_ts = 0.0
    while True:
        now_mono = time.monotonic()
        run_heavy = (now_mono - last_heavy_ts) >= heavy_sec
        try:
            if run_heavy:
                res = await asyncio.to_thread(run_pipeline)
                last_heavy_ts = time.monotonic()
                logger.info("Scheduled heavy analytics cycle finished: %s (%.1fs)", res.get("status"), res.get("duration_sec", 0.0))
            else:
                res = await asyncio.to_thread(run_fast_cycle)
                logger.info("Scheduled fast analytics cycle finished: %s (%.1fs)", res.get("status"), res.get("duration_sec", 0.0))
        except Exception:
            logger.exception("Scheduled analytics pipeline cycle crashed")
        await asyncio.sleep(fast_sec)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Fortress SNSF Social Media Analytics & Risk Pipeline")
    parser.add_argument("--all", action="store_true", help="Run all analytics stages")
    parser.add_argument("--stage", choices=list(STAGE_ORDER), action="append", help="Run specific stage(s)")
    parser.add_argument("--full-entities", action="store_true", help="Full rebuild of entity_tracking_summary")
    parser.add_argument("--status", action="store_true", help="Print pipeline status and table freshness")
    args = parser.parse_args()

    # Load repo .env and env_aliases when invoked standalone via CLI
    try:
        from dotenv import load_dotenv
        from pathlib import Path
        repo_env = Path(__file__).resolve().parents[3] / ".env"
        if repo_env.exists():
            load_dotenv(repo_env)
        import env_aliases  # noqa: F401
    except Exception:
        pass

    if args.status:
        print(json.dumps(get_pipeline_status(), indent=2))
        return 0

    stages = args.stage if args.stage else (list(STAGE_ORDER) if args.all else list(STAGE_ORDER))
    result = run_pipeline(stages=stages, full_entities=args.full_entities)
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("status") in ("success", "skipped") else 1


if __name__ == "__main__":
    raise SystemExit(main())
