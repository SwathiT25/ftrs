"""
backend/pipeline_logger.py

Structured pipeline-run logging + stats persistence (app.md, Phase 1).

A "pipeline run" is one process_search_query() invocation, from either the
live queue worker or tools/verify_site.py (app.md AD-1). Every run writes
to a month-partitioned log file under logs/<YYYY>/<MM>/, a row in the
pipeline_runs DB table, per-domain rows in pipeline_run_sites, and detailed
events in the configured PostgreSQL schema's website_scraper_logs table.

This module is intentionally self-contained and defensive: nothing in here
may ever raise into the caller. A crawl must complete successfully even if
logging is fully broken (disk full, DB unreachable, etc.) -- see _safe()
and AD-12 in app.md. It also does not import queue_manager.py or crawler.py
and is not imported at module scope by anything crawl-critical, so it can
be edited freely without touching crawl/discovery/extraction logic.
"""
import contextvars
import json
import logging
import os
import socket
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

# ---------------------------------------------------------------------------
# Configuration (KS_* convention, see app.md 6.8)
# ---------------------------------------------------------------------------

def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


REPO_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = Path(os.environ.get("KS_PIPELINE_LOG_DIR", str(REPO_ROOT / "logs")))
LOG_ENABLED = _env_bool("KS_PIPELINE_LOG_ENABLED", True)
DB_LOG_ENABLED = _env_bool("KS_PIPELINE_DB_LOG_ENABLED", True)
RAW_DB_LOG_ENABLED = _env_bool("KS_PIPELINE_RAW_DB_LOG_ENABLED", True)
LOG_FILENAME = "TrustedSources.log"  # fixed name inside each <YYYY>/<MM>/ folder

# Ambient-run guard: lets tools/verify_site.py's outer "verify_site" run
# absorb the "crawl" run that process_search_query() opens internally when
# called synchronously from the same thread, instead of double-counting
# (app.md 6.7). contextvars are per-thread here since verify_site.py calls
# process_search_query() directly, not via a new thread.
_ACTIVE_RUN: "contextvars.ContextVar[Optional[PipelineRunLogger]]" = contextvars.ContextVar(
    "keywordscout_active_pipeline_run", default=None
)

_TERMINAL_STATUSES = {"SUCCESS", "PARTIAL_SUCCESS", "FAILED", "ABORTED"}


def _safe(fn):
    """Runs fn(), swallowing and reporting (not raising) any exception.
    Logging must never break a crawl -- app.md AD-12."""
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - intentionally broad, see docstring
        try:
            print(f"[PipelineLogger] internal error (swallowed): {type(exc).__name__}: {exc}", file=sys.stderr)
        except Exception:
            pass
        return None


def _month_log_path(when: Optional[datetime] = None) -> Path:
    when = when or datetime.now(timezone.utc)
    month_dir = LOG_DIR / when.strftime("%Y") / when.strftime("%m")
    month_dir.mkdir(parents=True, exist_ok=True)
    return month_dir / LOG_FILENAME


def map_exception(exc: BaseException) -> str:
    """Buckets an exception into a short, human-readable label so
    error_summary aggregates into a handful of readable counts instead of
    one distinct entry per traceback (app.md 6.6)."""
    name = type(exc).__name__
    msg = str(exc).lower()
    module = type(exc).__module__ or ""

    if "sslerror" in name.lower():
        return "SSL certificate verification failed"
    if name in ("ConnectTimeout", "ReadTimeout", "Timeout") or "timed out" in msg:
        return "Network timeout"
    if name == "ConnectionError" or "connection" in name.lower() and "database" not in module.lower():
        return "Host unreachable"
    if "cf-mitigated" in msg or "challenge-platform" in msg or "cloudflare" in msg:
        return "Blocked by WAF / Cloudflare challenge"
    if " 403" in f" {msg}" or "forbidden" in msg:
        return "Blocked by WAF / Cloudflare challenge"
    if " 429" in f" {msg}" or "rate limit" in msg:
        return "Rate limited"
    if "operationalerror" in name.lower():
        if "locked" in msg:
            return "Database locked"
        return "Database connection failed"
    if "watchdog" in msg and "timeout" in msg:
        return "Crawl task watchdog timeout"
    return name


class PipelineRunLogger:
    """One instance per pipeline run. See module docstring."""

    def __init__(
        self,
        pipeline_name: str,
        search_id: Optional[int] = None,
        schedule_id: Optional[int] = None,
        trigger: str = "manual",
        batch_id: Optional[str] = None,
    ):
        self.pipeline_name = pipeline_name
        self.search_id = search_id
        self.schedule_id = schedule_id
        self.trigger = trigger
        self.batch_id = batch_id or os.environ.get("KS_PIPELINE_BATCH_ID") or None
        self.run_id = str(uuid.uuid4())

        self._lock = threading.Lock()
        self._counters: Dict[str, int] = {}
        self._warning_summary: Dict[str, int] = {}
        self._error_summary: Dict[str, int] = {}
        self._keyword_stats: Dict[str, int] = {}
        self._sites: Dict[str, Dict[str, Any]] = {}  # domain -> row dict

        self._logger: Optional[logging.Logger] = None
        self._handler: Optional[logging.FileHandler] = None
        self._log_path: Optional[Path] = None
        self._started = False
        self._finished = False

        # Set only when this run absorbs into an already-active ambient run
        # (nested process_search_query() call from verify_site.py).
        self._delegate: Optional["PipelineRunLogger"] = None
        self._token = None  # contextvars.Token from setting the ambient var

    # -- internal: file logger lifecycle --------------------------------

    def _open_logger(self) -> None:
        if not LOG_ENABLED:
            return
        self._log_path = _month_log_path()
        logger = logging.getLogger(f"keywordscout.pipeline.{self.run_id}")
        logger.setLevel(logging.INFO)
        logger.propagate = False  # keep out of main.py's console root handler
        if not logger.handlers:
            handler = logging.FileHandler(self._log_path, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s"))
            logger.addHandler(handler)
            self._handler = handler
        self._logger = logger

    def _close_logger(self) -> None:
        if self._logger is None:
            return
        for h in list(self._logger.handlers):
            try:
                h.flush()
                h.close()
            except Exception:
                pass
            self._logger.removeHandler(h)
        self._logger = None
        self._handler = None

    def _write(self, level: int, message: str) -> None:
        prefix = f"[{self.run_id[:8]}] {self.pipeline_name} | "
        rendered_message = prefix + message
        if self._logger is not None:
            self._logger.log(level, rendered_message)
        if RAW_DB_LOG_ENABLED:
            try:
                from backend.postgres_integration import write_pipeline_log

                write_pipeline_log(
                    run_id=self.run_id,
                    pipeline_name=self.pipeline_name,
                    level=logging.getLevelName(level),
                    message=rendered_message,
                )
            except Exception as db_exc:
                print(f"[PipelineLogger] PostgreSQL event write failed (swallowed): "
                      f"{type(db_exc).__name__}: {db_exc}", file=sys.stderr)

    # -- counters ---------------------------------------------------------

    def incr(self, field: str, n: int = 1) -> None:
        """Silent, lock-guarded counter increment. Never logs -- use this in
        hot/concurrent paths (app.md 6.5)."""
        if self._delegate is not None:
            self._delegate.incr(field, n)
            return
        with self._lock:
            self._counters[field] = self._counters.get(field, 0) + n

    def _get(self, field: str) -> int:
        with self._lock:
            return self._counters.get(field, 0)

    # -- lifecycle ----------------------------------------------------

    def start(self, sites_total: int = 0, keywords_total: int = 0) -> "PipelineRunLogger":
        ambient = _ACTIVE_RUN.get()
        if ambient is not None and ambient is not self:
            self._delegate = ambient
            self._started = True
            return self

        def _do():
            self._token = _ACTIVE_RUN.set(self)
            self._open_logger()
            self._counters["sites_total"] = sites_total
            self._counters["keywords_total"] = keywords_total
            self._start_time = datetime.now(timezone.utc)
            self._write(
                logging.INFO,
                "=" * 70 + "\n" + "PIPELINE STARTED\n" + "=" * 70 + "\n"
                f"Pipeline    : {self.pipeline_name}\n"
                f"Run ID      : {self.run_id}\n"
                f"Trigger     : {self.trigger}\n"
                f"Search ID   : {self.search_id}\n"
                f"Batch ID    : {self.batch_id}\n"
                f"Host / PID  : {socket.gethostname()} / {os.getpid()}\n"
                f"Sites       : {sites_total}\n"
                f"Keywords    : {keywords_total}\n"
                f"Started     : {self._start_time.isoformat()}",
            )
            # Own try/except, same reasoning as _finish(): self._started
            # must be set (and the ambient-run contextvar must already be
            # set by this point) regardless of whether the DB insert
            # succeeds, or a DB outage at start() would leave a run that
            # never got created but that finish_*() still has to reason
            # about correctly.
            if DB_LOG_ENABLED:
                try:
                    from backend.database import SessionLocal
                    from backend.models import PipelineRun

                    db = SessionLocal()
                    try:
                        row = PipelineRun(
                            run_id=self.run_id,
                            batch_id=self.batch_id,
                            pipeline_name=self.pipeline_name,
                            trigger=self.trigger,
                            search_id=self.search_id,
                            schedule_id=self.schedule_id,
                            host=socket.gethostname(),
                            pid=os.getpid(),
                            status="RUNNING",
                            sites_total=sites_total,
                            keywords_total=keywords_total,
                            log_file=str(self._log_path.relative_to(REPO_ROOT)) if self._log_path else None,
                        )
                        db.add(row)
                        db.commit()
                    finally:
                        db.close()
                except Exception as db_exc:
                    print(f"[PipelineLogger] DB write failed at start (swallowed): "
                          f"{type(db_exc).__name__}: {db_exc}", file=sys.stderr)
            self._started = True

        _safe(_do)
        return self

    def site_start(
        self,
        domain: str,
        seed_url: Optional[str] = None,
        source_id: Optional[int] = None,
        batch_number: Optional[int] = None,
        batch_name: Optional[str] = None,
        site_timeout_sec: Optional[int] = None,
    ) -> None:
        if self._delegate is not None:
            self._delegate.site_start(
                domain, seed_url, source_id,
                batch_number=batch_number,
                batch_name=batch_name,
                site_timeout_sec=site_timeout_sec,
            )
            return

        def _do():
            now = datetime.now(timezone.utc)
            with self._lock:
                self._sites[domain] = {
                    "domain": domain,
                    "seed_url": seed_url,
                    "source_id": source_id,
                    "batch_number": batch_number,
                    "batch_name": batch_name,
                    "site_timeout_sec": site_timeout_sec,
                    "started_at": now,
                    "status": "RUNNING",
                    "failure_class": None,
                    "reason_summary": None,
                    "urls_discovered": 0,
                    "urls_crawled": 0,
                    "urls_matched": 0,
                    "urls_failed": 0,
                    "articles_stored": 0,
                    "new_articles_count": 0,
                    "updated_articles_count": 0,
                    "duplicate_urls_count": 0,
                    "adapter_used": None,
                    "transport_notes": None,
                    "keyword_matches": {},
                    "error_message": None,
                }
            self._write(logging.INFO, f"SITE START {domain}")

            if DB_LOG_ENABLED:
                try:
                    from backend.database import SessionLocal
                    from backend.models import PipelineRunSite
                    from sqlalchemy import select

                    db = SessionLocal()
                    try:
                        site_row = db.scalars(
                            select(PipelineRunSite).where(
                                PipelineRunSite.run_id == self.run_id,
                                PipelineRunSite.domain == domain,
                            )
                        ).first()
                        if site_row is None:
                            site_row = PipelineRunSite(
                                run_id=self.run_id,
                                domain=domain,
                                seed_url=seed_url,
                                source_id=source_id,
                                batch_number=batch_number,
                                batch_name=batch_name,
                                site_timeout_sec=site_timeout_sec,
                                status="RUNNING",
                                started_at=now,
                                finished_at=None,
                                duration_seconds=None,
                            )
                            db.add(site_row)
                        else:
                            site_row.seed_url = seed_url or site_row.seed_url
                            site_row.source_id = source_id or site_row.source_id
                            if batch_number is not None:
                                site_row.batch_number = batch_number
                            if batch_name is not None:
                                site_row.batch_name = batch_name
                            if site_timeout_sec is not None:
                                site_row.site_timeout_sec = site_timeout_sec
                            site_row.status = "RUNNING"
                            site_row.started_at = now
                            site_row.finished_at = None
                            site_row.duration_seconds = None
                        db.commit()
                    finally:
                        db.close()
                except Exception as db_exc:
                    print(f"[PipelineLogger] DB write failed at site_start (swallowed): "
                          f"{type(db_exc).__name__}: {db_exc}", file=sys.stderr)

        _safe(_do)

    def reset_site_timer(self, domain: str) -> None:
        """Restart ONLY the in-memory duration clock of an already-recorded site (used by the catch-up pass).

        No DB write and no status change, so the stored row stays exactly as the first pass left it until the
        catch-up has a result to record."""
        if self._delegate is not None:
            self._delegate.reset_site_timer(domain)
            return
        with self._lock:
            row = self._sites.get(domain)
            if row is not None:
                row["started_at"] = datetime.now(timezone.utc)

    def site_finish(
        self,
        domain: str,
        status: str = "SUCCESS",
        urls_discovered: int = 0,
        urls_crawled: int = 0,
        urls_matched: int = 0,
        urls_failed: int = 0,
        articles_stored: int = 0,
        adapter_used: Optional[str] = None,
        transport_notes: Optional[str] = None,
        keyword_matches: Optional[Dict[str, int]] = None,
        error_message: Optional[str] = None,
        batch_number: Optional[int] = None,
        batch_name: Optional[str] = None,
        site_timeout_sec: Optional[int] = None,
        failure_class: Optional[str] = None,
        reason_summary: Optional[str] = None,
        new_articles_count: int = 0,
        updated_articles_count: int = 0,
        duplicate_urls_count: int = 0,
    ) -> None:
        if self._delegate is not None:
            self._delegate.site_finish(
                domain, status, urls_discovered, urls_crawled, urls_matched, urls_failed,
                articles_stored, adapter_used, transport_notes, keyword_matches, error_message,
                batch_number=batch_number,
                batch_name=batch_name,
                site_timeout_sec=site_timeout_sec,
                failure_class=failure_class,
                reason_summary=reason_summary,
                new_articles_count=new_articles_count,
                updated_articles_count=updated_articles_count,
                duplicate_urls_count=duplicate_urls_count,
            )
            return

        def _do():
            now = datetime.now(timezone.utc)
            with self._lock:
                row = self._sites.setdefault(domain, {"domain": domain, "started_at": now})
                prev_status = row.get("status")
                prev_discovered = row.get("urls_discovered", 0)
                prev_crawled = row.get("urls_crawled", 0)
                prev_matched = row.get("urls_matched", 0)
                prev_failed = row.get("urls_failed", 0)
                prev_dups = row.get("duplicate_urls_count", 0)

                started_at = row.get("started_at") or now
                duration = int((now - started_at).total_seconds())
                eff_batch_num = batch_number if batch_number is not None else row.get("batch_number")
                eff_batch_name = batch_name if batch_name is not None else row.get("batch_name")
                eff_timeout = site_timeout_sec if site_timeout_sec is not None else row.get("site_timeout_sec")
                row.update(
                    finished_at=now,
                    duration_seconds=duration,
                    status=status,
                    batch_number=eff_batch_num,
                    batch_name=eff_batch_name,
                    site_timeout_sec=eff_timeout,
                    failure_class=failure_class,
                    reason_summary=reason_summary,
                    urls_discovered=urls_discovered,
                    urls_crawled=urls_crawled,
                    urls_matched=urls_matched,
                    urls_failed=urls_failed,
                    articles_stored=articles_stored,
                    new_articles_count=new_articles_count,
                    updated_articles_count=updated_articles_count,
                    duplicate_urls_count=duplicate_urls_count,
                    adapter_used=adapter_used,
                    transport_notes=transport_notes,
                    keyword_matches=keyword_matches or {},
                    error_message=error_message,
                )
                # If updating an existing finish (e.g. bounded recovery retry), adjust previous counters
                if prev_status:
                    if prev_status in ("SUCCESS", "PARTIAL_SUCCESS", "EMPTY", "STALE"):
                        self._counters["sites_succeeded"] = max(0, self._counters.get("sites_succeeded", 0) - 1)
                    if prev_status in ("EMPTY", "STALE"):
                        self._counters["sites_empty"] = max(0, self._counters.get("sites_empty", 0) - 1)
                    elif prev_status == "FAILED":
                        self._counters["sites_failed"] = max(0, self._counters.get("sites_failed", 0) - 1)
                    self._counters["urls_discovered"] = max(0, self._counters.get("urls_discovered", 0) - prev_discovered)
                    self._counters["urls_crawled"] = max(0, self._counters.get("urls_crawled", 0) - prev_crawled)
                    self._counters["urls_matched"] = max(0, self._counters.get("urls_matched", 0) - prev_matched)
                    self._counters["urls_failed"] = max(0, self._counters.get("urls_failed", 0) - prev_failed)
                    self._counters["duplicates_skipped"] = max(0, self._counters.get("duplicates_skipped", 0) - prev_dups)

                if status in ("SUCCESS", "PARTIAL_SUCCESS", "EMPTY", "STALE"):
                    self._counters["sites_succeeded"] = self._counters.get("sites_succeeded", 0) + 1
                if status in ("EMPTY", "STALE"):
                    # STALE rolls up into empty bucket for totals while keeping status string per-site
                    self._counters["sites_empty"] = self._counters.get("sites_empty", 0) + 1
                elif status == "FAILED":
                    self._counters["sites_failed"] = self._counters.get("sites_failed", 0) + 1
                self._counters["urls_discovered"] = self._counters.get("urls_discovered", 0) + urls_discovered
                self._counters["urls_crawled"] = self._counters.get("urls_crawled", 0) + urls_crawled
                self._counters["urls_matched"] = self._counters.get("urls_matched", 0) + urls_matched
                self._counters["urls_failed"] = self._counters.get("urls_failed", 0) + urls_failed
                self._counters["duplicates_skipped"] = self._counters.get("duplicates_skipped", 0) + duplicate_urls_count
                for kw, n in (keyword_matches or {}).items():
                    self._keyword_stats[kw] = self._keyword_stats.get(kw, 0) + n

            if DB_LOG_ENABLED:
                try:
                    from backend.database import SessionLocal
                    from backend.models import PipelineRunSite
                    from sqlalchemy import select

                    db = SessionLocal()
                    try:
                        site_row = db.scalars(
                            select(PipelineRunSite).where(
                                PipelineRunSite.run_id == self.run_id,
                                PipelineRunSite.domain == domain,
                            )
                        ).first()
                        if site_row is not None:
                            real_started_at = row.get("started_at") or site_row.started_at or now
                            if real_started_at and getattr(real_started_at, "tzinfo", None) is None:
                                real_started_at = real_started_at.replace(tzinfo=timezone.utc)
                            real_duration = max(0, int((now - real_started_at).total_seconds())) if real_started_at else duration
                            site_row.started_at = real_started_at
                            site_row.finished_at = now
                            site_row.duration_seconds = real_duration
                            site_row.status = status
                            site_row.batch_number = eff_batch_num if eff_batch_num is not None else site_row.batch_number
                            site_row.batch_name = eff_batch_name if eff_batch_name is not None else site_row.batch_name
                            site_row.site_timeout_sec = eff_timeout if eff_timeout is not None else site_row.site_timeout_sec
                            site_row.failure_class = failure_class
                            site_row.reason_summary = reason_summary
                            site_row.urls_discovered = urls_discovered
                            site_row.urls_crawled = urls_crawled
                            site_row.urls_matched = urls_matched
                            site_row.urls_failed = urls_failed
                            site_row.articles_stored = articles_stored
                            site_row.new_articles_count = new_articles_count
                            site_row.updated_articles_count = updated_articles_count
                            site_row.duplicate_urls_count = duplicate_urls_count
                            site_row.adapter_used = adapter_used
                            site_row.transport_notes = transport_notes
                            site_row.keyword_matches = json.dumps(keyword_matches or {}, ensure_ascii=False)
                            site_row.error_message = error_message
                            db.commit()
                        else:
                            db.add(PipelineRunSite(
                                run_id=self.run_id,
                                domain=domain,
                                seed_url=row.get("seed_url"),
                                source_id=row.get("source_id"),
                                batch_number=eff_batch_num,
                                batch_name=eff_batch_name,
                                site_timeout_sec=eff_timeout,
                                adapter_used=adapter_used,
                                transport_notes=transport_notes,
                                started_at=started_at,
                                finished_at=now,
                                duration_seconds=duration,
                                status=status,
                                failure_class=failure_class,
                                reason_summary=reason_summary,
                                urls_discovered=urls_discovered,
                                urls_crawled=urls_crawled,
                                urls_matched=urls_matched,
                                urls_failed=urls_failed,
                                articles_stored=articles_stored,
                                new_articles_count=new_articles_count,
                                updated_articles_count=updated_articles_count,
                                duplicate_urls_count=duplicate_urls_count,
                                keyword_matches=json.dumps(keyword_matches or {}, ensure_ascii=False),
                                error_message=error_message,
                            ))
                            db.commit()
                    finally:
                        db.close()
                except Exception as db_exc:
                    print(f"[PipelineLogger] DB write failed at site_finish (swallowed): "
                          f"{type(db_exc).__name__}: {db_exc}", file=sys.stderr)

            level = logging.WARNING if status == "FAILED" else logging.INFO
            detail = f" | {error_message}" if error_message else ""
            self._write(
                level,
                f"SITE  {domain} | status={status} adapter={adapter_used or '-'} "
                f"discovered={urls_discovered} crawled={urls_crawled} matched={urls_matched} "
                f"failed={urls_failed} | {duration}s{detail}",
            )

        _safe(_do)

    def info(self, msg: str) -> None:
        if self._delegate is not None:
            self._delegate.info(msg)
            return

        def _do():
            self._write(logging.INFO, msg)

        _safe(_do)

    def warning(self, msg: str) -> None:
        if self._delegate is not None:
            self._delegate.warning(msg)
            return

        def _do():
            with self._lock:
                self._counters["warnings"] = self._counters.get("warnings", 0) + 1
                self._warning_summary[msg] = self._warning_summary.get(msg, 0) + 1
            self._write(logging.WARNING, msg)

        _safe(_do)

    def error(self, msg: str, exc: Optional[BaseException] = None) -> None:
        if self._delegate is not None:
            self._delegate.error(msg, exc)
            return
        bucket = map_exception(exc) if exc is not None else msg

        def _do():
            with self._lock:
                self._counters["errors"] = self._counters.get("errors", 0) + 1
                self._error_summary[bucket] = self._error_summary.get(bucket, 0) + 1
            exc_detail = ""
            if exc is not None:
                import traceback
                tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
                exc_detail = f"\n{tb}"
            self._write(logging.ERROR, f"{msg}" + (f" ({type(exc).__name__}: {exc})" if exc else "") + exc_detail)

        _safe(_do)

    def exception(self, exc: BaseException, msg: Optional[str] = None) -> None:
        self.error(msg or "Unhandled exception", exc=exc)

    def set_sites_total(self, n: int) -> None:
        """Sets the persisted sites_total counter -- separate from
        sites_succeeded/failed/empty (those only ever get incremented by
        site_finish()). Nothing called this before, so every run's
        dashboard/report showed "sites_total: 0" regardless of how many
        sites actually ran (confirmed live 2026-08-25: "74/0")."""
        if self._delegate is not None:
            self._delegate.set_sites_total(n)
            return

        def _do():
            with self._lock:
                self._counters["sites_total"] = n

        _safe(_do)

    def record_keyword_progress(self, keyword_counts: Dict[str, int]) -> None:
        """Bulk-set keyword efficacy totals (e.g. from KeywordProgress rows)
        rather than accumulating one increment at a time."""
        if self._delegate is not None:
            self._delegate.record_keyword_progress(keyword_counts)
            return

        def _do():
            with self._lock:
                for kw, n in keyword_counts.items():
                    self._keyword_stats[kw] = self._keyword_stats.get(kw, 0) + n

        _safe(_do)

    # -- finish -----------------------------------------------------------

    def _finish(self, status: str, reason: Optional[str]) -> None:
        if self._delegate is not None:
            # Nested run: the ambient (outer) run owns the real finish.
            self._finished = True
            return
        if self._finished or not self._started:
            return

        def _do():
            now = datetime.now(timezone.utc)
            with self._lock:
                counters = dict(self._counters)
                sites = list(self._sites.values())
                keyword_stats = dict(self._keyword_stats)
                warning_summary = dict(self._warning_summary)
                error_summary = dict(self._error_summary)

            start_time = getattr(self, "_start_time", now)
            duration = int((now - start_time).total_seconds())
            keywords_total = counters.get("keywords_total", 0)
            keywords_with_hits = sum(1 for v in keyword_stats.values() if v > 0)
            keywords_zero_hits = max(0, len(keyword_stats) - keywords_with_hits) if keyword_stats else 0

            eff_lines = []
            for kw, n in sorted(keyword_stats.items(), key=lambda kv: -kv[1]):
                sites_hit = sum(1 for s in sites if (s.get("keyword_matches") or {}).get(kw))
                flag = "      <-- ZERO" if n == 0 else ""
                eff_lines.append(f"  {kw!r:30s}: {n:5d} matches across {sites_hit:2d}/{len(sites)} sites{flag}")

            footer = (
                "-" * 70 + "\n"
                f"KEYWORD EFFICACY ({len(keyword_stats)} keywords over {len(sites)} sites)\n"
                + "-" * 70 + "\n"
                + ("\n".join(eff_lines) if eff_lines else "  (no keyword-scoped matches recorded)")
                + f"\nKeywords with hits : {keywords_with_hits} / {len(keyword_stats)}\n"
                + f"Keywords zero hits : {keywords_zero_hits}\n"
                + "=" * 70 + "\n"
                + "PIPELINE FINISHED\n" + "=" * 70 + "\n"
                f"Status              : {status}\n"
                f"Duration (seconds)  : {duration}\n"
                f"Sites   total/ok/empty/failed : {counters.get('sites_total', 0)} / "
                f"{counters.get('sites_succeeded', 0)} / {counters.get('sites_empty', 0)} / "
                f"{counters.get('sites_failed', 0)}\n"
                f"URLs discovered/crawled/matched/failed : {counters.get('urls_discovered', 0)} / "
                f"{counters.get('urls_crawled', 0)} / {counters.get('urls_matched', 0)} / "
                f"{counters.get('urls_failed', 0)}\n"
                f"Rows synced         : {counters.get('rows_synced', 0)}\n"
                f"Keywords with hits  : {keywords_with_hits} / {len(keyword_stats)}\n"
                f"Warnings            : {counters.get('warnings', 0)}\n"
                f"Errors              : {counters.get('errors', 0)}\n"
                f"Reason              : {reason or '-'}\n"
                + "=" * 70
            )
            level = logging.WARNING if status in ("FAILED", "ABORTED") else logging.INFO
            self._write(level, footer)

            # This DB-writing section gets its OWN try/except (not just the
            # outer _safe() around all of _do()) -- finalization below
            # (marking finished, closing the file handler, releasing the
            # ambient-run contextvar) must run even if the DB write itself
            # fails to construct a session, which happens *before* any
            # try/finally could otherwise protect it. Without this, a DB
            # outage during finish_*() leaves the ambient-run contextvar
            # permanently stuck pointing at this (now-abandoned) run, and
            # every subsequent run in the process silently delegates to it
            # instead of starting its own -- caught live by this module's
            # own test suite.
            if DB_LOG_ENABLED:
                try:
                    from backend.database import SessionLocal
                    from backend.models import PipelineRun, PipelineRunSite
                    from sqlalchemy import select

                    db = SessionLocal()
                    try:
                        row = db.scalars(select(PipelineRun).where(PipelineRun.run_id == self.run_id)).first()
                        if row is not None:
                            row.finished_at = now
                            row.duration_seconds = duration
                            row.status = status
                            row.status_message = reason
                            row.sites_total = counters.get("sites_total", 0)
                            row.sites_succeeded = counters.get("sites_succeeded", 0)
                            row.sites_failed = counters.get("sites_failed", 0)
                            row.sites_empty = counters.get("sites_empty", 0)
                            row.urls_discovered = counters.get("urls_discovered", 0)
                            row.urls_crawled = counters.get("urls_crawled", 0)
                            row.urls_matched = counters.get("urls_matched", 0)
                            row.urls_skipped = counters.get("urls_skipped", 0)
                            row.urls_failed = counters.get("urls_failed", 0)
                            row.duplicates_skipped = counters.get("duplicates_skipped", 0)
                            row.rows_synced = counters.get("rows_synced", 0)
                            row.keywords_total = keywords_total or len(keyword_stats)
                            row.keywords_with_hits = keywords_with_hits
                            row.keywords_zero_hits = keywords_zero_hits
                            row.warnings = counters.get("warnings", 0)
                            row.errors = counters.get("errors", 0)
                            row.warning_summary = json.dumps(warning_summary, ensure_ascii=False)
                            row.error_summary = json.dumps(error_summary, ensure_ascii=False)
                            row.keyword_stats = json.dumps(keyword_stats, ensure_ascii=False)
                            db.commit()
                        for s in sites:
                            domain_name = s.get("domain")
                            site_row = db.scalars(
                                select(PipelineRunSite).where(
                                    PipelineRunSite.run_id == self.run_id,
                                    PipelineRunSite.domain == domain_name,
                                )
                            ).first()
                            if site_row is not None:
                                site_row.seed_url = s.get("seed_url") or site_row.seed_url
                                site_row.source_id = s.get("source_id") or site_row.source_id
                                site_row.batch_number = s.get("batch_number") if s.get("batch_number") is not None else site_row.batch_number
                                site_row.batch_name = s.get("batch_name") or site_row.batch_name
                                site_row.site_timeout_sec = s.get("site_timeout_sec") if s.get("site_timeout_sec") is not None else site_row.site_timeout_sec
                                site_row.adapter_used = s.get("adapter_used") or site_row.adapter_used
                                site_row.transport_notes = s.get("transport_notes") or site_row.transport_notes
                                if s.get("started_at"):
                                    site_row.started_at = s.get("started_at")
                                site_row.finished_at = s.get("finished_at") or site_row.finished_at
                                site_row.duration_seconds = s.get("duration_seconds") if s.get("duration_seconds") is not None else site_row.duration_seconds
                                site_row.status = s.get("status", "SUCCESS")
                                site_row.failure_class = s.get("failure_class") or site_row.failure_class
                                site_row.reason_summary = s.get("reason_summary") or site_row.reason_summary
                                site_row.urls_discovered = s.get("urls_discovered", 0)
                                site_row.urls_crawled = s.get("urls_crawled", 0)
                                site_row.urls_matched = s.get("urls_matched", 0)
                                site_row.urls_failed = s.get("urls_failed", 0)
                                site_row.articles_stored = s.get("articles_stored", 0)
                                site_row.new_articles_count = s.get("new_articles_count", 0)
                                site_row.updated_articles_count = s.get("updated_articles_count", 0)
                                site_row.duplicate_urls_count = s.get("duplicate_urls_count", 0)
                                site_row.keyword_matches = json.dumps(s.get("keyword_matches") or {}, ensure_ascii=False)
                                site_row.error_message = s.get("error_message")
                            else:
                                db.add(PipelineRunSite(
                                    run_id=self.run_id,
                                    domain=domain_name,
                                    seed_url=s.get("seed_url"),
                                    source_id=s.get("source_id"),
                                    batch_number=s.get("batch_number"),
                                    batch_name=s.get("batch_name"),
                                    site_timeout_sec=s.get("site_timeout_sec"),
                                    adapter_used=s.get("adapter_used"),
                                    transport_notes=s.get("transport_notes"),
                                    started_at=s.get("started_at"),
                                    finished_at=s.get("finished_at"),
                                    duration_seconds=s.get("duration_seconds"),
                                    status=s.get("status", "SUCCESS"),
                                    failure_class=s.get("failure_class"),
                                    reason_summary=s.get("reason_summary"),
                                    urls_discovered=s.get("urls_discovered", 0),
                                    urls_crawled=s.get("urls_crawled", 0),
                                    urls_matched=s.get("urls_matched", 0),
                                    urls_failed=s.get("urls_failed", 0),
                                    articles_stored=s.get("articles_stored", 0),
                                    new_articles_count=s.get("new_articles_count", 0),
                                    updated_articles_count=s.get("updated_articles_count", 0),
                                    duplicate_urls_count=s.get("duplicate_urls_count", 0),
                                    keyword_matches=json.dumps(s.get("keyword_matches") or {}, ensure_ascii=False),
                                    error_message=s.get("error_message"),
                                ))
                        # Reconcile any orphaned site rows that were started but never finalized
                        stuck_sites = db.scalars(
                            select(PipelineRunSite).where(
                                PipelineRunSite.run_id == self.run_id,
                                PipelineRunSite.status == "RUNNING",
                            )
                        ).all()
                        for stuck in stuck_sites:
                            stuck.finished_at = now
                            stuck.status = "EMPTY" if status in ("SUCCESS", "PARTIAL_SUCCESS") else ("FAILED" if status == "FAILED" else "SKIPPED")
                            stuck.error_message = stuck.error_message or "Run finalized before site-specific callback."
                        db.commit()
                    finally:
                        db.close()
                except Exception as db_exc:
                    print(f"[PipelineLogger] DB write failed at finish (swallowed): "
                          f"{type(db_exc).__name__}: {db_exc}", file=sys.stderr)

            self._finished = True
            self._close_logger()
            if self._token is not None:
                try:
                    _ACTIVE_RUN.reset(self._token)
                except Exception:
                    pass

            if DB_LOG_ENABLED:
                _safe(lambda: _emit_run_notifications(self, status, sites, keyword_stats))

            if self.pipeline_name == "crawl":
                _safe(lambda: _refresh_recovery_reports_async())

        _safe(_do)

    def finish_success(self, reason: Optional[str] = None) -> None:
        self._finish("SUCCESS", reason)

    def finish_partial_success(self, reason: Optional[str] = None) -> None:
        self._finish("PARTIAL_SUCCESS", reason)

    def finish_failed(self, reason: Optional[str] = None) -> None:
        self._finish("FAILED", reason)

    def finish_aborted(self, reason: Optional[str] = None) -> None:
        self._finish("ABORTED", reason)

    def close(self) -> None:
        """Belt-and-braces safety net: ensures the run is closed out even if
        no finish_*() was reached (e.g. an unexpected code path). No-op if
        already finished."""
        if self._finished or self._delegate is not None or not self._started:
            return
        _safe(lambda: self._finish("FAILED", "Run closed without an explicit finish (unexpected code path)."))


def _emit_run_notifications(run: PipelineRunLogger, status: str, sites, keyword_stats: Dict[str, int]) -> None:
    """Fires the three notification triggers from app.md AD-11. Imported
    lazily and wrapped in _safe() by the caller so a notifications-table
    problem can never affect run closeout."""
    from backend.services.notifications import emit  # local import: avoid a hard dependency at module load

    if status == "FAILED":
        emit(
            kind="pipeline_failed",
            severity="error",
            title=f"Pipeline run failed ({run.pipeline_name})",
            body=run.pipeline_name,
            entity_type="pipeline_run",
            entity_id=run.run_id,
            link_path=f"/ts/sources/pipelines/{run.run_id}",
        )
    elif status == "PARTIAL_SUCCESS":
        emit(
            kind="pipeline_partial",
            severity="warning",
            title=f"Pipeline run finished with errors ({run.pipeline_name})",
            body=run.pipeline_name,
            entity_type="pipeline_run",
            entity_id=run.run_id,
            link_path=f"/ts/sources/pipelines/{run.run_id}",
        )
    for kw, n in keyword_stats.items():
        if n == 0:
            emit(
                kind="keyword_no_match",
                severity="warning",
                title=f"Keyword '{kw}' matched nothing",
                body=f"Zero matches across {len(sites)} targeted site(s) in run {run.run_id[:8]}.",
            entity_type="keyword",
                entity_id=kw,
                link_path=f"/ts/sources/pipelines/{run.run_id}",
            )


def _refresh_recovery_reports_async() -> None:
    """Refreshes the 5 failure-recovery Excel reports in the background after a crawl cycle."""
    if os.environ.get("KS_SKIP_AUTO_REPORTS", "").strip().lower() in ("1", "true", "yes"):
        return
    # Skip automatic workspace report overwrites during isolated pytest/unittest temp-DB runs.
    db_url = os.environ.get("DATABASE_URL", "")
    if db_url.startswith("sqlite:////tmp") or ":memory:" in db_url:
        return

    def _worker() -> None:
        try:
            from backend.services.failure_recovery_service import build_recovery_state
            from backend.services.recovery_reports import generate_all_recovery_reports

            state = build_recovery_state(save_snapshot=True)
            generate_all_recovery_reports(state=state, archive_cycle=True)
        except Exception as exc:
            print(f"[PipelineLogger] Background recovery report generation failed: {exc}", file=sys.stderr)

    threading.Thread(target=_worker, name="RecoveryReportsRefresh", daemon=True).start()
