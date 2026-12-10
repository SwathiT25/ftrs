import re
from datetime import datetime

# Unlike mastodon_log_parser.py / twitter_log_parser.py, this format is
# already self-describing -- every line carries an explicit [CATEGORY] tag
# (EXECUTION, CONFIG, ACCOUNT, MODE, API, COLLECTION, FILTER, OUTPUT,
# REJECTED, WRITE_FAILURE, RETRY, FAILURE, STARTUP, SUMMARY, BUDGET -- see
# README.md's "Logs" section) and its own fields as a flat, consistent
# "Key=value | Key2=value2" convention (the README's own words). So
# classification doesn't need per-message shape regexes the way
# mastodon_log_parser.py's does -- event_type is just the category tag,
# lowercased, same role facebook_log_parser.py's/tiktok_log_parser.py's
# "module" field plays. "details" is built generically by splitting the
# Key=value pairs and converting each value's type (int/float/bool/None),
# rather than one hand-written regex per category -- this also means a
# category not yet seen in real logs still parses correctly, since nothing
# here is hard-coded to a specific category's field names.
#
# The run-id bracket does NOT require a "RUN-" prefix, even though
# README.md's own example shows one ("[RUN-20260919-145450]"): real log
# lines confirm the scraper's run-id format was changed at some point to
# the same bare "YYYYMMDDTHHMMSSZ-<hex>" style TikTok's/Twitter's own
# scrapers use ("[20261026T062750Z-52d83d]"), with no update to the
# README. Both formats genuinely coexist in the real log file (older runs
# use "RUN-...", the most recent ones don't), so the pattern accepts
# whatever's inside the brackets rather than requiring either specific
# shape.
LOG_PATTERN = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})"
    r"\s*\|\s*(?P<level>INFO|WARNING|ERROR)"
    r"\s*\|\s*\[(?P<run_id>[^\]]+)\]"
    r"\s+\[(?P<category>[A-Z_]+)\]"
    r"\s*(?P<rest>.*)$"
)

_FIELD_SPLIT = re.compile(r"\s*\|\s*")
_CAMEL_BOUNDARY = re.compile(r"(?<!^)(?=[A-Z])")


def _snake(key):
    """PascalCase/camelCase field name -> snake_case, e.g. MaxPages ->
    max_pages, DurationSeconds -> duration_seconds."""
    return _CAMEL_BOUNDARY.sub("_", key).lower()


def _typed_value(raw):
    raw = raw.strip()

    if raw in ("None", "null", ""):
        return None

    if raw.lower() == "true":
        return True

    if raw.lower() == "false":
        return False

    if re.fullmatch(r"-?\d+", raw):
        return int(raw)

    if re.fullmatch(r"-?\d+\.\d+", raw):
        return float(raw)

    # Keyword='中国海军基地' -> keyword: "中国海军基地" (quotes stripped)
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1]

    return raw


def _parse_fields(rest):
    """"Key=value | Key2=value2" -> {snake_case_key: typed_value}. A
    segment with no "=" at all (e.g. [EXECUTION]'s free-text outcome,
    "Weibo scraper started") is kept whole under "status" instead, since
    it isn't really a key=value pair."""
    rest = rest.strip()

    if not rest:
        return {}

    details = {}

    for segment in _FIELD_SPLIT.split(rest):
        if not segment:
            continue
        if "=" not in segment:
            details["status"] = segment.strip()
            continue
        key, _, value = segment.partition("=")
        details[_snake(key.strip())] = _typed_value(value)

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
        # Continuation lines: a real Python traceback (an unexpected
        # crash -- README's "the full traceback, via Python's standard
        # exception logging") embedded as extra physical lines under one
        # ERROR line.
        #
        if not match:
            if current_error is not None:
                current_error["traceback"] += "\n" + line
            continue

        timestamp = datetime.strptime(
            match.group("timestamp"),
            "%Y-%m-%d %H:%M:%S",
        )

        level = match.group("level")
        run_id = match.group("run_id")
        category = match.group("category")
        event_type = category.lower()
        details = _parse_fields(match.group("rest"))

        # A readable one-line summary for the message field, same spirit
        # as every other parser's "message" -- the free-text status when
        # there is one (EXECUTION), else the raw Key=value tail.
        message = details.get("status") or match.group("rest").strip()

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

            current_error = {
                "timestamp": timestamp.isoformat(),
                "date": timestamp.strftime("%Y-%m-%d"),
                "time": timestamp.strftime("%H:%M:%S"),
                "hour": timestamp.hour,
                "minute": timestamp.minute,
                "level": level,
                "category": category,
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
        event = {
            "timestamp": timestamp.isoformat(),
            "date": timestamp.strftime("%Y-%m-%d"),
            "time": timestamp.strftime("%H:%M:%S"),
            "hour": timestamp.hour,
            "minute": timestamp.minute,
            "level": level,
            "category": category,
            "run_id": run_id,
            "message": message,
            "event_type": event_type,
            "details": details
        }

        events.append(event)

    if current_error:
        events.append(current_error)

    return events
