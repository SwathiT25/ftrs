"""Thin wrapper around ApifyClient for running the Weibo Scraper actor's
"Search Weibo" operation, with retry/backoff on run failures."""

import logging
import time
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apify_client.errors import ForbiddenError, RateLimitError, ServerError, UnauthorizedError

from .run_log import fmt

ACTOR_ID = "lsVei8F82xgKrwXno"  # sian.agency/weibo-scraper

RETRY_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = [5, 15, 45]

# Weibo post timestamps (postedAt/created_at) are in China Standard Time, so
# "today"/"yesterday" for the default date-range window are computed in this
# timezone rather than the machine's local time.
CHINA_TZ = ZoneInfo("Asia/Shanghai")

logger = logging.getLogger(__name__)


class ActorRunError(Exception):
    pass


def default_date_range():
    """Returns (startDay, endDay) as YYYY-MM-DD strings covering yesterday
    through today in China Standard Time. This is a day-granularity
    approximation of "last 24 hours" that never under-covers it (the actor
    has no hour-level filter), at the cost of sometimes including a few
    extra hours from early yesterday.
    """
    today = datetime.now(CHINA_TZ).date()
    # 2-day lookback (set WEIBO_LOOKBACK_DAYS to change).
    # Posts already saved are skipped as duplicates, so overlap is harmless.
    start = today - timedelta(days=int(os.getenv("WEIBO_LOOKBACK_DAYS", "2")))
    return start.isoformat(), today.isoformat()


def build_search_input(entry, max_pages):
    default_start, default_end = default_date_range()

    run_input = {
        "operation": "searchWeibo",
        "keyword": entry["keyword"],
        "maxPages": max_pages,
        "startDay": entry.get("startDate") or default_start,
        "endDay": entry.get("endDate") or default_end,
    }
    return run_input


def run_search_weibo(client, entry, max_pages, run_logger):
    """Runs the actor for one keyword entry, retrying on failure.

    Returns (items_iterator, attempts_used, apify_run_id, dataset_id,
    cost_usd) on success. cost_usd sums every attempt's usage_total_usd,
    including failed ones — "Actor Start" is charged the moment a run
    begins, succeed or not, so a retried keyword costs more than one
    attempt's worth and under-reporting that would make the daily budget
    tracker (see get_todays_actor_spend) silently undercount real spend.
    Raises ActorRunError if all retry attempts are exhausted.
    """
    run_input = build_search_input(entry, max_pages)
    keyword = entry["keyword"]

    last_error = None
    cost_usd = 0.0
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        try:
            # logger=None disables the SDK's default behavior of redirecting
            # the actor's own internal run log and status messages into our
            # logging system (which produced blank/noisy [INFO] lines mixed
            # into our own console and file logs). We already track status
            # and progress ourselves, so nothing is lost by disabling it.
            run = client.actor(ACTOR_ID).call(run_input=run_input, logger=None)
        except Exception as e:  # network/API errors raised by the SDK
            last_error = e
            logger.warning(
                "[%s] Actor call raised an exception (attempt %d/%d): %s",
                keyword, attempt, RETRY_ATTEMPTS, e,
            )
            run_logger.warning(f"[RETRY] {fmt(Keyword=repr(keyword), Attempt=f'{attempt}/{RETRY_ATTEMPTS}', Error=str(e))}")
        else:
            # apify-client >=3.x returns a pydantic Run model (attribute
            # access, snake_case), not a dict — run.status / run.default_dataset_id,
            # not run["status"] / run["defaultDatasetId"].
            cost_usd += run.usage_total_usd or 0.0
            status = run.status
            if status == "SUCCEEDED":
                dataset_id = run.default_dataset_id
                items = client.dataset(dataset_id).iterate_items()
                return items, attempt, run.id, dataset_id, cost_usd
            last_error = ActorRunError(f"Actor run ended with status={status!r}")
            logger.warning(
                "[%s] Actor run status=%s (attempt %d/%d)",
                keyword, status, attempt, RETRY_ATTEMPTS,
            )
            run_logger.warning(f"[RETRY] {fmt(Keyword=repr(keyword), Attempt=f'{attempt}/{RETRY_ATTEMPTS}', Status=status)}")

        if attempt < RETRY_ATTEMPTS:
            backoff = RETRY_BACKOFF_SECONDS[attempt - 1]
            logger.info("[%s] Retrying in %ds...", keyword, backoff)
            time.sleep(backoff)

    error = ActorRunError(
        f"Actor run failed after {RETRY_ATTEMPTS} attempts for keyword {keyword!r}"
    )
    error.cost_usd = cost_usd  # so main() can still count a failed keyword's real spend
    raise error from last_error


def get_todays_actor_spend(client, day_start):
    """Returns the real total cost (usage_total_usd, summed across every
    run of this actor — including failed/retried attempts) since
    day_start, straight from Apify's own records rather than an estimate.

    day_start should be a timezone-aware datetime (local midnight, made
    aware); Apify's own started_after filter accepts it directly and
    compares correctly against each run's UTC-aware started_at.

    limit=1000 covers this project's realistic scale many times over
    (163 keywords total); if a single day ever legitimately produced more
    runs than that, this would need real pagination, which isn't worth
    building pre-emptively for a project this size.
    """
    runs = client.actor(ACTOR_ID).runs().list(started_after=day_start, limit=1000)
    return sum(run.usage_total_usd or 0.0 for run in runs.items)


def get_account_limits(client):
    """Returns a dict of this Apify account's concurrency and monthly-spend
    usage vs. its limits, for the [ACCOUNT] run-log line. Never raises — a
    diagnostic lookup can't break an actual scraping run. On failure,
    classifies the cause using the SDK's own exception hierarchy (auth vs.
    rate-limit vs. Apify server error vs. anything else) instead of
    collapsing every failure into the same generic status.
    """
    try:
        account_limits = client.user().limits()
        current = account_limits.current
        limits = account_limits.limits
        return {
            "ConcurrentJobs": f"{current.active_actor_job_count}/{limits.max_concurrent_actor_jobs}",
            "MonthlyUsage": f"${current.monthly_usage_usd:.2f}/${limits.max_monthly_usage_usd:.2f}",
        }
    except (UnauthorizedError, ForbiddenError) as e:
        logger.warning("Could not fetch Apify account limits (auth error): %s", e)
        return {"Status": "auth_error"}
    except RateLimitError as e:
        logger.warning("Could not fetch Apify account limits (rate limited): %s", e)
        return {"Status": "rate_limited"}
    except ServerError as e:
        logger.warning("Could not fetch Apify account limits (Apify server error): %s", e)
        return {"Status": "apify_server_error"}
    except Exception as e:
        logger.warning("Could not fetch Apify account limits: %s", e)
        return {"Status": "unavailable"}
