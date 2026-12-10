"""
backend/services/trusted_sources_config.py

Trusted Sources config service (app.md Phase 3, AD-4/AD-5).

Extends config/urls.json and config/keywords.json with a stable integer
`id` and a boolean `enabled` flag (keywords also get `target_source_ids`),
WITHOUT moving storage to the database. Both files have consumers outside
this FastAPI process -- tools/verify_site.py, tools/verify_all_sites.py,
backend/scheduler.py -- so migrating them to the DB would mean rewriting
the verification harness that produced the project's 56/61 scoreboard,
which is exactly the crawler-adjacent rework the project's lock-in note
forbids.

Backward compatible by construction:
  - `id` is backfilled lazily (max(existing_ids, default=0) + 1) for any
    entry that lacks one. Backfill happens on every read (so callers always
    see a real id) but is only PERSISTED to disk the next time something
    actually writes the file -- a read alone never touches the file.
  - `enabled` absent is treated as True everywhere.
  - `target_source_ids` absent or empty means "all enabled sources" -- both
    the sensible default and the "select all URLs in config" option.
  - The legacy index-based /api/config/urls/{index} and
    /api/config/keywords/{index} endpoints in backend/main.py keep working
    unmodified, because nothing here ever reorders the array.
"""
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from backend.config_io import read_config_file, write_config_file
from backend.recency_policy import schedule_incremental_overlap_hours

URLS_FILE = "urls.json"
KEYWORDS_FILE = "keywords.json"

_lock = threading.Lock()


def _next_id(entries: List[dict]) -> int:
    existing = [e["id"] for e in entries if isinstance(e.get("id"), int)]
    return (max(existing) + 1) if existing else 1


def _backfill(entries: List[dict], extra_defaults: Optional[Dict[str, Any]] = None) -> bool:
    """Assigns a stable id (and any extra default fields) to every entry
    that lacks one, mutating `entries` in place. Returns True if anything
    changed (so the caller knows whether a persist is worthwhile)."""
    changed = False
    for entry in entries:
        if not isinstance(entry.get("id"), int):
            entry["id"] = _next_id(entries)
            changed = True
        if "enabled" not in entry:
            entry["enabled"] = True
            changed = True
        if extra_defaults:
            for key, default in extra_defaults.items():
                if key not in entry:
                    entry[key] = default() if callable(default) else default
                    changed = True
    return changed


# ---------------------------------------------------------------------------
# Sources (config/urls.json)
# ---------------------------------------------------------------------------

def load_sources(persist_backfill: bool = False) -> dict:
    with _lock:
        data = read_config_file(URLS_FILE)
        changed = _backfill(data.get("urls", []))
        if changed and persist_backfill:
            write_config_file(URLS_FILE, data)
        return data


def get_source(source_id: int) -> Optional[dict]:
    data = load_sources()
    for e in data.get("urls", []):
        if e["id"] == source_id:
            return e
    return None


def get_groups() -> Dict[str, str]:
    """Returns the groups dictionary configured in urls.json."""
    return load_sources().get("groups", {})


def find_source_by_domain(url_or_domain: str) -> Optional[dict]:
    """Finds an existing source entry matching the bare domain of url_or_domain."""
    from backend.url_classifier import bare_domain
    target = bare_domain(url_or_domain)
    if not target:
        return None
    data = load_sources()
    for e in data.get("urls", []):
        if bare_domain(e.get("url", "")) == target:
            return e
    return None


def add_source(entry: dict) -> dict:
    with _lock:
        data = read_config_file(URLS_FILE)
        urls = data.setdefault("urls", [])
        _backfill(urls)
        new_entry = {
            "id": _next_id(urls),
            "url": entry["url"],
            "label": entry.get("label", ""),
            "group": entry.get("group", ""),
            "type": entry.get("type", "news"),
            "language": entry.get("language", "en"),
            "notes": entry.get("notes", ""),
            "enabled": entry.get("enabled", True),
        }
        if entry.get("feed_url"):
            new_entry["feed_url"] = entry["feed_url"]
        if entry.get("sitemap_url"):
            new_entry["sitemap_url"] = entry["sitemap_url"]
        urls.append(new_entry)
        write_config_file(URLS_FILE, data)
        return new_entry


def update_source(source_id: int, patch: dict) -> Optional[dict]:
    with _lock:
        data = read_config_file(URLS_FILE)
        urls = data.get("urls", [])
        _backfill(urls)
        for e in urls:
            if e["id"] == source_id:
                for key in ("url", "label", "group", "type", "language", "notes", "enabled", "feed_url", "sitemap_url"):
                    if key in patch:
                        e[key] = patch[key]
                write_config_file(URLS_FILE, data)
                return e
        return None


def delete_source(source_id: int) -> bool:
    with _lock:
        data = read_config_file(URLS_FILE)
        urls = data.get("urls", [])
        _backfill(urls)
        remaining = [e for e in urls if e["id"] != source_id]
        if len(remaining) == len(urls):
            return False
        data["urls"] = remaining
        write_config_file(URLS_FILE, data)
        return True


def toggle_source(source_id: int) -> Optional[dict]:
    with _lock:
        data = read_config_file(URLS_FILE)
        urls = data.get("urls", [])
        _backfill(urls)
        for e in urls:
            if e["id"] == source_id:
                e["enabled"] = not e.get("enabled", True)
                write_config_file(URLS_FILE, data)
                return e
        return None


def bulk_add_sources(entries: List[dict]) -> List[dict]:
    with _lock:
        data = read_config_file(URLS_FILE)
        urls = data.setdefault("urls", [])
        _backfill(urls)
        added = []
        for entry in entries:
            new_entry = {
                "id": _next_id(urls),
                "url": entry["url"],
                "label": entry.get("label", ""),
                "group": entry.get("group", ""),
                "type": entry.get("type", "news"),
                "language": entry.get("language", "en"),
                "notes": entry.get("notes", ""),
                "enabled": entry.get("enabled", True),
            }
            urls.append(new_entry)
            added.append(new_entry)
        write_config_file(URLS_FILE, data)
        return added


# ---------------------------------------------------------------------------
# Keywords (config/keywords.json)
# ---------------------------------------------------------------------------

def load_keywords(persist_backfill: bool = False) -> dict:
    with _lock:
        data = read_config_file(KEYWORDS_FILE)
        changed = _backfill(data.get("keywords", []), extra_defaults={"target_source_ids": list})
        if changed and persist_backfill:
            write_config_file(KEYWORDS_FILE, data)
        return data


def get_keyword(keyword_id: int) -> Optional[dict]:
    data = load_keywords()
    for e in data.get("keywords", []):
        if e["id"] == keyword_id:
            return e
    return None


def add_keyword(entry: dict) -> dict:
    with _lock:
        data = read_config_file(KEYWORDS_FILE)
        keywords = data.setdefault("keywords", [])
        _backfill(keywords, extra_defaults={"target_source_ids": list})
        new_entry = {
            "id": _next_id(keywords),
            "keyword": entry["keyword"],
            "group": entry.get("group", ""),
            "match_type": entry.get("match_type", "phrase"),
            "notes": entry.get("notes", ""),
            "enabled": entry.get("enabled", True),
            "target_source_ids": entry.get("target_source_ids", []),
        }
        keywords.append(new_entry)
        write_config_file(KEYWORDS_FILE, data)
        return new_entry


def update_keyword(keyword_id: int, patch: dict) -> Optional[dict]:
    with _lock:
        data = read_config_file(KEYWORDS_FILE)
        keywords = data.get("keywords", [])
        _backfill(keywords, extra_defaults={"target_source_ids": list})
        for e in keywords:
            if e["id"] == keyword_id:
                for key in ("keyword", "group", "match_type", "notes", "enabled", "target_source_ids"):
                    if key in patch:
                        e[key] = patch[key]
                write_config_file(KEYWORDS_FILE, data)
                return e
        return None


def delete_keyword(keyword_id: int) -> bool:
    with _lock:
        data = read_config_file(KEYWORDS_FILE)
        keywords = data.get("keywords", [])
        _backfill(keywords, extra_defaults={"target_source_ids": list})
        remaining = [e for e in keywords if e["id"] != keyword_id]
        if len(remaining) == len(keywords):
            return False
        data["keywords"] = remaining
        write_config_file(KEYWORDS_FILE, data)
        return True


def toggle_keyword(keyword_id: int) -> Optional[dict]:
    with _lock:
        data = read_config_file(KEYWORDS_FILE)
        keywords = data.get("keywords", [])
        _backfill(keywords, extra_defaults={"target_source_ids": list})
        for e in keywords:
            if e["id"] == keyword_id:
                e["enabled"] = not e.get("enabled", True)
                write_config_file(KEYWORDS_FILE, data)
                return e
        return None


def set_keyword_targets(keyword_id: int, source_ids: Optional[List[int]], all_sources: bool = False) -> Optional[dict]:
    """`all_sources=True` (or an empty/None source_ids list) stores an empty
    list, which resolve_keyword_targets() below treats as "all enabled
    sources" -- the "select all URLs in config" option, requiring no
    special sentinel value (AD-5)."""
    with _lock:
        data = read_config_file(KEYWORDS_FILE)
        keywords = data.get("keywords", [])
        _backfill(keywords, extra_defaults={"target_source_ids": list})
        for e in keywords:
            if e["id"] == keyword_id:
                e["target_source_ids"] = [] if all_sources else (source_ids or [])
                write_config_file(KEYWORDS_FILE, data)
                return e
        return None


# ---------------------------------------------------------------------------
# Resolution (used by both the API and the Scheduler's fan-out, AD-10/9.2)
# ---------------------------------------------------------------------------

def resolve_keyword_targets(keyword_entry: dict, sources: Optional[List[dict]] = None) -> List[str]:
    """Returns the list of enabled source URLs a keyword should run
    against. Empty/absent target_source_ids means "all enabled sources"."""
    if sources is None:
        sources = load_sources().get("urls", [])
    target_ids = keyword_entry.get("target_source_ids") or []
    if not target_ids:
        return [s["url"] for s in sources if s.get("enabled", True)]
    target_set = set(target_ids)
    return [s["url"] for s in sources if s.get("enabled", True) and s.get("id") in target_set]


def group_keywords_by_target_set(keywords: List[dict], sources: Optional[List[dict]] = None) -> List[Dict[str, Any]]:
    """AD-10's fan-out grouping: keywords whose resolved URL set is
    identical are grouped so the scheduler can materialize ONE SearchQuery
    per group (parallel across those keywords) instead of one per keyword
    (which the strictly-serial queue worker would just run one after
    another with no parallelism at all -- see app.md 9.1/9.2)."""
    if sources is None:
        sources = load_sources().get("urls", [])
    groups: Dict[frozenset, Dict[str, Any]] = {}
    for kw in keywords:
        urls = resolve_keyword_targets(kw, sources)
        key = frozenset(urls)
        group = groups.setdefault(key, {"keywords": [], "urls": sorted(urls)})
        group["keywords"].append(kw["keyword"])
    return list(groups.values())


def prioritize_sources_with_carry_forward(source_urls: List[str], schedule_id: Optional[int] = None) -> List[str]:
    """Orders source URLs to implement durable carry-forward behavior (Section 5):
    1. Inspects recent completed/partial scheduled runs for unfinished or failed websites.
    2. Transient failures (< 3 consecutive failures): Priority 1 (Dispatched first).
    3. Standard/healthy websites: Priority 2 (Dispatched in middle).
    4. Persistent failures (>= 3 consecutive failures): Priority 3 (Dispatched at end).
    """
    if not source_urls:
        return []
    try:
        from backend.database import SessionLocal
        from backend.models import PipelineRun, PipelineRunSite
        from backend.url_classifier import bare_domain
        from sqlalchemy import select, desc

        with SessionLocal() as db:
            stmt = select(PipelineRun).where(PipelineRun.trigger == "schedule")
            if schedule_id is not None:
                stmt = stmt.where(PipelineRun.schedule_id == schedule_id)
            recent_runs = db.scalars(
                stmt.order_by(desc(PipelineRun.id)).limit(5)
            ).all()

            if not recent_runs:
                return sorted(source_urls)

            last_run = recent_runs[0]
            last_run_sites = db.scalars(
                select(PipelineRunSite).where(PipelineRunSite.run_id == last_run.run_id)
            ).all()
            last_status_by_domain = {s.domain: s.status for s in last_run_sites}

            domain_failure_counts = {}
            for dom_url in source_urls:
                d = bare_domain(dom_url)
                consec_fail = 0
                for r in recent_runs:
                    st_row = db.scalars(
                        select(PipelineRunSite.status)
                        .where(PipelineRunSite.run_id == r.run_id, PipelineRunSite.domain == d)
                    ).first()
                    if st_row in ("FAILED", "SKIPPED"):
                        consec_fail += 1
                    elif st_row in ("SUCCESS", "EMPTY", "STALE"):
                        break
                    else:
                        consec_fail += 1
                domain_failure_counts[d] = consec_fail

            def _sort_key(u: str):
                d = bare_domain(u)
                fails = domain_failure_counts.get(d, 0)
                last_st = last_status_by_domain.get(d)
                if last_st in ("FAILED", "SKIPPED") or last_st is None:
                    if fails < 3:
                        priority = 1
                    else:
                        priority = 3
                else:
                    priority = 2
                return (priority, d)

            return sorted(source_urls, key=_sort_key)
    except Exception as e:
        print(f"[CarryForward] Error prioritizing source URLs: {e}")
        return sorted(source_urls)


def _resolve_source_id_override(source_ids: List[int], sources: List[dict]) -> List[str]:
    ids = set(source_ids)
    return sorted(s["url"] for s in sources if s.get("enabled", True) and s.get("id") in ids)


def build_search_query_kwargs_for_schedule(
    config: dict, last_run: Optional[datetime] = None, schedule_id: Optional[int] = None
) -> List[Dict[str, Any]]:
    """Resolves a trusted_sources schedule config into a list of
    SearchQuery(**kwargs) dicts -- one per distinct target-URL-set group
    (AD-10). Shared by backend/scheduler.py's recurring fire
    (_trigger_trusted_sources_schedule) and the "Run Now" / preview
    endpoints in backend/routers/trusted_sources.py, so both use exactly
    the same fan-out logic.

    config keys this reads beyond the original keyword-only shape:
      - mode: "keyword" (default, unchanged behaviour) or "full_dump" --
        a genuinely keyword-free crawl of the target sources, subject to
        the shared 90-day no-keyword cap (backend/recency_policy.py),
        instead of silently falling back to "all enabled keywords".
      - source_ids: schedule-level source override. Non-empty REPLACES
        each keyword's own saved target_source_ids for this schedule (in
        keyword mode) or restricts which sources are dumped (in
        full_dump mode). Empty means "use each keyword's own targets" /
        "all enabled sources", matching the pre-existing default.
      - incremental: bool, default True. When True and `last_run` is
        given (i.e. this isn't the schedule's first fire), the generated
        SearchQuery carries date_range_start = last_run minus a small
        overlap buffer, so only articles since the last run are fetched
        -- the first fire (last_run=None) always runs the full scope.

    `schedule_id`, when given, is stamped onto every generated SearchQuery
    so process_search_query() can propagate it onto that run's PipelineRun
    row (trigger="schedule" + schedule_id) -- this is what lets
    GET /schedules/{id}/runs and the Scheduler page's live progress find
    the right run at all; previously nothing set this and that endpoint
    always returned an empty list.
    """
    mode = config.get("mode", "keyword")
    source_ids = config.get("source_ids") or []
    sources = load_sources().get("urls", [])

    since = None
    if config.get("incremental", True) and last_run:
        if last_run.tzinfo is None:
            last_run = last_run.replace(tzinfo=timezone.utc)
        since = last_run - timedelta(hours=schedule_incremental_overlap_hours())

    if mode == "full_dump":
        raw_urls = _resolve_source_id_override(source_ids, sources) if source_ids else \
            sorted(s["url"] for s in sources if s.get("enabled", True))
        if not raw_urls:
            return []
        urls = prioritize_sources_with_carry_forward(raw_urls)
        kwargs = {
            "keyword": "",
            "match_type": config.get("match_type", "phrase"),
            "case_sensitive": config.get("case_sensitive", False),
            "exact_match": config.get("exact_match", False),
            "engine": config.get("engine", "fast"),
            "source_type": "direct",
            "direct_urls": "\n".join(urls),
            "ignore_robots": config.get("ignore_robots", False),
            "status": "pending",
            "schedule_id": schedule_id,
        }
        # For trusted_sources schedules, date_range_start is resolved PER WEBSITE
        # in queue_manager.py (existing websites use incremental last_success - 6h,
        # newly added websites with no history use previous 90 days).
        # Only set query-level date_range_start for single-target or non-trusted-sources schedules.
        is_ts_schedule = config.get("source_type") == "trusted_sources"
        if since and not is_ts_schedule:
            kwargs["date_range_start"] = since
        return [kwargs]

    keyword_ids = set(config.get("keyword_ids") or [])
    all_keywords = load_keywords().get("keywords", [])
    selected = [k for k in all_keywords if k.get("enabled", True) and (not keyword_ids or k.get("id") in keyword_ids)]
    if not selected:
        return []

    if source_ids:
        override_urls = _resolve_source_id_override(source_ids, sources)
        groups = [{"keywords": [k["keyword"] for k in selected], "urls": override_urls}] if override_urls else []
    else:
        groups = group_keywords_by_target_set(selected, sources)

    out = []
    is_ts_schedule = config.get("source_type") == "trusted_sources"
    for group in groups:
        if not group["urls"]:
            continue
        kwargs = {
            "keyword": ",".join(group["keywords"]),
            "match_type": config.get("match_type", "phrase"),
            "case_sensitive": config.get("case_sensitive", False),
            "exact_match": config.get("exact_match", False),
            "engine": config.get("engine", "fast"),
            "source_type": "direct",
            "direct_urls": "\n".join(group["urls"]),
            "ignore_robots": config.get("ignore_robots", False),
            "status": "pending",
            "schedule_id": schedule_id,
        }
        if since and not is_ts_schedule:
            kwargs["date_range_start"] = since
        out.append(kwargs)
    return out
