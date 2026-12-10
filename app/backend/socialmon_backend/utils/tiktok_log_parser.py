import re
from datetime import datetime

# Like mastodon_log_parser.py, there's no "[TAG]"-style module segment here
# either -- but unlike Mastodon, TikTok's own setup_logging() formatter
# ('%(asctime)s | %(levelname)-8s | %(name)s | %(message)s') DOES carry a
# real field worth keying off: the Python logger name itself
# ("tiktok_scraper", "tiktok_scraper.scraper", "tiktok_scraper.progress",
# "tiktok_scraper.config_loader", "tiktok_scraper.flatten"). That becomes
# this parser's "module" field (same name Facebook's parser uses for its
# own bracket tag, for a consistent field name across platforms), stripped
# of the "tiktok_scraper" prefix for readability. Classification within a
# module still comes from matching the message shape, same approach as
# mastodon_log_parser.py, since there's no further tag beyond the logger
# name.
#
# Unlike Facebook/Mastodon, this log file's file handler is DEBUG-level
# (src/logger_setup.py), so real lines include DEBUG-level pagination
# chatter (e.g. "call #N with cursor=...") -- this parser handles DEBUG as
# a normal fourth level, not as noise to discard.
LOG_PATTERN = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})"
    r"\s+\|\s+"
    r"(?P<level>DEBUG|INFO|WARNING|ERROR)"
    r"\s+\|\s+"
    r"(?P<name>\S+)"
    r"\s+\|\s+"
    r"(?P<message>.*)$"
)


def _clean_module(name):
    if name == "tiktok_scraper":
        return "main"
    if name.startswith("tiktok_scraper."):
        return name[len("tiktok_scraper."):]
    return name


# ==========================================================
# DEBUG message shapes (src/scraper.py, src/progress.py)
# ==========================================================

_DEBUG_PATTERNS = [
    ("logging_initialized", re.compile(
        r"^Logging initialized\. File: (?P<file>.*)$"
    )),
    ("api_call_attempt", re.compile(
        r"^Keyword id=(?P<keyword_id>\d+): call #(?P<call_number>\d+) with cursor=(?P<cursor>\S+)$"
    )),
    ("cursor_progress", re.compile(
        r"^Keyword id=(?P<keyword_id>\d+): cursor progressing from (?P<from_cursor>\S+) to (?P<to_cursor>\S+)$"
    )),
    ("progress_saved", re.compile(
        r"^Progress saved to (?P<file>.*): last_processed_id=(?P<last_processed_id>\S+)$"
    )),
    ("progress_reset_noop", re.compile(
        r"^Progress file (?P<file>.*) did not exist; nothing to reset$"
    )),
]

# ==========================================================
# INFO message shapes (src/main.py, src/scraper.py,
# src/progress.py, src/config_loader.py)
# ==========================================================

_INFO_PATTERNS = [
    ("run_started", re.compile(r"^=== TikTok keyword scraper run starting ===$")),
    ("settings", re.compile(
        r"^Settings: period=(?P<period>\S+) sorting=(?P<sorting>\S+) country=(?P<country>\S+) "
        r"match_exactly=(?P<match_exactly>\S+) author_stats=(?P<author_stats>\S+) "
        r"max_posts=(?P<max_posts>\d+) config=(?P<config>\S+) outdir=(?P<outdir>\S+) "
        r"batch_size=(?P<batch_size>\d+)$"
    )),
    ("batch_selected", re.compile(
        r"^Batch mode: processing (?P<in_batch>\d+) keyword\(s\) this run "
        r"\(batch_size=(?P<batch_size>\d+), (?P<total_enabled>\d+) total enabled, "
        r"starting after id=(?P<last_processed_id>\S+)\), ids=(?P<ids>\[.*?\])(?P<wrapped>.*)$"
    )),
    ("dedup_set_loaded", re.compile(
        r"^Loaded (?P<count>\d+) existing post_id\(s\) from (?P<file>.*) for this run's dedup set$"
    )),
    ("batch_cursor_not_advanced", re.compile(
        r"^Batch mode: progress cursor not advanced due to the abort above; "
        r"the next run will retry starting from the same keywords\.$"
    )),
    ("batch_cursor_advanced", re.compile(
        r"^Batch mode: last_processed_id is now (?P<last_processed_id>\S+)\. "
        r"The next run continues from there \(wrapping back to the lowest id "
        r"once the list is exhausted\)\.$"
    )),
    ("run_summary_started", re.compile(r"^=== Run summary ===$")),
    ("keyword_summary", re.compile(
        r"^Keyword id=(?P<keyword_id>\d+): (?P<count>\d+) posts collected$"
    )),
    ("run_total", re.compile(
        r"^Total posts collected across all keywords: (?P<total>\d+)$"
    )),
    ("run_finished", re.compile(r"^=== TikTok keyword scraper run finished ===$")),

    ("keyword_started", re.compile(
        r"^Processing keyword id=(?P<keyword_id>\d+) keyword=(?P<keyword>.*)$"
    )),
    ("api_call_result", re.compile(
        r"^Keyword id=(?P<keyword_id>\d+): call #(?P<call_number>\d+) returned (?P<count>\d+) "
        r"posts \(cursor was (?P<cursor>\S+)\)$"
    )),
    ("pagination_complete", re.compile(
        r"^Keyword id=(?P<keyword_id>\d+): no nextCursor returned, pagination complete "
        r"after (?P<calls>\d+) call\(s\)$"
    )),
    ("max_posts_reached", re.compile(
        r"^Keyword id=(?P<keyword_id>\d+): reached max_posts=(?P<max_posts>\d+), "
        r"stopping pagination$"
    )),
    ("keyword_fetched", re.compile(
        r"^Keyword id=(?P<keyword_id>\d+) \((?P<keyword>.*?)\): fetched (?P<count>\d+) "
        r"post\(s\) from the API this run$"
    )),
    ("duplicates_skipped", re.compile(
        r"^Keyword id=(?P<keyword_id>\d+): skipped (?P<count>\d+) duplicate post\(s\) "
        r"already saved in (?P<file>.*)$"
    )),
    ("no_new_posts", re.compile(
        r"^Keyword id=(?P<keyword_id>\d+): no new \(non-duplicate\) posts to save$"
    )),
    ("posts_appended", re.compile(
        r"^Keyword id=(?P<keyword_id>\d+): appended (?P<count>\d+) new row\(s\) to (?P<file>.*)$"
    )),
    ("raw_posts_appended", re.compile(
        r"^Keyword id=(?P<keyword_id>\d+): appended (?P<count>\d+) new raw post\(s\) to (?P<file>.*)$"
    )),
    ("keyword_finished", re.compile(
        r"^Keyword id=(?P<keyword_id>\d+) \((?P<keyword>.*?)\): finished with (?P<count>\d+) "
        r"new \(non-duplicate\) post\(s\) saved$"
    )),

    ("progress_config_mismatch", re.compile(
        r"^Progress file (?P<file>.*) does not match current config (?P<config>.*); "
        r"starting from the beginning$"
    )),
    ("progress_reset", re.compile(
        r"^Progress file (?P<file>.*) removed; next batch starts from the beginning$"
    )),

    ("config_loaded", re.compile(
        r"^Config loaded from (?P<file>.*): (?P<total>\d+) total keywords, "
        r"(?P<enabled>\d+) enabled, (?P<skipped>\d+) skipped$"
    )),
    ("config_skipped_ids", re.compile(
        r"^Skipped keyword ids \(enabled=false\): (?P<ids>\[.*?\])$"
    )),
]

# ==========================================================
# WARNING message shapes (src/main.py, src/scraper.py,
# src/progress.py, src/flatten.py)
# ==========================================================

_WARNING_PATTERNS = [
    ("lock_conflict", re.compile(
        r"^Another run is already in progress \(lock file (?P<lock_file>.*) is held by "
        r"another process\)\. Skipping this run rather than writing to the shared output "
        r"files concurrently - it will be picked up on the next scheduled run\.$"
    )),
    ("no_enabled_keywords", re.compile(
        r"^No enabled keywords found in (?P<config>.*)\. Nothing to do\.$"
    )),
    ("batch_size_too_large", re.compile(
        r"^Batch mode: --batch-size=(?P<batch_size>\d+) is larger than the number of "
        r"enabled keywords \((?P<total>\d+)\); processing all (?P<processed>\d+) "
        r"available keyword\(s\) this run instead$"
    )),
    ("run_aborted_early", re.compile(
        r"^Run aborted early due to repeated API errors - only (?P<attempted>\d+) of "
        r"(?P<selected>\d+) selected keyword\(s\) were attempted this run\.$"
    )),

    ("author_stats_cost_warning", re.compile(
        r"^get_author_stats=True for keyword id=(?P<keyword_id>\d+): unit cost per call "
        r"is \(1 \+ posts_returned\) instead of the flat per-call cost$"
    )),
    ("network_error_retry", re.compile(
        r"^Keyword id=(?P<keyword_id>\d+): transient network error on call #(?P<call_number>\d+) "
        r"\(attempt (?P<attempt>\d+)/(?P<max_attempts>\d+)\): (?P<error>.*) - "
        r"retrying in (?P<delay>\d+)s$"
    )),

    ("progress_unreadable", re.compile(
        r"^Could not read progress file (?P<file>.*) \((?P<reason>.*)\); "
        r"starting from the beginning$"
    )),
    ("progress_invalid_cursor", re.compile(
        r"^Progress file (?P<file>.*) has an invalid 'last_processed_id' field; "
        r"starting from the beginning$"
    )),

    ("timestamp_parse_failed", re.compile(
        r"^Could not parse create_time value (?P<value>.*) as a timestamp$"
    )),
]

# ==========================================================
# ERROR message shapes (src/main.py, src/scraper.py,
# src/flatten.py)
# ==========================================================
#
# Same reasoning as mastodon_log_parser.py: there's no tag to fall back on
# for ERROR events either, so every ERROR line still needs its own shape
# regex just to know what kind of error it is -- "details" is populated
# for ERROR events too, from the same regex that produces event_type.

_ERROR_PATTERNS = [
    ("token_missing", re.compile(
        r"^ENSEMBLEDATA_TOKEN environment variable is not set\. "
        r"Set it \(see \.env\.example\) before running the scraper\.$"
    )),
    ("config_load_failed", re.compile(
        r"^Failed to load config: (?P<error>.*)$"
    )),
    ("keyword_first_call_failed", re.compile(
        r"^Keyword id=(?P<keyword_id>\d+) \((?P<keyword>.*?)\) failed before fetching any "
        r"data: status_code=(?P<status_code>\S+) detail=(?P<detail>.*)$"
    )),
    ("systemic_abort", re.compile(
        r"^Aborting run after (?P<count>\d+) consecutive API error\(s\) "
        r"\(status_code=(?P<status_code>\S+), detail=(?P<detail>.*?)\)\. This may indicate "
        r"an expired or invalid subscription/token, or a temporary account-level API issue "
        r"- check your EnsembleData account\. The rotation cursor will NOT be advanced, so "
        r"the next run retries starting from these same keywords\.$"
    )),

    ("ed_error", re.compile(
        r"^EDError while scraping keyword id=(?P<keyword_id>\d+) \((?P<keyword>.*?)\) "
        r"on call #(?P<call_number>\d+): (?P<error>.*)$"
    )),
    ("unexpected_scrape_error", re.compile(
        r"^Unexpected error while scraping keyword id=(?P<keyword_id>\d+) "
        r"\((?P<keyword>.*?)\) on call #(?P<call_number>\d+)$"
    )),

    ("unhandled_keyword_exception", re.compile(
        r"^Unhandled exception while processing keyword id=(?P<keyword_id>\d+) "
        r"\((?P<keyword>.*?)\); continuing to next keyword$"
    )),

    ("flatten_failed", re.compile(
        r"^Failed to flatten post at index (?P<index>\d+), skipping it$"
    )),
]


def _match_first(patterns, message):
    for event_type, pattern in patterns:
        m = pattern.match(message)
        if m:
            return event_type, _typed(m.groupdict())
    return None, {}


_INT_FIELDS = {
    "in_batch", "batch_size", "total_enabled", "count", "max_posts",
    "period_days", "total", "enabled", "skipped", "calls", "call_number",
    "attempt", "max_attempts", "delay", "attempted", "selected", "processed",
    "index",
}

_FLOAT_FIELDS = set()


def _typed(details):
    """Convert the regex's raw string captures into int/None where the
    original %-format argument was one, same spirit as
    mastodon_log_parser.py's own _typed() helper."""

    for key, value in list(details.items()):
        if value is None:
            continue
        if value == "None":
            details[key] = None
        elif key in _INT_FIELDS and value.isdigit():
            details[key] = int(value)
        elif key in ("keyword_id", "last_processed_id", "from_cursor", "to_cursor", "cursor") and value.isdigit():
            details[key] = int(value)

    return details


def parse_log_lines(lines):
    events = []

    current_error = None

    for line in lines:

        line = line.rstrip()

        if not line:
            continue

        match = LOG_PATTERN.match(line)

        #
        # Continuation lines: real Python tracebacks from logger.exception()
        # calls (scraper.py's "Unexpected error..."/"Failed to flatten...",
        # main.py's "Unhandled exception...") and exc_info=True calls
        # (scraper.py's "EDError while scraping...").
        #
        if not match:
            if current_error is not None:
                current_error["traceback"] += "\n" + line
            continue

        timestamp = datetime.strptime(
            match.group("timestamp"),
            "%Y-%m-%d %H:%M:%S"
        )

        level = match.group("level")
        module = _clean_module(match.group("name"))
        message = match.group("message").strip()

        #
        # Finish previous error
        #
        if current_error and level != "ERROR":
            events.append(current_error)
            current_error = None

        #
        # ERROR
        #
        if level == "ERROR":

            if current_error is not None:
                events.append(current_error)

            event_type, details = _match_first(_ERROR_PATTERNS, message)

            current_error = {
                "timestamp": timestamp.isoformat(),
                "date": timestamp.strftime("%Y-%m-%d"),
                "time": timestamp.strftime("%H:%M:%S"),
                "hour": timestamp.hour,
                "minute": timestamp.minute,
                "level": level,
                "module": module,
                "message": message,
                "event_type": event_type,
                "details": details,
                "traceback": ""
            }

            continue

        #
        # DEBUG/INFO/WARNING
        #
        if level == "DEBUG":
            patterns = _DEBUG_PATTERNS
        elif level == "INFO":
            patterns = _INFO_PATTERNS
        else:
            patterns = _WARNING_PATTERNS

        event_type, details = _match_first(patterns, message)

        event = {
            "timestamp": timestamp.isoformat(),
            "date": timestamp.strftime("%Y-%m-%d"),
            "time": timestamp.strftime("%H:%M:%S"),
            "hour": timestamp.hour,
            "minute": timestamp.minute,
            "level": level,
            "module": module,
            "message": message,
            "event_type": event_type,
            "details": details
        }

        events.append(event)

    if current_error:
        events.append(current_error)

    return events
