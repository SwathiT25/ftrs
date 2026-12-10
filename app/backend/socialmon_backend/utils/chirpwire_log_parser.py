import re
from datetime import datetime

# Same shape as twitter_log_parser.py, not weibo_log_parser.py's
# self-describing [CATEGORY] tag format: logging_setup.py's own
# setup_logging() uses '%(asctime)s %(levelname)-8s [run=%(run_id)s]
# %(name)s: %(message)s' (always with a run id - new_run_id() runs before
# setup_logging() in run_once.py's main(), so "[run=...]" is always
# present in practice, but the group is kept optional defensively, same
# as twitter_log_parser.py's). The bracket literally contains "run=<id>",
# not a bare id, which is the one structural difference from Twitter's
# "[<run_id>]".
#
# The logger name ("chirpwire", "chirpwire.collector", "chirpwire.client",
# "chirpwire.hashtag_db", "chirpwire.storage", "chirpwire.run_tracking" -
# see each module's own logging.getLogger(...) call) is too coarse alone
# to tell messages apart, so every INFO/WARNING/ERROR message is matched
# against an ordered list of shape regexes, same approach as
# twitter_log_parser.py/mastodon_log_parser.py. Every pattern below was
# checked against either a real line in logs/collector.log or the exact
# logger.*() call site that produces it (collector.py, client.py,
# hashtag_db.py, run_tracking.py, storage.py, run_once.py) - there is no
# message shape here that wasn't verified against the source.
LOG_PATTERN = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:,\d{3})?)"
    r"\s+(?P<level>INFO|WARNING|ERROR)"
    r"\s+(?:\[run=(?P<run_id>[^\]]*)\]\s+)?"
    r"(?P<name>[A-Za-z0-9_.]+):\s*"
    r"(?P<message>.*)$"
)


def _clean_module(name):
    if name.startswith("chirpwire."):
        return name[len("chirpwire."):]
    return name


def _strip_matching_quotes(raw):
    """Python's %r on relative_time_text (collector.py) wraps it in quotes
    (usually single, unless the text itself contains one). Strip one
    matching pair if present, same spirit as weibo_log_parser.py's
    quote-stripping for 'Keyword='中国海军基地''."""
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        return raw[1:-1]
    return raw


# ==========================================================
# INFO message shapes
# ==========================================================

_INFO_PATTERNS = [
    # collector.py: fetched>0 branch. "duplicates=" is optional - the
    # earliest real run (2026-10-13, run id with no "-<hex>" suffix either,
    # also tolerated by LOG_PATTERN's permissive run_id group) predates
    # that field being added to the log line; every run since includes it.
    ("hashtag_collected", re.compile(
        r"^Hashtag '(?P<hashtag>.+?)' \(id=(?P<hashtag_id>\d+)\): "
        r"fetched=(?P<fetched>\d+) new=(?P<new>\d+) "
        r"(?:duplicates=(?P<duplicates>\d+) )?"
        r"pages=(?P<pages>\d+) duration=(?P<duration_seconds>[\d.]+)s "
        r"stop_reason=(?P<stop_reason>\S+)$"
    )),
    # collector.py: fetched==0, no prior data on file (not a concern)
    ("hashtag_empty_no_prior_data", re.compile(
        r"^Hashtag '(?P<hashtag>.+?)' \(id=(?P<hashtag_id>\d+)\) returned 0 items "
        r"\(no prior data on file either\)\. stop_reason=(?P<stop_reason>\S+)$"
    )),
    # run_once.py: dry run entrypoint
    ("dry_run_started", re.compile(
        r"^\[DRY RUN\] Starting dry run for (?P<count>\d+) hashtag\(s\) using saved fixtures\.$"
    )),
    ("no_cookie_configured", re.compile(
        r"^No CHIRPWIRE_COOKIE set in \.env - proceeding unauthenticated\.$"
    )),
    ("run_started", re.compile(
        r"^Starting run for (?P<count>\d+) hashtag\(s\)\.$"
    )),
    ("run_complete", re.compile(
        r"^Run complete: (?P<processed>\d+) hashtag\(s\) processed, "
        r"(?P<errors>\d+) error\(s\)\.$"
    )),
    ("run_summary", re.compile(
        r"^Run summary: status=(?P<status>\S+) items=(?P<items_processed>\d+) "
        r"rows_collected=(?P<rows_collected>\d+) rows_inserted=(?P<rows_inserted>\d+) "
        r"duplicates_skipped=(?P<duplicates_skipped>\d+) warnings=(?P<warnings>\d+) "
        r"errors=(?P<errors>\d+) duration=(?P<duration_seconds>[\d.]+)s$"
    )),
]

# ==========================================================
# WARNING message shapes
# ==========================================================

_WARNING_PATTERNS = [
    # collector.py: fetched==0 but prior data exists - operationally notable
    ("hashtag_empty_despite_prior_data", re.compile(
        r"^Hashtag '(?P<hashtag>.+?)' \(id=(?P<hashtag_id>\d+)\) returned 0 items this run "
        r"despite having prior collected data - could mean the topic has gone quiet, "
        r"or requests are being blocked/filtered\. Investigate if this repeats\. "
        r"stop_reason=(?P<stop_reason>\S+)$"
    )),
    # collector.py: a post's relative-time text didn't match any known phrasing
    ("unparseable_relative_time", re.compile(
        r"^Hashtag '(?P<hashtag>.+?)': post (?P<post_id>\S+) has an unparseable "
        r"relative-time string \((?P<relative_time_text>.+?)\) - "
        r"it will bypass the lookback filter\.$"
    )),
    # run_once.py: nothing loaded from monitor_targets this run
    ("no_hashtags_configured", re.compile(
        r"^No hashtags configured or available - nothing to do\.$"
    )),
    # run_once.py: FileLock contention (another run_once.py still in progress)
    ("lock_busy", re.compile(
        r"^Another run_once\.py is already in progress - exiting without doing work\.$"
    )),
    # hashtag_db.py: a monitor_targets row has no extra.src_id, skipped
    ("hashtag_missing_src_id", re.compile(
        r"^Skipping monitor_targets row with value=(?P<value>.+?): no extra\.src_id set\.$"
    )),
    # storage.py: a line in output.jsonl didn't parse as JSON
    ("storage_unparseable_line", re.compile(
        r"^Skipping unparseable line in (?P<path>\S+)$"
    )),
    # client.py: four retry-loop warning shapes, one per failure kind
    ("transport_error", re.compile(
        r"^Transport error on (?P<path>\S+) \(attempt (?P<attempt>\d+)/(?P<max_retries>\d+)\): "
        r"(?P<error>.*)$"
    )),
    ("unexpected_http_status", re.compile(
        r"^Unexpected HTTP status (?P<status_code>\d+) on (?P<path>\S+) "
        r"\(attempt (?P<attempt>\d+)/(?P<max_retries>\d+)\)$"
    )),
    ("non_json_response", re.compile(
        r"^Non-JSON response on (?P<path>\S+) \(attempt (?P<attempt>\d+)/(?P<max_retries>\d+)\) "
        r"- possible block/challenge page$"
    )),
    ("unexpected_json_shape", re.compile(
        r"^Unexpected JSON shape on (?P<path>\S+) \(attempt (?P<attempt>\d+)/(?P<max_retries>\d+)\): "
        r"keys=(?P<keys>\[.*\])$"
    )),
    ("unrecognized_response_shape", re.compile(
        r"^Unrecognized response shape on (?P<path>\S+) "
        r"\(attempt (?P<attempt>\d+)/(?P<max_retries>\d+)\): (?P<data>.*)$"
    )),
]

# ==========================================================
# ERROR message shapes
# ==========================================================
#
# Same reasoning as twitter_log_parser.py/mastodon_log_parser.py: no tag
# beyond the logger name, so every ERROR line still needs its own shape
# regex. "hashtag_unexpected_error" and "hashtags_load_failed" are the
# only two sites logged with exc_info=True (collector.py / run_once.py),
# so those are the only ones that can carry a continuation traceback.

_ERROR_PATTERNS = [
    ("hashtag_failed_after_retries", re.compile(
        r"^Hashtag '(?P<hashtag>.+?)' failed after retries: (?P<error>.*)$"
    )),
    ("hashtag_unexpected_error", re.compile(
        r"^Hashtag '(?P<hashtag>.+?)' failed with an unexpected error "
        r"\(not a known API/network failure - likely a bug\): (?P<error>.*)$"
    )),
    ("hashtags_load_failed", re.compile(
        r"^Failed to load hashtags: (?P<error>.*)$"
    )),
    ("pipeline_runs_db_write_failed", re.compile(
        r"^Failed to write run summary to chirpwire_pipeline_runs: (?P<error>.*)$"
    )),
    ("pipeline_runs_jsonl_write_failed", re.compile(
        r"^Failed to append run summary to (?P<path>\S+): (?P<error>.*)$"
    )),
]

_INT_FIELDS = (
    "hashtag_id", "fetched", "new", "duplicates", "pages", "count",
    "processed", "errors", "items_processed", "rows_collected",
    "rows_inserted", "duplicates_skipped", "warnings", "attempt",
    "max_retries", "status_code",
)

_FLOAT_FIELDS = (
    "duration_seconds",
)

# Fields captured from a %r-formatted source value (collector.py's
# relative_time_text, hashtag_db.py's value) - repr() wraps them in a
# matching quote pair that needs stripping, same as relative_time_text.
_QUOTED_FIELDS = (
    "relative_time_text",
    "value",
)


def _match_first(patterns, message):
    for event_type, pattern in patterns:
        m = pattern.match(message)
        if m:
            return event_type, _typed(m.groupdict())
    return None, {}


def _typed(details):
    """Convert the regex's raw string captures into int/float where the
    field is known-numeric, plus the one %r-quoted field
    (relative_time_text). Same spirit as twitter_log_parser.py's own
    _typed()."""

    for key, value in list(details.items()):
        if value is None:
            continue
        if key in _INT_FIELDS and value.isdigit():
            details[key] = int(value)
        elif key in _FLOAT_FIELDS and re.fullmatch(r"[\d.]+", value):
            details[key] = float(value)
        elif key in _QUOTED_FIELDS:
            details[key] = _strip_matching_quotes(value)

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
        # Continuation lines: a real Python traceback (logger.error(...,
        # exc_info=True) - see hashtag_unexpected_error / hashtags_load_failed
        # above) embedded as extra physical lines under one ERROR line.
        #
        if not match:
            if current_error is not None:
                current_error["traceback"] += "\n" + line
            continue

        raw_timestamp = match.group("timestamp")

        try:
            timestamp = datetime.strptime(raw_timestamp, "%Y-%m-%d %H:%M:%S,%f")
        except ValueError:
            timestamp = datetime.strptime(raw_timestamp, "%Y-%m-%d %H:%M:%S")

        level = match.group("level")
        run_id = match.group("run_id")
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
                "run_id": run_id,
                "message": message,
                "event_type": event_type,
                "details": details,
                "traceback": ""
            }

            continue

        #
        # INFO/WARNING
        #
        event_type, details = _match_first(
            _INFO_PATTERNS if level == "INFO" else _WARNING_PATTERNS,
            message
        )

        event = {
            "timestamp": timestamp.isoformat(),
            "date": timestamp.strftime("%Y-%m-%d"),
            "time": timestamp.strftime("%H:%M:%S"),
            "hour": timestamp.hour,
            "minute": timestamp.minute,
            "level": level,
            "module": module,
            "run_id": run_id,
            "message": message,
            "event_type": event_type,
            "details": details
        }

        events.append(event)

    if current_error:
        events.append(current_error)

    return events
