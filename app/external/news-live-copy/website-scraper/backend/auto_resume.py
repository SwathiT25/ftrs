"""
backend/auto_resume.py

Automatic resume of a scheduled crawl that was killed mid-run (process crash such as the
2026-12-02 / 2026-12-03 lxml heap-corruption aborts, or any restart during a run).

At startup, backend/main.py::recover_stuck_jobs() marks the interrupted SearchQuery as failed
and the pipeline run's in-flight sites as FAILED ("Crawl worker timed out or disconnected...").
Before this module, every site that had not been reached stayed unprocessed until the next
scheduled slot (up to 8h of idle time).  Now a NEW pending SearchQuery is queued for exactly the
sites that were not reached / were in flight, so the queue worker finishes the job right after
startup.  The per-site incremental window (last success - 6h) is unchanged, so nothing is
fetched twice or skipped.

Safety:
  * only scheduled jobs (schedule_id set) younger than KS_AUTO_RESUME_MAX_AGE_HOURS (default 8);
  * a resume job is itself never resumed (status_message "retry_parent:<run_id>") ->
    at most one extra attempt per run, so a site that deterministically kills the process
    cannot cause a crash loop;
  * kill switch: KS_AUTO_RESUME=false in .env.
"""
import os
from datetime import datetime, timedelta, timezone
from typing import List

from sqlalchemy import select

MARKER = "retry_parent:"  # existing child-recovery-run convention: the new run is shown under the parent run
_CRASH_MSG = "Crawl worker timed out or disconnected"


def _env_bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() not in ("0", "false", "no", "off")


def _aware(dt):
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def resume_interrupted_jobs(job_ids: List[int], db) -> int:
    """Queue a resume SearchQuery for each interrupted scheduled job. Returns how many were queued."""
    if not job_ids or not _env_bool("KS_AUTO_RESUME", True):
        return 0
    from backend.models import PipelineRun, PipelineRunSite, SearchQuery
    from backend.url_classifier import bare_domain

    max_age = timedelta(hours=float(os.getenv("KS_AUTO_RESUME_MAX_AGE_HOURS", "8")))
    now = datetime.now(timezone.utc)
    queued = 0
    for jid in job_ids:
        try:
            job = db.get(SearchQuery, jid)
            if job is None or not job.schedule_id:
                continue
            created = _aware(job.created_at)
            if created is not None and now - created > max_age:
                continue
            if (job.status_message or "").startswith(MARKER):
                continue  # never resume a resume
            seeds = [u.strip() for u in (job.direct_urls or "").split("\n") if u.strip()]
            if not seeds:
                continue
            done = {}
            run = db.scalars(select(PipelineRun).where(PipelineRun.search_id == jid)).first()
            if run is None:
                continue
            # one resume per parent run
            if db.scalars(select(SearchQuery.id).where(SearchQuery.status_message == f"{MARKER}{run.run_id}")).first():
                continue
            if run is not None:
                for s in db.scalars(select(PipelineRunSite).where(PipelineRunSite.run_id == run.run_id)).all():
                    done[bare_domain(s.domain)] = s
            todo = []
            for u in dict.fromkeys(seeds):
                site = done.get(bare_domain(u))
                if site is None:
                    todo.append(u)  # never reached
                elif site.status == "RUNNING" or (
                    site.status == "FAILED" and (site.error_message or "").startswith(_CRASH_MSG)
                ):
                    todo.append(u)  # was in flight when the process died
            if not todo:
                continue
            db.add(SearchQuery(
                keyword=job.keyword,
                match_type=job.match_type,
                case_sensitive=job.case_sensitive,
                exact_match=job.exact_match,
                domains_filter=job.domains_filter,
                languages_filter=job.languages_filter,
                date_range_start=job.date_range_start,
                date_range_end=job.date_range_end,
                engine=job.engine,
                source_type=job.source_type,
                direct_urls="\n".join(todo),
                ignore_robots=job.ignore_robots,
                proxy_url=job.proxy_url,
                status="pending",
                schedule_id=job.schedule_id,
                status_message=f"{MARKER}{run.run_id}",  # shown as a child recovery run of the interrupted run
            ))
            db.commit()
            queued += 1
            print(f"[AutoResume] Queued resume of search {jid}: {len(todo)} of {len(seeds)} site(s).")
        except Exception as e:
            db.rollback()
            print(f"[AutoResume] Skipped search {jid}: {e}")
    return queued
