import re
from datetime import datetime

LOG_PATTERN = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})"
    r"\s+\|\s+"
    r"(?P<level>INFO|WARNING|ERROR)"
    r"\s+\|\s+"
    r"\[(?P<execution_id>[^\]]+)\]"
    r"\s+"
    r"\[(?P<module>[^\]]+)\]"
    r"\s+"
    r"(?P<message>.*)$"
)


def parse_log_lines(lines):
    events = []

    current_error = None

    for line in lines:

        line = line.rstrip()

        if not line:
            continue

        match = LOG_PATTERN.match(line)

        #
        # Traceback lines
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
        execution_id = match.group("execution_id")
        module = match.group("module")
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

            # A matched ERROR line always starts a brand-new error event
            # for this log format. AuditLogger.log_error() / log_execution_end()
            # each emit exactly one logging.error() call per error, with the
            # full traceback embedded as literal newlines inside that single
            # call's message — unmatched lines that follow belong to that
            # error's traceback. So if another matched ERROR line shows up
            # while one is still open (e.g. a top-level exception logged,
            # immediately followed by log_execution_end(success=False, ...)
            # also logging at ERROR level with no INFO/WARNING in between),
            # it can only be a second, distinct error — never a continuation
            # of the first. Flush whatever was open before starting the new one.
            if current_error is not None:
                events.append(current_error)

            current_error = {
                "timestamp": timestamp.isoformat(),
                "date": timestamp.strftime("%Y-%m-%d"),
                "time": timestamp.strftime("%H:%M:%S"),
                "hour": timestamp.hour,
                "minute": timestamp.minute,
                "level": level,
                "execution_id": execution_id,
                "module": module,
                "message": message,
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
            "execution_id": execution_id,
            "module": module,
            "message": message,
            "details": {}
        }

        #
        # Module specific parsing
        #

        if module == "CONFIG":

            m = re.search(
                r"(Hashtags|Profiles)=(.*?)\s+\|\s+MaxPosts=(\d+)\s+\|\s+(\d+)-hour cutoff",
                message
            )

            if m:
                event["details"] = {
                    "type": m.group(1),
                    "values": m.group(2),
                    "max_posts": int(m.group(3)),
                    "cutoff_hours": int(m.group(4))
                }

        elif module in ("HASHTAG", "PROFILE"):

            if "Processing" in message:

                event["details"] = {
                    "action": "processing",
                    "target": message.replace("Processing", "").strip()
                }

            elif "summary" in message:

                m = re.search(
                    r"(.*?) summary \| API_Intercepted=(\d+) \| Recent=(\d+) \| Old=(\d+) \| Collected=(\d+)",
                    message
                )

                if m:
                    event["details"] = {
                        "target": m.group(1),
                        "api_intercepted": int(m.group(2)),
                        "recent": int(m.group(3)),
                        "old": int(m.group(4)),
                        "collected": int(m.group(5))
                    }

        elif module == "COLLECTED":

            m = re.search(
                r"Username=(.*?) \| Likes=(\d+) \| Comments=(\d+) \| URL=(.*)",
                message
            )

            if m:
                event["details"] = {
                    "username": m.group(1),
                    "likes": int(m.group(2)),
                    "comments": int(m.group(3)),
                    "url": m.group(4)
                }

        elif module == "FILTER":

            event["details"] = {
                "reason": message
            }

        elif module == "COMMENTS":

            m = re.search(
                r"Expected=(\d+) \| API=(\d+) \| Embedded=(\d+) \| DirectAPI=(\d+) \| Replies=(\d+) \| Final=(\d+)",
                message
            )

            if m:
                event["details"] = {
                    "expected": int(m.group(1)),
                    "api": int(m.group(2)),
                    "embedded": int(m.group(3)),
                    "direct_api": int(m.group(4)),
                    "replies": int(m.group(5)),
                    "final": int(m.group(6))
                }

        elif module == "PAGINATION":

            event["details"] = {
                "message": message
            }

        elif module == "REPLIES":

            event["details"] = {
                "message": message
            }

        elif module == "PERFORMANCE":

            m = re.search(
                r"(.*?) \| Duration=(.*)",
                message
            )

            if m:
                event["details"] = {
                    "task": m.group(1),
                    "duration": m.group(2)
                }

        elif module == "SAVE":

            m = re.search(
                r"New Posts=(\d+) \| Duplicates=(\d+) \| Total Posts=(\d+)",
                message
            )

            if m:
                event["details"] = {
                    "new_posts": int(m.group(1)),
                    "duplicates": int(m.group(2)),
                    "total_posts": int(m.group(3))
                }

        elif module == "SESSION":

            event["details"] = {
                "status": message
            }

        elif module == "EXECUTION":

            event["details"] = {
                "status": message
            }

        events.append(event)

    if current_error:
        events.append(current_error)

    return events