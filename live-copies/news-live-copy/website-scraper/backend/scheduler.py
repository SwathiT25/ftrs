# ## Changes
# - Renamed stop event to _scheduler_stop_event to prevent collision with queue manager.
# - Replaced datetime.utcnow() with datetime.now(timezone.utc).
# - Configured triggered SearchQuery to inherit ignore_robots setting from schedule configuration.

import time
import json
import threading
from datetime import datetime, timedelta, timezone
try:
    from zoneinfo import ZoneInfo
    KOLKATA_TZ = ZoneInfo("Asia/Kolkata")
except Exception:
    KOLKATA_TZ = timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")

from typing import Optional, Dict, Any, List
from sqlalchemy.orm import Session
from sqlalchemy import select, func, update
from sqlalchemy.exc import IntegrityError
import socket
import os
from backend.database import SessionLocal
from backend.models import SearchSchedule, SearchQuery, PipelineRun, ScheduledExecutionClaim

_scheduler_thread = None
_scheduler_stop_event = threading.Event()

IST_OFFSET = timedelta(hours=5, minutes=30)  # India Standard Time, UTC+5:30, no DST
DEFAULT_INTERVAL_HOURS = 8
INTERVAL_8H_FREQUENCIES = ("every_8_hours", "interval_8h", "8_hourly", "8h", "interval")
LEGACY_FIXED_FREQUENCIES = ("three_daily", "three_times_daily", "three_hourly", "every_3_hours", "twice_daily")
OVERLAP_GRACEFUL_WAIT_SECONDS = 45
OFFLINE_STALE_SKIP_MINUTES = 45
_scheduler_start_lock = threading.Lock()


def _to_utc_aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _resolve_interval_hours(frequency: str, config: Optional[dict] = None) -> int:
    if config and config.get("interval_hours") is not None:
        try:
            h = int(config["interval_hours"])
            if h >= 1:
                return h
        except Exception:
            pass
    freq = (frequency or "").strip().lower()
    if freq.startswith("every_") and freq.endswith("_hours"):
        mid = freq[len("every_"):-len("_hours")]
        if mid.isdigit() and int(mid) >= 1:
            return int(mid)
    return DEFAULT_INTERVAL_HOURS


def calculate_next_run(frequency: str, config: Optional[dict] = None, base_time: Optional[datetime] = None) -> datetime:
    """
    Calculates the next execution datetime strictly after base_time in Asia/Kolkata (IST),
    returning a UTC-aware datetime.

    For continuous interval schedules ('every_8_hours', etc., including migrated legacy
    multi-daily frequencies), calculates dynamically from `base_time` (+ `interval_hours`,
    default 8h) with NO hardcoded daily start times.
    """
    import calendar
    if config is None:
        config = {}
    base_utc = _to_utc_aware(base_time) or datetime.now(timezone.utc)
    base_ist = base_utc.astimezone(KOLKATA_TZ)

    freq = (frequency or "").strip().lower()
    hour = config.get("schedule_time_hour")
    minute = config.get("schedule_time_minute")

    # Continuous dynamic interval cadence (Asia/Kolkata, default 8 hours)
    if (
        freq in INTERVAL_8H_FREQUENCIES
        or freq in LEGACY_FIXED_FREQUENCIES
        or (freq.startswith("every_") and freq.endswith("_hours"))
    ):
        interval_hours = _resolve_interval_hours(freq, config)
        return (base_ist + timedelta(hours=interval_hours)).astimezone(timezone.utc)

    if freq == "hourly":
        return (base_ist + timedelta(hours=1)).astimezone(timezone.utc)

    # Fallback when no fixed hour/minute is configured
    if hour is None or minute is None:
        if freq == "daily":
            result_ist = base_ist + timedelta(days=1)
        elif freq == "weekly":
            result_ist = base_ist + timedelta(weeks=1)
        elif freq == "monthly":
            result_ist = base_ist + timedelta(days=30)
        else:
            result_ist = base_ist + timedelta(hours=DEFAULT_INTERVAL_HOURS)
        return result_ist.astimezone(timezone.utc)

    target_time_today = base_ist.replace(hour=hour, minute=minute, second=0, microsecond=0)

    if freq == "daily":
        result_ist = target_time_today if target_time_today > base_ist else target_time_today + timedelta(days=1)
        return result_ist.astimezone(timezone.utc)

    if freq == "weekly":
        weekday = config.get("schedule_time_weekday")  # 0=Sunday, 1=Monday ... 6=Saturday
        if weekday is None:
            result_ist = target_time_today if target_time_today > base_ist else target_time_today + timedelta(days=7)
            return result_ist.astimezone(timezone.utc)

        current_js_weekday = (base_ist.weekday() + 1) % 7
        days_to_add = (weekday - current_js_weekday + 7) % 7
        candidate = target_time_today + timedelta(days=days_to_add)
        result_ist = candidate if candidate > base_ist else candidate + timedelta(days=7)
        return result_ist.astimezone(timezone.utc)

    if freq == "monthly":
        day = config.get("schedule_time_day") or 1
        year = base_ist.year
        month = base_ist.month
        max_days = calendar.monthrange(year, month)[1]
        actual_day = min(day, max_days)

        candidate = base_ist.replace(year=year, month=month, day=actual_day, hour=hour, minute=minute, second=0, microsecond=0)
        if candidate > base_ist:
            return candidate.astimezone(timezone.utc)

        month += 1
        if month > 12:
            month = 1
            year += 1
        max_days = calendar.monthrange(year, month)[1]
        actual_day = min(day, max_days)
        result_ist = base_ist.replace(year=year, month=month, day=actual_day, hour=hour, minute=minute, second=0, microsecond=0)
        return result_ist.astimezone(timezone.utc)

    return (base_ist + timedelta(hours=DEFAULT_INTERVAL_HOURS)).astimezone(timezone.utc)


def _persist_schedule_anchor(schedule: SearchSchedule, cfg: dict, scheduled_start_utc: datetime) -> None:
    """Records the previous scheduled start time (UTC + Asia/Kolkata) inside config_json."""
    sched_utc = _to_utc_aware(scheduled_start_utc)
    sched_ist = sched_utc.astimezone(KOLKATA_TZ)
    updated_cfg = dict(cfg)
    updated_cfg["timezone"] = "Asia/Kolkata"
    if (schedule.frequency or "").strip().lower() in INTERVAL_8H_FREQUENCIES:
        updated_cfg["interval_hours"] = _resolve_interval_hours(schedule.frequency, updated_cfg)
    updated_cfg["last_scheduled_start_utc"] = sched_utc.isoformat()
    updated_cfg["last_scheduled_start_ist"] = sched_ist.isoformat()
    if not updated_cfg.get("anchor_time_utc"):
        updated_cfg["anchor_time_utc"] = sched_utc.isoformat()
        updated_cfg["anchor_time_ist"] = sched_ist.isoformat()
    schedule.config_json = json.dumps(updated_cfg)

def _trigger_trusted_sources_schedule(
    db: Session,
    schedule: SearchSchedule,
    config: dict,
    now_override: Optional[datetime] = None,
    scheduled_start_utc: Optional[datetime] = None,
) -> None:
    """New source_type ("trusted_sources") for the Trusted Sources
    Scheduler page. Fans out into ONE SearchQuery per DISTINCT resolved URL set,
    advances schedule.next_run dynamically from the previous scheduled start time
    (never hardcoded daily times), and records the anchor in config_json.
    """
    from backend.services import trusted_sources_config as config_svc

    config = dict(config)
    config.setdefault("engine", schedule.engine)
    query_kwargs_list = config_svc.build_search_query_kwargs_for_schedule(
        config, last_run=schedule.last_run, schedule_id=schedule.id
    )

    if not query_kwargs_list:
        print(f"[Scheduler] Trusted Sources schedule {schedule.id}: nothing to run this fire "
              f"(no enabled/matching keywords, or they resolved to zero enabled sources).")
    else:
        for kwargs in query_kwargs_list:
            db.add(SearchQuery(**kwargs))
        print(f"[Scheduler] Trusted Sources schedule {schedule.id}: created "
              f"{len(query_kwargs_list)} SearchQuery row(s) (one per distinct target-URL-set group).")

    now = _to_utc_aware(now_override) or datetime.now(timezone.utc)
    expected_run = _to_utc_aware(scheduled_start_utc) or _to_utc_aware(schedule.next_run) or now
    schedule.last_run = now

    # Always compute the next scheduled run dynamically from the previous scheduled start time
    next_candidate = calculate_next_run(schedule.frequency, config, expected_run)
    while next_candidate <= now:
        next_candidate = calculate_next_run(schedule.frequency, config, next_candidate)
    schedule.next_run = next_candidate
    _persist_schedule_anchor(schedule, config, expected_run)
    db.commit()


def trigger_scheduled_search(
    db: Session,
    schedule: SearchSchedule,
    now_override: Optional[datetime] = None,
    scheduled_start_utc: Optional[datetime] = None,
):
    """
    Creates a new pending SearchQuery based on schedule parameters and advances
    next_run dynamically from the previous scheduled start time.
    """
    try:
        config = json.loads(schedule.config_json)
    except Exception as e:
        print(f"Error reading configuration for schedule {schedule.id}: {e}")
        return

    source_type = config.get("source_type", "search")

    if source_type == "trusted_sources":
        _trigger_trusted_sources_schedule(
            db,
            schedule,
            config,
            now_override=now_override,
            scheduled_start_utc=scheduled_start_utc,
        )
        return

    direct_urls_value = config.get("direct_urls")
    keyword_value = schedule.keyword

    if source_type == "config":
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        urls_path = os.path.join(project_root, "config", "urls.json")
        try:
            with open(urls_path, "r", encoding="utf-8") as f:
                urls_data = json.load(f)
            direct_urls_value = "\n".join(
                e["url"] for e in urls_data.get("urls", [])
                if e.get("url", "").startswith("http")
            )
        except Exception as e:
            print(f"[Scheduler] Failed to load config/urls.json: {e}")
            direct_urls_value = ""

        if not keyword_value or keyword_value == "__config__":
            kw_path = os.path.join(project_root, "config", "keywords.json")
            try:
                with open(kw_path, "r", encoding="utf-8") as f:
                    kw_data = json.load(f)
                keyword_value = ",".join(
                    e["keyword"] for e in kw_data.get("keywords", [])
                    if e.get("keyword", "").strip()
                )
            except Exception as e:
                print(f"[Scheduler] Failed to load config/keywords.json: {e}")
                keyword_value = ""

        source_type = "direct"

    new_query = SearchQuery(
        keyword=keyword_value,
        match_type=config.get("match_type", "phrase"),
        case_sensitive=config.get("case_sensitive", False),
        exact_match=config.get("exact_match", False),
        domains_filter=json.dumps(config.get("domains_filter")) if config.get("domains_filter") else None,
        languages_filter=json.dumps(config.get("languages_filter")) if config.get("languages_filter") else None,
        engine=schedule.engine,
        source_type=source_type,
        direct_urls=direct_urls_value,
        ignore_robots=config.get("ignore_robots", False),
        proxy_url=config.get("proxy_url"),
        status="pending",
        schedule_id=schedule.id,
    )

    db.add(new_query)

    now = _to_utc_aware(now_override) or datetime.now(timezone.utc)
    expected_run = _to_utc_aware(scheduled_start_utc) or _to_utc_aware(schedule.next_run) or now
    schedule.last_run = now

    next_candidate = calculate_next_run(schedule.frequency, config, expected_run)
    while next_candidate <= now:
        next_candidate = calculate_next_run(schedule.frequency, config, next_candidate)
    schedule.next_run = next_candidate
    _persist_schedule_anchor(schedule, config, expected_run)

    db.commit()
    print(f"Triggered scheduled search query for keyword: '{schedule.keyword}' (Schedule ID: {schedule.id}, Next Run: {schedule.next_run})")


def _log_missed_slot(schedule_id, slot, reason: str, next_slot=None) -> None:
    """Records a missed schedule slot in raw.website_scraper_logs (own run_id, pipeline 'trusted_sources_scheduler') so the
    Monitoring dashboard can show it. Before this, a missed slot only reached stdout and the claims table. Never raises."""
    try:
        import uuid
        from backend.postgres_integration import write_pipeline_log
        rid = str(uuid.uuid4())
        write_pipeline_log(
            run_id=rid,
            pipeline_name="trusted_sources_scheduler",
            level="WARNING",
            message=f"[{rid[:8]}] trusted_sources_scheduler | SLOT MISSED slot={slot.isoformat() if slot else None} "
                    f"schedule_id={schedule_id} reason={reason} next={next_slot.isoformat() if next_slot else None}",
        )
    except Exception as log_err:
        print(f"[Scheduler] SLOT MISSED log write failed (swallowed): {log_err}", flush=True)


def scheduler_loop():
    """Background loop checking and triggering active schedules with singleton claim protection and graceful overlap preemption."""
    _last_reconcile = 0.0
    while not _scheduler_stop_event.is_set():
        db = SessionLocal()
        try:
            now = datetime.now(timezone.utc)
            due_schedules = db.scalars(select(SearchSchedule).where(
                SearchSchedule.active == True,
                SearchSchedule.next_run <= now
            )).all()

            for schedule in due_schedules:
                sched_next = _to_utc_aware(schedule.next_run)
                if sched_next is None or sched_next > now:
                    continue

                process_due_schedule(db, schedule, now)

        except Exception as e:
            print(f"Error in scheduler loop: {e}", flush=True)
        finally:
            db.close()

        # Every 10 min close runs that are RUNNING but whose crawl worker is gone (before: only once at start-up, so a run
        # orphaned mid-day stayed RUNNING and showed as stalled until the next restart). Active searches are left alone.
        if time.time() - _last_reconcile > 600:
            _last_reconcile = time.time()
            rdb = SessionLocal()
            try:
                from backend.queue_manager import reconcile_stale_pipeline_runs
                reconcile_stale_pipeline_runs(rdb, max_stale_seconds=1800)
            except Exception as rec_err:
                print(f"[Scheduler] periodic reconcile failed: {rec_err}", flush=True)
            finally:
                rdb.close()

        _scheduler_stop_event.wait(10.0)


def _advance_to_future_slot(
    schedule: SearchSchedule,
    cfg_obj: dict,
    ref_now: datetime,
    anchor_start: Optional[datetime] = None,
) -> datetime:
    """Computes the next canonical future slot strictly after ref_now while preserving interval phase."""
    ref_now = _to_utc_aware(ref_now) or datetime.now(timezone.utc)
    base = _to_utc_aware(anchor_start) or _to_utc_aware(schedule.next_run) or ref_now
    adv_candidate = calculate_next_run(schedule.frequency, cfg_obj, base)
    while adv_candidate <= ref_now:
        adv_candidate = calculate_next_run(schedule.frequency, cfg_obj, adv_candidate)
    return adv_candidate


def _upsert_slot_claim_status(
    db: Session, schedule_id: int, slot_time: datetime, status: str, claim_owner: str
) -> Optional[ScheduledExecutionClaim]:
    """Creates or updates a ScheduledExecutionClaim for (schedule_id, slot_time)."""
    slot_time = _to_utc_aware(slot_time)
    existing = db.scalars(
        select(ScheduledExecutionClaim).where(
            ScheduledExecutionClaim.schedule_id == schedule_id,
            ScheduledExecutionClaim.scheduled_for.in_([slot_time, slot_time.replace(tzinfo=None)]),
        )
    ).first()
    if existing is not None:
        if existing.status not in ("EXECUTED",):
            existing.status = status
            existing.claimed_by = claim_owner
        return existing
    claim = ScheduledExecutionClaim(
        schedule_id=schedule_id,
        scheduled_for=slot_time,
        claimed_by=claim_owner,
        status=status,
    )
    db.add(claim)
    return claim


def _count_active_scraper_work(db: Session) -> Dict[str, Any]:
    """Inspects DB + OS process lock to check whether any scraper run is currently executing."""
    from backend.queue_manager import is_scraper_process_locked

    db.expire_all()
    running_runs = db.scalars(
        select(PipelineRun).where(PipelineRun.status == "RUNNING")
    ).all()
    processing_queries = db.scalars(
        select(SearchQuery).where(SearchQuery.status == "processing")
    ).all()
    pending_queries = db.scalars(
        select(SearchQuery).where(SearchQuery.status == "pending")
    ).all()
    os_locked = is_scraper_process_locked()
    return {
        "running_runs": running_runs,
        "processing_queries": processing_queries,
        "pending_queries": pending_queries,
        "os_locked": os_locked,
        "busy": bool(running_runs or processing_queries or pending_queries or os_locked),
    }


def process_due_schedule(db: Session, schedule: SearchSchedule, now: datetime) -> str:
    """
    Evaluates a single due SearchSchedule at `now` (UTC-aware) with single-process
    locking, phase-preserving restart recovery, and graceful boundary preemption:
      1. If multiple full intervals elapsed while the server was down, advances step-by-step
         by exact interval increments (e.g., +8h in Asia/Kolkata), marking missed cycles.
      2. If a previous scraper run is still active when the due boundary arrives, requests a
         graceful stop (saving checkpoints, CrawledURL rows, PipelineRunSite states, and
         PostgreSQL sync), waits cleanly for completion, and ensures only ONE scraper
         process executes at a time before dispatching the newly due cycle.
      3. Advances next_run dynamically from the due scheduled start time (`expected_run + 8h`)
         so cycles stay anchored cleanly without drift or hardcoded clock times.
    """
    from backend.queue_manager import request_job_stop

    if schedule.next_run is None:
        return "NO_NEXT_RUN"
    sched_next = _to_utc_aware(schedule.next_run)
    now = _to_utc_aware(now) or datetime.now(timezone.utc)
    if sched_next > now:
        return "NOT_DUE"

    cfg_obj = {}
    try:
        cfg_obj = json.loads(schedule.config_json) if schedule.config_json else {}
    except Exception:
        pass

    claim_owner = f"{socket.gethostname()}:pid{os.getpid()}:t{threading.get_ident()}"
    interval_hours = _resolve_interval_hours(schedule.frequency, cfg_obj)

    # 1. Catch up across >1 full missed interval (server downtime / multi-cycle overrun)
    following_slot = calculate_next_run(schedule.frequency, cfg_obj, sched_next)
    if now >= following_slot:
        curr_slot = sched_next
        while True:
            next_after_curr = calculate_next_run(schedule.frequency, cfg_obj, curr_slot)
            if now >= next_after_curr:
                _upsert_slot_claim_status(db, schedule.id, curr_slot, "MISSED", f"{claim_owner}:superseded")
                _log_missed_slot(schedule.id, curr_slot, "superseded", next_after_curr)
                print(
                    f"[Scheduler] Slot {curr_slot} superseded by {next_after_curr}. Marking MISSED while preserving {interval_hours}h phase.",
                    flush=True,
                )
                curr_slot = next_after_curr
            else:
                break
        schedule.next_run = curr_slot
        _persist_schedule_anchor(schedule, cfg_obj, curr_slot)
        db.commit()
        sched_next = curr_slot
        following_slot = calculate_next_run(schedule.frequency, cfg_obj, sched_next)

    # Refresh cfg_obj in case _persist_schedule_anchor updated it
    try:
        cfg_obj = json.loads(schedule.config_json) if schedule.config_json else cfg_obj
    except Exception:
        pass

    existing_claim = db.scalars(
        select(ScheduledExecutionClaim).where(
            ScheduledExecutionClaim.schedule_id == schedule.id,
            ScheduledExecutionClaim.scheduled_for.in_([sched_next, sched_next.replace(tzinfo=None)]),
        )
    ).first()

    if existing_claim is not None and existing_claim.status in ("EXECUTED", "CLAIMED", "MISSED", "SKIPPED"):
        adv_candidate = _advance_to_future_slot(schedule, cfg_obj, now, anchor_start=sched_next)
        schedule.next_run = adv_candidate
        _persist_schedule_anchor(schedule, cfg_obj, sched_next)
        db.commit()
        return "ALREADY_FINALIZED"

    # 2. Enforce singleton execution & gracefully preempt any previous active scraper run at due boundary
    active_state = _count_active_scraper_work(db)
    if active_state["busy"]:
        preempt_reason = (
            f"Gracefully stopped at scheduled {interval_hours}h boundary "
            f"({sched_next.astimezone(KOLKATA_TZ).strftime('%d-%b-%Y %I:%M %p IST')}); saving progress and checkpoints."
        )
        _upsert_slot_claim_status(db, schedule.id, sched_next, "DEFERRED", f"{claim_owner}:preempting")
        for q in active_state["processing_queries"]:
            q.status_message = preempt_reason[:500]
        # Cancel stale unstarted pending queries from older cycles so they don't run before the new cycle
        for pq in active_state["pending_queries"]:
            pq_created = _to_utc_aware(pq.created_at)
            if pq.schedule_id == schedule.id and (pq_created is None or pq_created < sched_next - timedelta(minutes=2)):
                pq.status = "aborted"
                pq.status_message = preempt_reason[:500]
        db.commit()

        for q in active_state["processing_queries"]:
            request_job_stop(q.id, reason=preempt_reason)
        for run_row in active_state["running_runs"]:
            if run_row.search_id and all(q.id != run_row.search_id for q in active_state["processing_queries"]):
                request_job_stop(run_row.search_id, reason=preempt_reason)

        wait_budget = float(cfg_obj.get("_preempt_wait_seconds", OVERLAP_GRACEFUL_WAIT_SECONDS))
        deadline = time.monotonic() + max(0.0, wait_budget)
        while time.monotonic() < deadline and not _scheduler_stop_event.is_set():
            if _scheduler_stop_event.wait(0.5):
                break
            active_state = _count_active_scraper_work(db)
            if not active_state["busy"]:
                break

        active_state = _count_active_scraper_work(db)
        if active_state["busy"]:
            print(
                f"[Scheduler] Waiting for previous scraper run to finish graceful checkpoint & sync "
                f"before dispatching slot {sched_next} for schedule {schedule.id}.",
                flush=True,
            )
            return "STOPPING_PREVIOUS"

        # Refresh claim after wait
        existing_claim = db.scalars(
            select(ScheduledExecutionClaim).where(
                ScheduledExecutionClaim.schedule_id == schedule.id,
                ScheduledExecutionClaim.scheduled_for.in_([sched_next, sched_next.replace(tzinfo=None)]),
            )
        ).first()

    # 3. Cold-start / offline overdue check (only when NOT held by graceful preemption of a live run)
    is_held_claim = existing_claim is not None and existing_claim.status in ("DEFERRED", "PREEMPTING")
    if not is_held_claim and sched_next < now - timedelta(minutes=OFFLINE_STALE_SKIP_MINUTES):
        _upsert_slot_claim_status(db, schedule.id, sched_next, "MISSED", f"{claim_owner}:offline_overdue")
        adv_candidate = _advance_to_future_slot(schedule, cfg_obj, now, anchor_start=sched_next)
        _log_missed_slot(schedule.id, sched_next, "offline_overdue", adv_candidate)
        print(
            f"[Scheduler] Slot {sched_next} missed while offline (>{OFFLINE_STALE_SKIP_MINUTES}m past due, now={now}). "
            f"Advancing schedule {schedule.id} cleanly to next phase slot {adv_candidate}.",
            flush=True,
        )
        schedule.next_run = adv_candidate
        _persist_schedule_anchor(schedule, cfg_obj, sched_next)
        db.commit()
        return "MISSED_OFFLINE_OVERDUE"

    # 4. Atomic singleton claim & dispatch (CAS if transitioning from DEFERRED, else INSERT)
    if existing_claim is not None and existing_claim.status == "DEFERRED":
        cas_res = db.execute(
            update(ScheduledExecutionClaim)
            .where(
                ScheduledExecutionClaim.id == existing_claim.id,
                ScheduledExecutionClaim.status == "DEFERRED",
            )
            .values(status="CLAIMED", claimed_by=claim_owner)
        )
        db.commit()
        if (cas_res.rowcount or 0) != 1:
            return "ALREADY_CLAIMED"
        db.refresh(existing_claim)
        claim = existing_claim
    else:
        claim = ScheduledExecutionClaim(
            schedule_id=schedule.id,
            scheduled_for=sched_next,
            claimed_by=claim_owner,
            status="CLAIMED",
        )
        try:
            db.add(claim)
            db.commit()
        except IntegrityError:
            db.rollback()
            print(f"[Scheduler] Slot {sched_next} for schedule {schedule.id} already claimed by another instance. Skipping.", flush=True)
            return "ALREADY_CLAIMED"
        except Exception as claim_err:
            db.rollback()
            print(f"[Scheduler] Failed to register claim for slot {sched_next}: {claim_err}", flush=True)
            return "CLAIM_ERROR"

    try:
        trigger_scheduled_search(db, schedule, now_override=now, scheduled_start_utc=sched_next)
        claim.status = "EXECUTED"
        db.commit()
        return "DISPATCHED"
    except Exception as trig_err:
        print(f"[Scheduler] Failed to trigger schedule {schedule.id}: {trig_err}", flush=True)
        claim.status = "FAILED"
        db.commit()
        return "FAILED"


def ensure_automatic_trusted_sources_schedule(db: Session) -> SearchSchedule:
    """Ensures a single automatic Trusted Sources schedule exists running on a dynamic
    continuous 8-hour interval in Asia/Kolkata.

    - Migrates any legacy three_daily / three_hourly / twice_daily schedule cleanly
      to `every_8_hours` while preserving active/paused status.
    - Deactivates any duplicate automatic Trusted Sources schedules so two schedulers
      can never fire duplicate runs.
    - On subsequent server restarts, preserves `next_run` (or steps forward dynamically
      by +8h from the persisted anchor) instead of resetting the schedule.
    """
    primary = db.scalars(select(SearchSchedule).where(
        (SearchSchedule.id == 155) | (SearchSchedule.keyword == "trusted_sources:automatic")
    )).first()

    if primary is None:
        all_scheds = db.scalars(select(SearchSchedule).order_by(SearchSchedule.id.asc())).all()
        for s in all_scheds:
            try:
                cfg = json.loads(s.config_json or "{}")
                if cfg.get("source_type") == "trusted_sources":
                    primary = s
                    break
            except Exception:
                continue

    now = datetime.now(timezone.utc)

    if primary is not None:
        # Deactivate any other duplicate automatic schedules so two schedulers never conflict
        all_active = db.scalars(select(SearchSchedule).where(
            SearchSchedule.active == True,
            SearchSchedule.id != primary.id,
        )).all()
        deactivated_dups = 0
        for dup in all_active:
            try:
                d_cfg = json.loads(dup.config_json or "{}")
            except Exception:
                d_cfg = {}
            is_auto_dup = (
                dup.keyword == "trusted_sources:automatic"
                or dup.frequency in LEGACY_FIXED_FREQUENCIES
                or (d_cfg.get("source_type") == "trusted_sources" and d_cfg.get("mode") == "full_dump" and not d_cfg.get("source_ids"))
            )
            if is_auto_dup:
                dup.active = False
                deactivated_dups += 1
        if deactivated_dups:
            db.commit()
            print(f"[Scheduler] Deactivated {deactivated_dups} duplicate automatic schedule(s).", flush=True)

        cfg = {}
        try:
            cfg = json.loads(primary.config_json or "{}")
        except Exception:
            cfg = {}

        needs_migration = (
            primary.frequency in LEGACY_FIXED_FREQUENCIES
            or primary.frequency not in INTERVAL_8H_FREQUENCIES
            or not cfg.get("migrated_to_8h")
        )
        if needs_migration:
            cfg["source_type"] = "trusted_sources"
            cfg["frequency"] = "every_8_hours"
            cfg["interval_hours"] = DEFAULT_INTERVAL_HOURS
            cfg["timezone"] = "Asia/Kolkata"
            cfg["migrated_to_8h"] = True

            # Initial 2:00 PM IST handoff anchor on migration day (2026-11-26 14:00+05:30)
            # stepping dynamically by +8h if started later so restarts stay phase-locked.
            initial_anchor_utc = datetime(2026, 11, 26, 14, 0, 0, tzinfo=KOLKATA_TZ).astimezone(timezone.utc)
            cutoff = now - timedelta(minutes=OFFLINE_STALE_SKIP_MINUTES)
            while initial_anchor_utc <= cutoff:
                initial_anchor_utc = calculate_next_run("every_8_hours", cfg, initial_anchor_utc)

            cfg["anchor_time_utc"] = initial_anchor_utc.isoformat()
            cfg["anchor_time_ist"] = initial_anchor_utc.astimezone(KOLKATA_TZ).isoformat()
            primary.frequency = "every_8_hours"
            primary.next_run = initial_anchor_utc
            primary.config_json = json.dumps(cfg)
            db.commit()
            db.refresh(primary)
            print(
                f"[Scheduler] Migrated Schedule ID {primary.id} to dynamic 8-hour interval "
                f"(Asia/Kolkata, next_run={initial_anchor_utc.astimezone(KOLKATA_TZ).isoformat()}).",
                flush=True,
            )
        elif primary.next_run is None:
            # Repair missing next_run without resetting schedule phase
            anchor_raw = cfg.get("last_scheduled_start_utc") or cfg.get("anchor_time_utc")
            anchor_dt = None
            if anchor_raw:
                try:
                    anchor_dt = _to_utc_aware(datetime.fromisoformat(anchor_raw))
                except Exception:
                    anchor_dt = None
            primary.next_run = _advance_to_future_slot(primary, cfg, now - timedelta(minutes=OFFLINE_STALE_SKIP_MINUTES), anchor_start=anchor_dt)
            db.commit()

        return primary

    # Create new dynamic 8-hour automatic schedule if none existed (starts inactive/paused)
    config = {
        "source_type": "trusted_sources",
        "frequency": "every_8_hours",
        "interval_hours": DEFAULT_INTERVAL_HOURS,
        "timezone": "Asia/Kolkata",
        "migrated_to_8h": True,
        "mode": "full_dump",
        "source_ids": [],
        "keyword_ids": [],
        "incremental": True,
        "engine": "fast",
        "match_type": "phrase",
        "case_sensitive": False,
        "exact_match": False,
        "ignore_robots": False,
        "active": False,
    }
    next_run = calculate_next_run("every_8_hours", config, now)
    config["anchor_time_utc"] = next_run.isoformat()
    config["anchor_time_ist"] = next_run.astimezone(KOLKATA_TZ).isoformat()
    new_sched = SearchSchedule(
        keyword="trusted_sources:automatic",
        frequency="every_8_hours",
        engine="fast",
        active=False,
        config_json=json.dumps(config),
        next_run=next_run,
        last_run=None,
    )
    db.add(new_sched)
    db.commit()
    db.refresh(new_sched)
    print(f"[Scheduler] Initialized dynamic 8-hour Trusted Sources schedule (ID: {new_sched.id}, next_run: {next_run})", flush=True)
    return new_sched


def start_scheduler():
    """Starts the scheduler background thread."""
    global _scheduler_thread
    try:
        init_db_session = SessionLocal()
        ensure_automatic_trusted_sources_schedule(init_db_session)
        try:
            from backend.queue_manager import reconcile_stale_pipeline_runs
            reconcile_stale_pipeline_runs(init_db_session, max_stale_seconds=900)
        except Exception as rec_err:
            print(f"[Scheduler] Failed to reconcile stale runs: {rec_err}")
        init_db_session.close()
    except Exception as e:
        print(f"[Scheduler] Failed to ensure automatic schedule on start: {e}")

    with _scheduler_start_lock:
        if _scheduler_thread is None or not _scheduler_thread.is_alive():
            _scheduler_stop_event.clear()
            _scheduler_thread = threading.Thread(target=scheduler_loop, name="SchedulerThread", daemon=True)
            _scheduler_thread.start()
            print("Scheduler Thread started successfully.", flush=True)


def stop_scheduler():
    """Stops the scheduler background thread."""
    global _scheduler_thread
    _scheduler_stop_event.set()
    if _scheduler_thread:
        _scheduler_thread.join(timeout=10)
        _scheduler_thread = None
        print("Scheduler Thread stopped.")
