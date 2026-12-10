import re
from datetime import datetime

# Same two-bracket-group shape as instagram_log_parser.py's LOG_PATTERN:
# timestamp | LEVEL | [execution_id] [TAG] message. On Facebook's side the
# "[TAG]" isn't a separate logging.Formatter field like Instagram's
# "[stage]" is — FacebookScraper's formatter is just
# '%(asctime)s | %(levelname)s | [{RUN_ID}] %(message)s', and every message
# happens to start with a literal "[TAG] ..." prefix. Doesn't matter for
# parsing: the regex below still captures it correctly as "module".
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

            # Same reasoning as instagram_log_parser.py: FacebookScraper's
            # logger.error()/logger.exception() calls each emit exactly one
            # formatted line, with any traceback following as raw
            # (unmatched) lines belonging to that single error. A second
            # matched ERROR line can only be a second, distinct error, so
            # flush whatever was open before starting the new one.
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

        if module == "EXECUTION":

            event["details"] = {
                "status": message
            }

        elif module == "CONFIG":

            # Two message shapes exist in the same log file, from before and
            # after KEYWORDS_PER_RUN support was added:
            #   Keyword='pakistan navy' | KeywordIndex=36 | ...
            #   Keywords=['China LNG imports', 'China infra'] | KeywordIndex=32 | ...
            # "Keywords?=" matches either the singular or plural field name;
            # the captured value is kept as a raw string either way rather
            # than parsed into a list, same as instagram_log_parser.py keeps
            # CONFIG's "values" as a raw string.
            m = re.search(
                r"Keywords?=(.*?)\s+\|\s+KeywordIndex=(\d+)\s+\|\s+TotalKeywords=(\d+)\s+\|\s+DateRange=(.*?)\s+\|\s+MaxPosts=(\d+)",
                message
            )

            if m:
                event["details"] = {
                    "keywords": m.group(1),
                    "keyword_index": int(m.group(2)),
                    "total_keywords": int(m.group(3)),
                    "date_range": m.group(4),
                    "max_posts": int(m.group(5))
                }
            else:
                # facebook_profile_audit.log's CONFIG shape (facebook_profile_data.py):
                #   Profiles=['https://...'] | ProfileIndex=0 | TotalProfiles=46 | ...
                m = re.search(
                    r"Profiles=(.*?)\s+\|\s+ProfileIndex=(\d+)\s+\|\s+TotalProfiles=(\d+)\s+\|\s+DateRange=(.*?)\s+\|\s+MaxPosts=(\d+)",
                    message
                )

                if m:
                    event["details"] = {
                        "profiles": m.group(1),
                        "profile_index": int(m.group(2)),
                        "total_profiles": int(m.group(3)),
                        "date_range": m.group(4),
                        "max_posts": int(m.group(5))
                    }

        elif module == "API":

            # Three distinct message shapes share the [API] tag.
            if message.startswith("Calling"):

                # facebook_profile_audit.log's "Calling" line appends
                # "| Profile=... (url) | DateRange=..." after the actor id
                # (facebook_profile_data.py) -- facebook_audit.log's is just
                # "Calling <actor_id>" with nothing else. Try the richer
                # profile shape first so the actor id doesn't end up with
                # the rest of the line stuffed into it; anchor the profile
                # name capture on the literal "(http" boundary rather than
                # a bare "(" so a profile name that happens to contain a
                # parenthesis doesn't truncate it early.
                m = re.search(
                    r"^Calling\s+(\S+)\s+\|\s+Profile=(.*)\s+\((https?://[^)]*)\)\s+\|\s+DateRange=(.*)$",
                    message
                )

                if m:
                    event["details"] = {
                        "action": "calling_actor",
                        "actor": m.group(1),
                        "profile": m.group(2),
                        "profile_url": m.group(3),
                        "date_range": m.group(4)
                    }
                else:
                    m = re.search(r"^Calling\s+(\S+)$", message)

                    if m:
                        event["details"] = {
                            "action": "calling_actor",
                            "actor": m.group(1)
                        }

            elif message.startswith("Dataset ID="):

                m = re.search(r"^Dataset ID=(.+)$", message)

                if m:
                    event["details"] = {
                        "action": "dataset_id",
                        "dataset_id": m.group(1)
                    }

            elif message.startswith("RunStatus="):

                m = re.search(
                    r"^RunStatus=(.*?)\s+\|\s+StatusMessage=(.*)$",
                    message
                )

                if m:
                    status_message = m.group(2)

                    event["details"] = {
                        "action": "run_status",
                        "run_status": m.group(1),
                        "status_message": (
                            None
                            if status_message == "None"
                            else status_message
                        )
                    }

        elif module == "COLLECTION":

            # Old shape (single keyword/run): "Posts received from Apify=5"
            # New shape (multi keyword/run): "Keyword='...' | PostsReceivedFromApify=7"
            m = re.search(
                r"^Keyword='(.*?)'\s+\|\s+PostsReceivedFromApify=(\d+)$",
                message
            )

            if m:
                event["details"] = {
                    "keyword": m.group(1),
                    "posts_received": int(m.group(2))
                }
            else:
                m = re.search(
                    r"^Posts received from Apify=(\d+)$",
                    message
                )

                if m:
                    event["details"] = {
                        "posts_received": int(m.group(1))
                    }
                else:
                    # facebook_profile_audit.log's COLLECTION shape:
                    #   Profile='Bamar People's Liberation Army - BPLA' (https://...) | PostsReceivedFromApify=0
                    # Profile names can themselves contain apostrophes, so a
                    # non-greedy '(.*?)' between the quotes would wrongly
                    # stop at the first one inside the name. Using a GREEDY
                    # '(.*)' instead makes the regex engine backtrack to the
                    # rightmost "' (http" boundary -- the actual closing
                    # quote right before the URL -- giving the correct full
                    # name regardless of internal apostrophes.
                    m = re.search(
                        r"^Profile='(.*)'\s+\((https?://[^)]*)\)\s+\|\s+PostsReceivedFromApify=(\d+)$",
                        message
                    )

                    if m:
                        event["details"] = {
                            "profile": m.group(1),
                            "profile_url": m.group(2),
                            "posts_received": int(m.group(3))
                        }

        elif module == "SAVED":

            m = re.search(
                r"^Author=(.*?)\s+\|\s+Verified=(True|False)\s+\|\s+URL=(.*)$",
                message
            )

            if m:
                event["details"] = {
                    "author": m.group(1),
                    "verified": m.group(2) == "True",
                    "url": m.group(3)
                }
            else:
                # facebook_profile_audit.log's SAVED shape has an extra
                # leading "Profile=..." field before Author= that
                # facebook_audit.log's doesn't have.
                m = re.search(
                    r"^Profile=(.*?)\s+\|\s+Author=(.*?)\s+\|\s+Verified=(True|False)\s+\|\s+URL=(.*)$",
                    message
                )

                if m:
                    event["details"] = {
                        "profile": m.group(1),
                        "author": m.group(2),
                        "verified": m.group(3) == "True",
                        "url": m.group(4)
                    }

        elif module == "FILTER":

            m = re.search(
                r"^MissingTimestamp=(\d+)\s+\|\s+KeywordFiltered=(\d+)\s+\|\s+DuplicatePosts=(\d+)\s+\|\s+SavedPosts=(\d+)$",
                message
            )

            if m:
                event["details"] = {
                    "missing_timestamp": int(m.group(1)),
                    "keyword_filtered": int(m.group(2)),
                    "duplicate_posts": int(m.group(3)),
                    "saved_posts": int(m.group(4))
                }
            else:
                # facebook_profile_audit.log's FILTER shape has only 3
                # fields -- facebook_profile_data.py has no keyword-relevance
                # filter (nothing to search-match against for a profile
                # scrape), and folds "missing URL" and "already-seen URL"
                # into one combined counter.
                m = re.search(
                    r"^MissingTimestamp=(\d+)\s+\|\s+DuplicateOrMissingUrl=(\d+)\s+\|\s+SavedPosts=(\d+)$",
                    message
                )

                if m:
                    event["details"] = {
                        "missing_timestamp": int(m.group(1)),
                        "duplicate_or_missing_url": int(m.group(2)),
                        "saved_posts": int(m.group(3))
                    }

        elif module == "OUTPUT":

            m = re.search(
                r"^ExistingPosts=(\d+)\s+\|\s+NewPosts=(\d+)\s+\|\s+TotalPosts=(\d+)\s+\|\s+OutputFilename=(.*)$",
                message
            )

            if m:
                event["details"] = {
                    "existing_posts": int(m.group(1)),
                    "new_posts": int(m.group(2)),
                    "total_posts": int(m.group(3)),
                    "output_filename": m.group(4)
                }

        elif module == "PERFORMANCE":

            m = re.search(
                r"^ExecutionTime=([\d.]+)\s*seconds$",
                message
            )

            if m:
                event["details"] = {
                    "execution_time_seconds": float(m.group(1))
                }

        elif module == "LIMIT":

            # Only the WARNING-level "rate limit reached but status
            # SUCCEEDED" case reaches here — the other two [LIMIT] shapes
            # (Apify API error starting run / actor run did not succeed)
            # are logged at ERROR level and are handled entirely by the
            # ERROR branch above (message + traceback, no details parsing),
            # same as any other ERROR-level event in this parser.
            m = re.search(
                r"^Rate limit reached\s+\|\s+Status=(.*?)\s+\|\s+StatusMessage=(.*)$",
                message
            )

            if m:
                event["details"] = {
                    "reason": "rate_limit",
                    "status": m.group(1),
                    "status_message": m.group(2)
                }

        events.append(event)

    if current_error:
        events.append(current_error)

    return events
