"""Parse real message permalinks copied from the Element Desktop UI."""
import re
from urllib.parse import urlsplit


_ROOM_EVENT_FRAGMENT = re.compile(r"^/(?P<room>![^/]+)/(?P<event>\$[^/]+)$")


def parse_matrix_permalink(value):
    """Return Element links only for a valid matrix.to room/event URL."""
    if not isinstance(value, str):
        return None

    try:
        parsed = urlsplit(value.strip())
    except ValueError:
        return None

    if parsed.scheme != "https" or parsed.netloc.lower() != "matrix.to":
        return None

    route = parsed.fragment.split("?", 1)[0]
    match = _ROOM_EVENT_FRAGMENT.fullmatch(route)
    if not match:
        return None

    room_id = match.group("room")
    message_id = match.group("event")
    if any(char.isspace() for char in room_id + message_id):
        return None

    return {
        "message_id": message_id,
        "room_id": room_id,
        "element_web_link": (
            f"https://app.element.io/#/room/{room_id}/{message_id}"
        ),
        "element_app_link": (
            f"element://vector/webapp/#/room/{room_id}/{message_id}"
        ),
    }
