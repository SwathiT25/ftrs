"""Source plane: the Postgres source rows (raw.scraped_articles[_trusted]) that the OpenSearch writer syncs.

The comparison is made on CONTENT (a hash computed server-side), never on a version column. The hash is the
same function the writer uses for OpenSearch `content_hash`: sha256 of the whitespace-collapsed body, where
"whitespace" is exactly Python's str.split() set. An ASCII-only regex misses about 4% of documents (NBSP and other
Unicode spaces), so the class below is generated from str.isspace() and checked against Python in the tests.
"""

import hashlib

SOURCE_TABLES = {
    "scraped_articles_trusted": "raw.scraped_articles_trusted",
    "scraped_articles": "raw.scraped_articles",
}


def _ws_ranges():
    cps = [c for c in range(0x110000) if chr(c).isspace()]
    out, start, prev = [], cps[0], cps[0]
    for c in cps[1:]:
        if c == prev + 1:
            prev = c
            continue
        out.append((start, prev))
        start = prev = c
    out.append((start, prev))
    return out


def ws_class():
    """Regex bracket expression (PostgreSQL ARE, \\uXXXX escapes) equal to Python str.split() whitespace."""
    parts = []
    for a, b in _ws_ranges():
        if a > 0xFFFF or b > 0xFFFF:
            raise ValueError("non-BMP whitespace: the \\uXXXX form cannot express it")
        parts.append(f"\\u{a:04x}" if a == b else f"\\u{a:04x}-\\u{b:04x}")
    return "[" + "".join(parts) + "]+"


WS_CLASS = ws_class()


def collapse_sql(col):
    """SQL expression equal to " ".join(coalesce(col, '').split())"""
    return f"btrim(regexp_replace(coalesce({col}, ''), '{WS_CLASS}', ' ', 'g'), ' ')"


def sha256_hex_sql(expr):
    return f"encode(sha256(convert_to({expr}, 'UTF8')), 'hex')"


def body_hash_sql(col="article_content"):
    return sha256_hex_sql(collapse_sql(col))


def title_hash_sql(col="article_title"):
    return sha256_hex_sql(collapse_sql(col))


def collapse(text):
    return " ".join((text or "").split())


def body_hash(text):
    """Python reference of body_hash_sql (and of the writer's OpenSearch content_hash)."""
    return hashlib.sha256(collapse(text).encode("utf-8")).hexdigest()


def title_hash(text):
    return hashlib.sha256(collapse(text).encode("utf-8")).hexdigest()
