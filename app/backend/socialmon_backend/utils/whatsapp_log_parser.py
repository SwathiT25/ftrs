"""
Log parser for the WhatsApp Channel Scraper (data-scraping.py).

The WhatsApp scraper writes plain `logging` module output in the form:

    2026-07-18 20:57:04 | INFO     | Channel 'BBC News' opened automatically
    2026-07-18 20:57:04 | ERROR    | Automatic open failed for 'X' on attempt 1
    2026-07-18 20:57:04 | ERROR    | Traceback (most recent call last):
      File "...data-scraping.py", line 470, in open_channel
        channel_element = WebDriverWait(driver, AUTO_OPEN_WAIT_SECONDS).until(
    ...
    selenium.common.exceptions.InvalidSessionIdException: Message: ...

This is meaningfully different from the YouTube/LinkedIn/Snapchat pipeline
log format (utils/log_parser.py), which uses comma-millisecond timestamps
and explicit ERROR_START / ERROR_END markers around structured error
blocks. The WhatsApp scraper instead:

- Uses second-precision timestamps (no milliseconds).
- Uses four levels: INFO, WARNING, ERROR, DEBUG.
- Emits raw Python tracebacks as free-form lines with NO log-line prefix
  at all (they are simply the next physical lines in the file), ending
  as soon as the next line matches the standard log pattern again.

This parser treats any line that does not match the standard
`timestamp | LEVEL | message` pattern as a continuation of the traceback
belonging to the most recently parsed event.
"""

import re
from datetime import datetime


LOG_PATTERN = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2}"
    r"\s+"
    r"\d{2}:\d{2}:\d{2})"
    r"\s*\|\s*"
    r"(?P<level>INFO|WARNING|ERROR|DEBUG)"
    r"\s*\|\s*"
    r"(?P<message>.*)$"
)

IGNORED_MESSAGES = {
    "",
    "====================================",
}

#
# Best-effort extraction of extra structured fields from well known
# WhatsApp scraper log messages, purely to make the log viewer more
# useful (channel name, scroll progress, post counts, etc). None of
# these are required for the parser to function.
#

CHANNEL_OPEN_RE = re.compile(r"^OPENING CHANNEL:\s*(?P<channel>.+)$")
CHANNEL_DONE_RE = re.compile(r"^CHANNEL COMPLETED:\s*(?P<channel>.+)$")
NEW_POSTS_RE = re.compile(r"^NEW POSTS:\s*(?P<count>\d+)$")
TOTAL_POSTS_RE = re.compile(r"^TOTAL POSTS:\s*(?P<count>\d+)$")
SCROLL_RE = re.compile(
    r"^Historical Scroll:\s*(?P<scroll>\d+)\s*\|\s*Messages Loaded:\s*(?P<loaded>\d+)$"
)


def _extract_context(message: str):

    match = CHANNEL_OPEN_RE.match(message)
    if match:
        return {"channel": match.group("channel"), "event_type": "channel_open"}

    match = CHANNEL_DONE_RE.match(message)
    if match:
        return {"channel": match.group("channel"), "event_type": "channel_completed"}

    match = NEW_POSTS_RE.match(message)
    if match:
        return {
            "event_type": "new_posts",
            "new_posts": int(match.group("count")),
        }

    match = TOTAL_POSTS_RE.match(message)
    if match:
        return {
            "event_type": "total_posts",
            "total_posts": int(match.group("count")),
        }

    match = SCROLL_RE.match(message)
    if match:
        return {
            "event_type": "historical_scroll",
            "scroll": int(match.group("scroll")),
            "messages_loaded": int(match.group("loaded")),
        }

    return {}


def parse_log_lines(lines):

    events = []
    current_event = None

    for raw_line in lines:

        line = raw_line.rstrip("\r\n")

        match = LOG_PATTERN.match(line)

        if match:

            message = match.group("message").strip()

            if message in IGNORED_MESSAGES:
                current_event = None
                continue

            timestamp = datetime.strptime(
                match.group("timestamp"),
                "%Y-%m-%d %H:%M:%S",
            )

            level = match.group("level")

            event = {
                "timestamp": timestamp.isoformat(),
                "date": timestamp.strftime("%Y-%m-%d"),
                "time": timestamp.strftime("%H:%M:%S"),
                "hour": timestamp.hour,
                "minute": timestamp.minute,
                "level": level,
                "message": message,
                "friendly_message": None,
                "error_type": None,
                "traceback": None,
            }

            event.update(_extract_context(message))

            events.append(event)
            current_event = event

            continue

        #
        # Non-conforming line: either a blank separator or a continuation
        # of a Python traceback belonging to the previous log line.
        #

        if not line.strip():
            continue

        if current_event is None:
            continue

        if current_event.get("traceback"):
            current_event["traceback"] += "\n" + line
        else:
            current_event["traceback"] = line

            #
            # First traceback line is usually "Traceback (most recent
            # call last):" itself when it was the log message; if not,
            # surface a short friendly message so the log list shows
            # something useful without expanding the row.
            #

            if not current_event["message"].startswith("Traceback"):
                current_event["friendly_message"] = current_event["message"]

        #
        # Track exception type: within a Python traceback, the first
        # non-indented "package.module.ExceptionType: message" line is
        # the actual raised exception. Headers such as "Traceback (most
        # recent call last):" and Selenium's "Stacktrace:" are not
        # exception types, so they're skipped. Only the first match is
        # kept per event.
        #

        if (
            line
            and not line.startswith((" ", "\t"))
            and not current_event.get("error_type")
            and ":" in line
            and not line.startswith("Traceback")
            and line.strip() != "Stacktrace:"
        ):
            current_event["error_type"] = line.split(":", 1)[0].strip()

    return events
