"""
OPTIONAL: add @handles mentioned in a post as entities (entity_type 'account_handle',
score 1.0).  Off by default (NER_ADD_HANDLES=false) - team decision pending.
"""
import re
from collections import Counter

HANDLE_RE = re.compile(r"(?<![\w@./])@([A-Za-z0-9_]{3,30})(?![\w@])")
URL_RE = re.compile(r"(https?://\S+|www\.\S+)", re.I)


def find_handles(text):
    text = URL_RE.sub(" ", text or "")
    return Counter(h.lower() for h in HANDLE_RE.findall(text))


def add_handles(entities, text):
    """Return entities + handle entities (a handle already present as an entity is skipped)."""
    have = {e["entity"] for e in entities}
    extra = [{"entity": h, "entity_type": "account_handle", "score": 1.0, "count": n}
             for h, n in find_handles(text).items() if h not in have]
    return entities + extra
