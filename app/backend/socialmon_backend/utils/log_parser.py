import re
from datetime import datetime


LOG_PATTERN = re.compile(

    r"^(?P<timestamp>\d{4}-\d{2}-\d{2}"

    r"\s+"

    # Milliseconds optional: the Twitter collector logs through a plain
    # logging.Formatter, which omits them, while every other platform's
    # formatter emits them.
    r"\d{2}:\d{2}:\d{2}(?:,\d{3})?)"

    r"\s+\|\s+"

    r"(?P<level>INFO|WARNING|ERROR)"

    r"\s+\|\s*"

    r"(?P<message>.*)$"

)

IGNORED_MESSAGES = {

    "",

    "======================================================================",

}


def parse_log_lines(lines):

    events = []

    last_timestamp = None
    current_error = None

    for line in lines:

        line = line.rstrip()

        #
        # Ignore empty lines
        #

        if not line:

            continue


        match = LOG_PATTERN.match(line)

        if match:

            raw_timestamp = match.group("timestamp")

            try:

                timestamp = datetime.strptime(

                    raw_timestamp,

                    "%Y-%m-%d %H:%M:%S,%f",

                )

            except ValueError:

                # No milliseconds (e.g. the Twitter collector's plain
                # logging.Formatter output) -- fall back to seconds only.
                timestamp = datetime.strptime(

                    raw_timestamp,

                    "%Y-%m-%d %H:%M:%S",

                )

            last_timestamp = timestamp

            message = match.group("message").strip()

            level = match.group("level")

            #
            # ERROR BLOCK START
            #

            if level == "ERROR" and message == "ERROR_START":
                current_error = {
                    "timestamp": timestamp.isoformat(),
                    "date": timestamp.strftime("%Y-%m-%d"),
                    "time": timestamp.strftime("%H:%M:%S"),
                    "hour": timestamp.hour,
                    "minute": timestamp.minute,
                    "level": "ERROR",
                    "friendly_message": None,
                    "error_type": None,
                    "traceback_lines": [],
                }

                continue

            #
            # Inside an ERROR block
            #

            if current_error:

                #
                # Friendly message
                #

                if message.startswith("Friendly Message :"):

                    current_error["friendly_message"] = (

                        message.replace(

                            "Friendly Message :",

                            "",

                            1,

                        ).strip()

                    )

                    continue

                #
                # Exception type
                #

                if message.startswith("Exception Type :"):

                    current_error["error_type"] = (

                        message.replace(

                            "Exception Type :",

                            "",

                            1,

                        ).strip()

                    )

                    continue

                #
                # Ignore Traceback: header
                #

                if message == "Traceback:":

                    continue

                #
                # End of error block
                #

                if message == "ERROR_END":

                    current_error["traceback"] = "\n".join(

                        current_error["traceback_lines"]

                    )

                    current_error["message"] = (

                        current_error["friendly_message"]

                        or current_error["error_type"]

                        or "Unknown Error"

                    )

                    del current_error["traceback_lines"]

                    events.append(current_error)

                    current_error = None

                    continue

                #
                # Any other ERROR line belongs to traceback
                #

                current_error["traceback_lines"].append(

                    message

                )

                continue


            if message in IGNORED_MESSAGES:

                continue

            if level == "ERROR":
                
                continue

            events.append({

                "timestamp": timestamp.isoformat(),

                "date": timestamp.strftime("%Y-%m-%d"),

                "time": timestamp.strftime("%H:%M:%S"),

                "hour": timestamp.hour,

                "minute": timestamp.minute,

                "level": level,

                "message": message,

                "friendly_message": None,

                "traceback": None,

            })

            continue

    return events