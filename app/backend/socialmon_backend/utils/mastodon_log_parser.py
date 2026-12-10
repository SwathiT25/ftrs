import re
from datetime import datetime

# Unlike facebook_log_parser.py / instagram_log_parser.py, there is no
# "[execution_id] [TAG]" segment to key off of here. src/mastodon.py's own
# setup_logging() uses a plain
#   '%(asctime)s [%(levelname)s] %(message)s'
# formatter -- every line is just a timestamp, a level, and free-form text.
# So instead of extracting an explicit module/tag first, this parser
# classifies each line by matching the *message itself* against an
# ordered list of shape regexes (one per logger.info/warning/error() call
# site in mastodon.py), producing an "event_type" that plays the same role
# facebook_log_parser.py's "module" does. A line whose message matches none
# of the known shapes still becomes an event (event_type=None, details={}) --
# nothing is ever silently dropped.
LOG_PATTERN = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})"
    r"\s+\[(?P<level>INFO|WARNING|ERROR)\]"
    r"\s+(?P<message>.*)$"
)

# ==========================================================
# INFO message shapes
# ==========================================================

_INFO_PATTERNS = [
    ("run_started", re.compile(r"^=== Collection run started ===$")),
    ("nothing_to_do", re.compile(r"^Nothing to do -- exiting\.$")),
    ("batch_selected", re.compile(
        r"^Batch for this run \((?P<in_batch>\d+) of (?P<enabled_total>\d+) enabled\): "
        r"(?P<entries>.*)$"
    )),
    ("collecting_hashtag", re.compile(
        r"^Collecting #(?P<hashtag>.+?) \(known total=(?P<known_total>\d+), "
        r"since_id for this tag=(?P<since_id>[^,]+), window=last (?P<window_hours>\d+)h, "
        r"cutoff=(?P<cutoff>.*)\)$"
    )),
    ("api_request", re.compile(
        r"^GET (?P<url>\S+) -> (?P<status_code>\d+) "
        r"\(remaining=(?P<remaining>[^,]*), reset=(?P<reset>[^)]*)\)$"
    )),
    ("rate_limit_pause", re.compile(
        r"^Rate limit nearly exhausted\. Sleeping (?P<wait_seconds>[\d.]+)s before next request\.$"
    )),
    ("pagination_cap_hit", re.compile(
        r"^#(?P<hashtag>.+?): hit max_pages_per_run \((?P<max_pages>\d+)\) -- "
        r"more history may remain, will continue from since_id next run$"
    )),
    ("hashtag_finished", re.compile(
        r"^#(?P<hashtag>.+?): \+(?P<new_posts>\d+) new posts "
        r"\(known total across all hashtags=(?P<known_total>\d+)\)$"
    )),
    ("posts_appended", re.compile(
        r"^Appended (?P<count>\d+) new post\(s\) to (?P<file>.*)$"
    )),
    ("run_finished", re.compile(
        r"^=== Collection run finished: (?P<total_new>\d+) new posts total ===$"
    )),
]

# ==========================================================
# WARNING message shapes
# ==========================================================

_WARNING_PATTERNS = [
    ("lock_stale_cleared", re.compile(
        r"^(?P<lock_file>.*) is (?P<age_hours>[\d.]+)h old, past the (?P<threshold_hours>\d+)h "
        r"staleness threshold -- assuming a previous run crashed without cleaning up, "
        r"and clearing it\.$"
    )),
    ("no_hashtags_configured", re.compile(
        r"^No hashtags configured in (?P<config_path>.*)$"
    )),
    ("cursor_unreadable", re.compile(
        r"^Could not read (?P<cursor_file>.*?) \((?P<reason>.*)\); "
        r"starting from the first hashtag\.$"
    )),
    ("output_line_unreadable", re.compile(
        r"^Skipping unreadable line (?P<line_num>\d+) in (?P<file>.*?) \((?P<reason>.*)\)$"
    )),
    ("network_error_retry", re.compile(
        r"^Network error on (?P<url>\S+) \(attempt (?P<attempt>\d+)/(?P<max_retries>\d+)\): "
        r"(?P<error>.*)$"
    )),
    ("rate_limited_retry", re.compile(
        r"^Rate limited\. Sleeping (?P<wait_seconds>[\d.]+)s until reset\.$"
    )),
    ("server_error_retry", re.compile(
        r"^Server error (?P<status_code>\d+) \(attempt (?P<attempt>\d+)/(?P<max_retries>\d+)\)$"
    )),
]

# ==========================================================
# ERROR message shapes
# ==========================================================
#
# Unlike facebook_log_parser.py (which leaves ERROR events as raw
# message+traceback with no per-shape parsing, since it already gets a
# "module" tag for free from the log format), every ERROR line here still
# needs its own shape regex just to know *what kind* of error it is --
# there's no tag to fall back on. So "details" is populated for ERROR
# events too, from the same regex that produces event_type.

_ERROR_PATTERNS = [
    # More specific "(age ...)" shape must be tried before the plain one --
    # both start with "<lock_file> already exists".
    ("lock_conflict", re.compile(
        r"^(?P<lock_file>.*) already exists \(age (?P<age_hours>[\d.]+)h\) -- "
        r"another run appears to be in progress\. Exiting without doing anything\.$"
    )),
    ("lock_conflict", re.compile(
        r"^(?P<lock_file>.*) already exists -- another run appears to be in progress\. "
        r"Exiting without doing anything\.$"
    )),
    ("config_not_found", re.compile(
        r"^Config file not found at (?P<config_path>.*)$"
    )),
    ("config_invalid_json", re.compile(
        r"^Config file is not valid JSON: (?P<error>.*)$"
    )),
    ("config_validation_failed", re.compile(
        r"^(?P<config_path>.*) has (?P<problem_count>\d+) problem\(s\) -- "
        r"refusing to run until these are fixed:$"
    )),
    # "after N attempts" has no free-text tail, so try it before the
    # ": <error>" shape below to avoid that one's greedy capture ever
    # swallowing it.
    ("giving_up_after_retries", re.compile(
        r"^Giving up on (?P<url>\S+) after (?P<max_retries>\d+) attempts$"
    )),
    ("giving_up_error", re.compile(
        r"^Giving up on (?P<url>\S+): (?P<error>.*)$"
    )),
    ("hashtag_collection_error", re.compile(
        r"^Unhandled error collecting #(?P<hashtag>.+)$"
    )),
    ("run_aborted", re.compile(
        r"^Unhandled error -- aborting run\.$"
    )),
]


def _match_first(patterns, message):
    for event_type, pattern in patterns:
        m = pattern.match(message)
        if m:
            return event_type, _typed(m.groupdict())
    return None, {}


def _typed(details):
    """Convert the regex's raw string captures into int/float/None where the
    original %-format argument was one, same spirit as facebook_log_parser.py's
    int()/float() conversions on its own captured groups."""

    for key, value in list(details.items()):
        if value is None:
            continue
        if value == "None":
            details[key] = None
        elif key in ("in_batch", "enabled_total", "known_total", "new_posts",
                     "max_pages", "status_code", "attempt", "max_retries",
                     "line_num", "count", "total_new", "problem_count",
                     "threshold_hours") and value.isdigit():
            details[key] = int(value)
        elif key in ("age_hours", "wait_seconds") and re.fullmatch(r"[\d.]+", value):
            details[key] = float(value)
        elif key in ("since_id", "remaining") and value.isdigit():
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
        # Continuation lines: real Python tracebacks (from logger.exception())
        # and validate_config()'s own "\n  - problem1\n  - problem2" tail,
        # both embedded as extra physical lines under one ERROR line.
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

            # A second matched ERROR line can only be a second, distinct
            # error, so flush whatever was open before starting the new one
            # -- same reasoning as facebook_log_parser.py.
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
            "message": message,
            "event_type": event_type,
            "details": details
        }

        events.append(event)

    if current_error:
        events.append(current_error)

    return events
