"""Classify a user-supplied X/Twitter link (or handle) as a post or a profile."""
import re
from typing import Optional
from urllib.parse import urlparse

USER_RE = re.compile(r"^\w{1,15}$")
# /user/status/123, /user/status/123/photo/1, /i/status/123, /i/web/status/123
POST_RE = re.compile(r"^/(?:i/web|i|(\w{1,15}))/status(?:es)?/(\d+)")

# first path segments that are X pages, not usernames
RESERVED = {
    "home", "explore", "search", "i", "hashtag", "settings", "notifications",
    "messages", "intent", "share", "login", "signup", "compose", "tos",
    "privacy", "about", "jobs", "lists", "communities", "topics",
}


def _is_x_host(host: str) -> bool:
    host = host.lower().split(":")[0]
    return any(host == d or host.endswith("." + d) for d in ("x.com", "twitter.com"))


def classify(entry: str) -> Optional[dict]:
    """Return one of
        {"kind": "post", "id": "123", "username": "foo"|None, "url": "<canonical>"}
        {"kind": "profile", "username": "foo", "url": "https://x.com/foo"}
    or None if the entry is not recognisable.
    """
    s = (entry or "").strip()
    if not s:
        return None

    # bare handle: "@foo" or "foo"
    bare = s.lstrip("@")
    if "/" not in bare and "." not in bare and USER_RE.match(bare):
        return {"kind": "profile", "username": bare, "url": f"https://x.com/{bare}"}

    if not re.match(r"^https?://", s, re.I):
        s = "https://" + s
    p = urlparse(s)
    if not _is_x_host(p.netloc):
        return None

    m = POST_RE.match(p.path)
    if m:
        username, tid = m.group(1), m.group(2)
        return {"kind": "post", "id": tid, "username": username,
                "url": f"https://x.com/{username or 'i'}/status/{tid}"}

    segs = [x for x in p.path.split("/") if x]
    if segs and segs[0].lower() not in RESERVED and USER_RE.match(segs[0]):
        u = segs[0]
        return {"kind": "profile", "username": u, "url": f"https://x.com/{u}"}
    return None
