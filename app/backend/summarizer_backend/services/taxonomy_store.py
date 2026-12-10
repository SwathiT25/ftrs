"""Domain -> Category -> Topic taxonomy for Alert Sessions.

Loaded entirely from data/taxonomy/*.md at startup -- nothing here hardcodes a domain, category,
or topic code in Python. A new taxonomy row means editing the MD file, not this module. The one
MD currently vendored is data/taxonomy/terrorism_militancy_taxonomy.md, but the parser below is
generic over the table shape (any file matching the same 4-column
"Domain | Category | Topic (Code) | Description" layout, with GitHub-style blank cells standing
in for "same as the row above" on the Domain/Category columns).

Topic-level filtering has no article classifier to lean on (see alert_session_runner.py's module
docstring) -- each topic's own `keywords` column is what turns "a session selected this topic
code" into an actual search query. Those keywords are auto-derived here from the topic's
Description plus its Category/Domain names (all literal MD text, nothing invented) and are
editable later directly in the DB without touching this loader.
"""

from __future__ import annotations

import logging
import re
import threading
from pathlib import Path

import psycopg2
import psycopg2.extras

from app.config import NEWS_PG

logger = logging.getLogger("backend.taxonomy_store")

_TAXONOMY_DIR = Path(__file__).resolve().parents[1] / "data" / "taxonomy"
_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "migrations" / "alert_sessions_schema.sql"

_schema_lock = threading.Lock()
_schema_applied = False
_taxonomy_lock = threading.Lock()
_taxonomy_loaded = False

# A short, generic English stopword list -- enough to keep auto-derived topic keywords from
# being dominated by function words, not an attempt at real NLP. Deliberately conservative: it's
# fine for a stopword to leak through as a keyword (harmless recall noise), the failure mode
# worth avoiding is dropping a genuine content word.
_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "into", "is", "it",
    "of", "on", "or", "that", "the", "their", "this", "to", "via", "with", "within", "etc",
    # Generic verbs/prepositions that recur across this taxonomy's descriptions ("terror
    # activities planned/launched...targeting...", "...related violent activity", "use of...
    # to procure...pay militants") -- harmless as English, but as standalone BM25 search terms
    # they matched unrelated general-news articles wholesale (confirmed by sampling every topic
    # live: "launched" alone pulled in product/campaign "launch" stories, "targeting" pulled in
    # ad-targeting pieces, "pay"/"use" are too short and common to carry any topic signal at
    # all). Kept separate from the short-word-length filter below since some of these are >3
    # chars and would otherwise survive it.
    "activities", "activity", "related", "use", "pay", "launched", "planned", "targeting",
    "operating", "originating", "affecting", "specifically", "between", "direct",
}
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z\-]{2,}")
_MAX_KEYWORDS_PER_TOPIC = 12


def _strip_bold(text: str) -> str:
    return text.replace("**", "").strip()


def _split_domain(cell: str) -> tuple[str, str]:
    """"1. TERRORISM & MILITANCY" -> ("1", "TERRORISM & MILITANCY"). Falls back to using the
    whole cell as both code and name if it doesn't match the "N. Name" shape this taxonomy's
    Domain column always uses."""
    m = re.match(r"^(\S+)\.\s+(.+)$", cell)
    if m:
        return m.group(1), m.group(2).strip()
    return cell, cell


def _split_category(cell: str) -> tuple[str, str]:
    """"1.1 Geo-Specific Terrorism" -> ("1.1", "Geo-Specific Terrorism"). Falls back the same
    way as _split_domain when the leading-code shape isn't present."""
    parts = cell.split(None, 1)
    if len(parts) == 2:
        return parts[0], parts[1].strip()
    return cell, cell


def _derive_keywords(*texts: str) -> list[str]:
    """Auto-derive a topic's search keywords from literal MD text -- tokenize, drop
    stopwords/short tokens, dedupe preserving first-seen order, cap at
    _MAX_KEYWORDS_PER_TOPIC. Nothing here is invented text not already in the MD.

    Deliberately fed ONLY the topic's own Description, not its category/domain names: an
    earlier version also tokenized those, but a live quality sample across every topic in this
    taxonomy showed the domain name ("TERRORISM & MILITANCY") and category names
    ("Geo-Specific Terrorism", "Ideological Terrorism") are generic enough to match almost any
    terrorism-adjacent article -- every one of the 9 terrorism topics ended up sharing those same
    few words, so sibling topics returned near-identical, non-distinctive results instead of
    being told apart by what's actually specific to each (the description)."""
    seen: list[str] = []
    seen_lower: set[str] = set()
    for text in texts:
        for word in _WORD_RE.findall(text or ""):
            lower = word.lower()
            if lower in _STOPWORDS or lower in seen_lower:
                continue
            seen_lower.add(lower)
            seen.append(lower)
            if len(seen) >= _MAX_KEYWORDS_PER_TOPIC:
                return seen
    return seen


def parse_taxonomy_md(markdown_text: str) -> list[dict]:
    """Parse one taxonomy MD file's table into a flat list of
    {domain_code, domain_name, category_code, category_name, topic_code, topic_name,
    description, keywords} rows -- one per Level-3 Topic. Forward-fills blank Domain/Category
    cells (the MD's row-span convention: a blank cell means "same as the row above")."""
    rows: list[dict] = []
    last_domain: tuple[str, str] | None = None
    last_category: tuple[str, str] | None = None

    for line in markdown_text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 4:
            continue
        # Header row ("Level 1: Domain | ...") and the "|---|---|---|---|" separator row --
        # neither is data. A forward-filled data row has a genuinely BLANK first cell (that's
        # the whole point of the row-span convention), so the separator check must not match an
        # empty string -- set() <= {"-", ":"} is vacuously true for "", which would otherwise
        # silently skip every continuation row.
        if cells[0].lower().startswith("level 1"):
            continue
        if cells[0] and set(cells[0]) <= {"-", ":"}:
            continue

        domain_cell, category_cell, topic_cell, desc_cell = (
            _strip_bold(c) for c in cells[:4]
        )
        if domain_cell:
            last_domain = _split_domain(domain_cell)
        if category_cell:
            last_category = _split_category(category_cell)
        if not topic_cell or last_domain is None or last_category is None:
            continue

        domain_code, domain_name = last_domain
        category_code, category_name = last_category
        rows.append({
            "domain_code": domain_code, "domain_name": domain_name,
            "category_code": category_code, "category_name": category_name,
            "topic_code": topic_cell, "topic_name": topic_cell,
            "description": desc_cell,
            "keywords": _derive_keywords(desc_cell),
        })
    return rows


def _load_all_taxonomy_rows() -> list[dict]:
    rows: list[dict] = []
    for path in sorted(_TAXONOMY_DIR.glob("*.md")):
        rows.extend(parse_taxonomy_md(path.read_text(encoding="utf-8")))
    return rows


def _dsn_kwargs() -> dict:
    return NEWS_PG.as_dsn_kwargs()


def _connect():
    return psycopg2.connect(**_dsn_kwargs())


def ensure_schema() -> None:
    """Apply the idempotent alert_sessions_schema migration once per process. Same
    read-file-execute-wholesale pattern as auth/session_store.py's ensure_schema()."""
    global _schema_applied
    if _schema_applied:
        return
    with _schema_lock:
        if _schema_applied:
            return
        migration = _SCHEMA_PATH.read_text(encoding="utf-8")
        conn = _connect()
        try:
            with conn.cursor() as cur:
                cur.execute(migration)
            conn.commit()
            _schema_applied = True
            logger.info("alert_sessions schema ready")
        except Exception:
            conn.rollback()
            logger.exception("alert_sessions schema migration failed")
            raise
        finally:
            conn.close()


def ensure_taxonomy_loaded() -> None:
    """Idempotently upsert every domain/category/topic parsed from data/taxonomy/*.md, once per
    process. Safe to call repeatedly (e.g. if a new MD file is added and the process restarts) --
    upserts on the natural key (code), never deletes a row a since-removed MD row might still be
    referenced by (never inserts duplicates, never wipes existing selections)."""
    global _taxonomy_loaded
    if _taxonomy_loaded:
        return
    with _taxonomy_lock:
        if _taxonomy_loaded:
            return
        ensure_schema()
        rows = _load_all_taxonomy_rows()
        conn = _connect()
        try:
            with conn.cursor() as cur:
                seen_domains: set[str] = set()
                seen_categories: set[str] = set()
                for row in rows:
                    if row["domain_code"] not in seen_domains:
                        seen_domains.add(row["domain_code"])
                        cur.execute(
                            "INSERT INTO taxonomy_domains (code, name) VALUES (%s, %s) "
                            "ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name, "
                            "updated_at = now()",
                            (row["domain_code"], row["domain_name"]),
                        )
                    if row["category_code"] not in seen_categories:
                        seen_categories.add(row["category_code"])
                        cur.execute(
                            "INSERT INTO taxonomy_categories (code, domain_code, name) "
                            "VALUES (%s, %s, %s) ON CONFLICT (code) DO UPDATE SET "
                            "domain_code = EXCLUDED.domain_code, name = EXCLUDED.name, "
                            "updated_at = now()",
                            (row["category_code"], row["domain_code"], row["category_name"]),
                        )
                    cur.execute(
                        "INSERT INTO taxonomy_topics "
                        "(code, category_code, name, description, keywords) "
                        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (code) DO UPDATE SET "
                        "category_code = EXCLUDED.category_code, name = EXCLUDED.name, "
                        "description = EXCLUDED.description, keywords = EXCLUDED.keywords, "
                        "updated_at = now()",
                        (row["topic_code"], row["category_code"], row["topic_name"],
                         row["description"], row["keywords"]),
                    )
            conn.commit()
            _taxonomy_loaded = True
            logger.info("taxonomy loaded: %d domains, %d categories, %d topics",
                        len(seen_domains), len(seen_categories), len(rows))
        except Exception:
            conn.rollback()
            logger.exception("taxonomy load failed")
            raise
        finally:
            conn.close()


def get_taxonomy_tree() -> dict:
    """{"domains": [{"code","name","categories": [{"code","name","topics": [{"code","name",
    "description"}]}]}]} -- the API's GET /taxonomy response, and the shape expand_to_topic_codes
    below consumes."""
    conn = _connect()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT code, name FROM taxonomy_domains ORDER BY code")
            domains = {d["code"]: {"code": d["code"], "name": d["name"], "categories": []}
                       for d in cur.fetchall()}
            cur.execute(
                "SELECT code, domain_code, name FROM taxonomy_categories ORDER BY code"
            )
            categories = {}
            for c in cur.fetchall():
                entry = {"code": c["code"], "name": c["name"], "topics": []}
                categories[c["code"]] = entry
                if c["domain_code"] in domains:
                    domains[c["domain_code"]]["categories"].append(entry)
            cur.execute(
                "SELECT code, category_code, name, description FROM taxonomy_topics ORDER BY code"
            )
            for t in cur.fetchall():
                entry = {"code": t["code"], "name": t["name"], "description": t["description"]}
                if t["category_code"] in categories:
                    categories[t["category_code"]]["topics"].append(entry)
    finally:
        conn.close()
    return {"domains": list(domains.values())}


def get_topic_keywords(topic_codes) -> dict[str, list[str]]:
    """{topic_code: keywords} for the given codes -- used both to build a session's search terms
    and to freeze each selected topic's *current* keywords into a run's config_snapshot."""
    codes = [c for c in topic_codes]
    if not codes:
        return {}
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT code, keywords FROM taxonomy_topics WHERE code = ANY(%s)", (codes,)
            )
            return {code: list(keywords or []) for code, keywords in cur.fetchall()}
    finally:
        conn.close()


def expand_to_topic_codes(domain_codes, category_codes, topic_codes, tree: dict | None = None) -> set[str]:
    """Domain -> every child category's every topic; Category -> every child topic; Topic ->
    itself exactly. Pure function of `tree` (defaults to a fresh get_taxonomy_tree() call) so
    it's directly unit-testable against a hand-built tree fixture with no DB involved."""
    tree = tree if tree is not None else get_taxonomy_tree()
    domain_codes = set(domain_codes or [])
    category_codes = set(category_codes or [])
    result = set(topic_codes or [])
    for domain in tree.get("domains", []):
        domain_selected = domain["code"] in domain_codes
        for category in domain.get("categories", []):
            if domain_selected or category["code"] in category_codes:
                result.update(topic["code"] for topic in category.get("topics", []))
    return result
