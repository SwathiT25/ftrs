import re
import os
import sys
import time
import json
import random
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, unquote, urlunparse
import requests
from requests.adapters import HTTPAdapter

import psycopg2
from pathlib import Path
from dotenv import load_dotenv
from bs4 import BeautifulSoup
from ddgs import DDGS
from utils.PipelineRunLogger import PipelineRunLogger
from utils.jsonl_file_lock import file_lock

# social_media/ holds target_store.py (PostgreSQL monitor_targets reader)
_SOCIAL_MEDIA_ROOT = str(Path(__file__).resolve().parent.parent)
if _SOCIAL_MEDIA_ROOT not in sys.path:
    sys.path.append(_SOCIAL_MEDIA_ROOT)
from target_store import load_target_rows


for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


PIPELINE_LOGGER = None

# ==========================================================
# THREAD SAFETY
# ==========================================================

COUNTER_LOCK = threading.Lock()

SEEN_LOCK = threading.Lock()

JSONL_LOCK = threading.Lock()

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

OUTPUT_DIR = BASE_DIR / "output"

OUTPUT_DIR.mkdir(
    parents=True,
    exist_ok=True
)

# Keywords come from PostgreSQL public.monitor_targets (linkedin/keyword).
# KEYWORDS_FILE is only set by linkedin_cron_runner.py: a plain-text
# per-run batch file (built from those DB keywords), so existing batching
# keeps working unchanged. It is never a target list on its own.
KEYWORDS_FILE = os.getenv("KEYWORDS_FILE") or None
MAX_RESULTS_PER_QUERY = int(os.getenv("LINKEDIN_MAX_RESULTS_PER_QUERY", "5"))
SEARCH_STRATEGY = os.getenv(
    "LINKEDIN_SEARCH_STRATEGY",
    "year"
).lower()
MAX_POST_AGE_DAYS = int(
    os.getenv("LINKEDIN_MAX_POST_AGE_DAYS", "14")
)

SKIP_UNKNOWN_DATES = (
    os.getenv("LINKEDIN_SKIP_UNKNOWN_DATES", "1") == "1"
)

ALLOWED_TYPES = {"post", "article", "feed_activity"}

# Local destination table. Schema mirrors the server (shaktidb) table
# exactly -- no local-only working columns -- so this table's shape
# matches what pushToserver.py pushes 1:1.
TABLE_NAME = os.getenv("LINKEDIN_TABLE_NAME", "linkedin_posts")

# ==========================================================
# SHARED HTTP SESSION
# ==========================================================

SESSION = requests.Session()

adapter = HTTPAdapter(
    pool_connections=32,
    pool_maxsize=32,
)

SESSION.mount(
    "https://",
    adapter
)

SESSION.mount(
    "http://",
    adapter
)



HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

SESSION.headers.update(HEADERS)


def get_conn():
    return psycopg2.connect(
        host=os.getenv("LINKEDIN_DB_HOST"),
        port=os.getenv("LINKEDIN_DB_PORT"),
        dbname=os.getenv("LINKEDIN_DB_NAME"),
        user=os.getenv("LINKEDIN_DB_USER"),
        password=os.getenv("LINKEDIN_DB_PASSWORD"),
    )


def ensure_schema(conn):
    
    cur = conn.cursor()

    cur.execute(f"""
        CREATE TABLE IF NOT EXISTS {TABLE_NAME} (
            id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

            post_url        TEXT UNIQUE NOT NULL,
            keyword         TEXT,
            content_type    TEXT,
            title           TEXT,
            author_page     TEXT,
            main_text       TEXT,
            hashtags        JSONB DEFAULT '[]'::jsonb,
            external_links  JSONB DEFAULT '[]'::jsonb,
            media_url       TEXT,
            posted_at       TIMESTAMPTZ,
            date_confidence TEXT,
            comment_count   INTEGER,
            reaction_count  INTEGER,
            comments        JSONB DEFAULT '[]'::jsonb,

            scraped_at      TIMESTAMPTZ,
            ingested_at     TIMESTAMPTZ DEFAULT now()
        );
    """)

    cur.execute(f"""
        CREATE INDEX IF NOT EXISTS ix_{TABLE_NAME}_posted_at
            ON {TABLE_NAME} (posted_at);
    """)

    conn.commit()
    cur.close()


def load_existing_activity_urns(conn):
    """
    Load activity URNs for recent posts into memory once.

    The local table doesn't store activity_urn as a column (it's
    fully derivable from post_url), so it's derived here instead of
    selecting a stored value.
    """

    cur = conn.cursor()

    cur.execute(f"""
        SELECT post_url
        FROM {TABLE_NAME}
        WHERE posted_at >= CURRENT_DATE - INTERVAL '30 days';
    """)

    urns = {
        extract_activity_urn(row[0])
        for row in cur.fetchall()
    }

    urns.discard(None)

    cur.close()

    return urns


def load_keywords():
    """
    Load keywords:
      * default: enabled keywords of PostgreSQL public.monitor_targets
        (platform='linkedin', target_type='keyword'); or
      * when KEYWORDS_FILE is set (per-run batch file written by
        linkedin_cron_runner.py): a plain-text file, one keyword per
        line. A comment line is '#' followed by a space (or a bare '#');
        a '#' glued to a word is a hashtag keyword (e.g. '#BRI') and is
        kept.
    """
    if not KEYWORDS_FILE:
        return [str(r["value"]).strip() for r in load_target_rows("linkedin", "keyword")
                if str(r["value"]).strip()]

    path = str(KEYWORDS_FILE)

    def _from_text(raw):
        def _is_comment(line):
            # Hashtag keywords ("#BRI", "#Myanmar") start with '#' too, so
            # only "# text" / a bare "#" count as comments -- otherwise
            # they were silently dropped from every batch.
            return line == "#" or line.startswith("# ")

        return [
            line.strip()
            for line in raw.splitlines()
            if line.strip() and not _is_comment(line.strip())
        ]

    with open(path, "r", encoding="utf-8") as f:
        raw = f.read()

    return _from_text(raw)


def build_queries(keyword):
    """
    Query priority order.

    Most productive searches first.

    Lower-value searches are only attempted
    if earlier searches don't discover enough URLs.

    The keyword itself is intentionally NOT wrapped in quotes: DDG's
    exact-phrase match on a multi-word keyword (e.g. "China J-20
    stealth fighter satellite images") returns almost nothing, since
    no post literally contains that exact string verbatim. Dropping
    the quotes lets DDG match the individual words instead, which
    surfaces real candidates -- the content-relevance filter
    downstream (is_relevant_snippet / is_relevant_content) is what
    keeps this looser query from letting unrelated posts through.
    """

    today = datetime.now(timezone.utc)

    month_year = today.strftime("%B %Y")

    if SEARCH_STRATEGY == "dual":

        return [

            f'site:linkedin.com/posts {keyword} "{month_year}"',

            f'site:linkedin.com/posts {keyword}',

        ]

    elif SEARCH_STRATEGY == "posts_only":

        return [

            f'site:linkedin.com/posts {keyword}',

        ]

    elif SEARCH_STRATEGY == "year":

        return [

            f'site:linkedin.com/posts {keyword} "{today.year}"',

        ]

    else:

        raise ValueError(
            f"Unknown LINKEDIN_SEARCH_STRATEGY: "
            f"{SEARCH_STRATEGY}"
        )


def normalize_url(url):
    if not url:
        return url

    parsed = urlparse(url)
    clean_path = parsed.path.rstrip("/")

    return urlunparse((
        parsed.scheme,
        parsed.netloc.lower(),
        clean_path,
        "",
        "",
        ""
    ))


def is_linkedin_url(url):
    try:
        return "linkedin.com" in urlparse(url).netloc.lower()
    except Exception:
        return False


def classify_url(url):
    u = url.lower()

    if "/posts/" in u:
        return "post"
    if "/pulse/" in u:
        return "article"
    if "/feed/update/" in u:
        return "feed_activity"

    return "other"


# ==========================================================
# KEYWORD RELEVANCE FILTERING
# ==========================================================
# DuckDuckGo doesn't strictly enforce the site:/exact-phrase query, so
# it can return LinkedIn URLs that are only loosely (or not at all)
# related to the searched keyword. These two gates check the keyword's
# significant words actually show up in (1) the raw search snippet
# (cheap, applied before fetching the page) and (2) the real scraped
# post content (authoritative, applied before insert/write).

_RELEVANCE_STOPWORDS = {
    "a", "an", "and", "the", "of", "in", "on", "for", "to", "with",
    "at", "by", "from", "as", "is", "are",
}

SNIPPET_MIN_MATCH_RATIO = float(
    os.getenv("LINKEDIN_SNIPPET_MIN_MATCH_RATIO", "0.3")
)
CONTENT_MIN_MATCH_RATIO = float(
    os.getenv("LINKEDIN_CONTENT_MIN_MATCH_RATIO", "0.7")
)


def _significant_keyword_tokens(keyword):
    # \w+(?:-\w+)* keeps hyphenated codes (J-20, J-36, DF-21) as one
    # token instead of splitting them into fragments ("j", "36") that
    # are too short to pass the length filter below -- losing the most
    # specific, most important word in the keyword entirely.
    words = re.findall(r"\w+(?:-\w+)*", keyword.lower(), re.UNICODE)
    return [
        w for w in words
        if len(w) > 2 and w not in _RELEVANCE_STOPWORDS
    ]


def _token_match_ratio(tokens, text_lower):
    if not tokens:
        return 1.0

    hits = sum(
        1 for t in tokens
        if re.search(rf"\b{re.escape(t)}\b", text_lower)
    )

    return hits / len(tokens)


def is_relevant_snippet(keyword, title, snippet):
    tokens = _significant_keyword_tokens(keyword)
    if not tokens:
        return True

    text_lower = " ".join(filter(None, [title, snippet])).lower()
    return _token_match_ratio(tokens, text_lower) >= SNIPPET_MIN_MATCH_RATIO


def is_relevant_content(keyword, title, main_text, hashtags):
    tokens = _significant_keyword_tokens(keyword)
    if not tokens:
        return True

    hashtags_text = " ".join(hashtags or [])

    text_lower = " ".join(
        filter(None, [title, main_text, hashtags_text])
    ).lower()

    return _token_match_ratio(
        tokens,
        text_lower
    ) >= CONTENT_MIN_MATCH_RATIO


def extract_activity_urn(url):
    decoded = unquote(url)

    m = re.search(r"urn:li:activity:\d+", decoded)
    if m:
        return m.group(0)

    m = re.search(r"activity-(\d+)", decoded)
    if m:
        return f"urn:li:activity:{m.group(1)}"

    return None


def already_exists(conn, url):
    """
    Unused by the current pipeline flow (dedup happens via
    seen_in_run / existing_activity_urns in process_url) but kept for
    ad-hoc/manual checks. activity_urn isn't a stored column anymore,
    so this only checks by post_url.
    """
    cur = conn.cursor()

    cur.execute(
        f"SELECT 1 FROM {TABLE_NAME} WHERE post_url = %s LIMIT 1;",
        (url,)
    )

    exists = cur.fetchone() is not None
    cur.close()
    return exists


def fetch_url(url):
    try:
        start = time.perf_counter()
        res = SESSION.get(
            url,
            timeout=25,
            allow_redirects=True,
        )
        elapsed = time.perf_counter() - start
        return {
            "status_code": res.status_code,
            "final_url": normalize_url(res.url),
            "html": res.text or "",
            "fetch_seconds": elapsed,
        }
    except Exception as e:
        PIPELINE_LOGGER.info(
            f"Fetch failed: {url}"
        )

        PIPELINE_LOGGER.exception(
            e,
            friendly_message=type(e).__name__,
            count_as_error=False
        )
        return {
            "status_code": None,
            "final_url": url,
            "html": "",
            "fetch_seconds": 0,
        }


def get_meta(soup, name=None, prop=None):
    if name:
        tag = soup.find("meta", attrs={"name": name})
    else:
        tag = soup.find("meta", attrs={"property": prop})

    return tag.get("content", "").strip() if tag and tag.get("content") else None


def extract_json_ld(soup):
    scripts = soup.find_all(
        "script",
        attrs={"type": "application/ld+json"}
    )

    for script in scripts:
        try:
            raw = script.get_text(strip=True)

            if not raw:
                continue

            data = json.loads(raw)

            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict):
                        typ = item.get("@type")

                        if typ in (
                            "Article",
                            "SocialMediaPosting",
                            "DiscussionForumPosting",
                            "VideoObject"
                        ):
                            return item

            elif isinstance(data, dict):
                typ = data.get("@type")

                if typ in (
                    "Article",
                    "SocialMediaPosting",
                    "DiscussionForumPosting",
                    "VideoObject"
                ):
                    return data

        except Exception:
            continue

    return {}


def extract_json_ld_author(json_ld):
    if not json_ld:
        return None

    author = json_ld.get("author")

    if isinstance(author, dict):
        return normalize_text(author.get("name"))

    creator = json_ld.get("creator")

    if isinstance(creator, dict):
        return normalize_text(creator.get("name"))

    return None


def extract_json_ld_date(json_ld):
    if not json_ld:
        return None, None

    value = json_ld.get("datePublished")

    if not value:
        return None, None

    try:
        parsed = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        return parsed.date().isoformat(), "exact"

    except Exception:
        return None, None


def extract_date_from_activity_id(url):
    """
    Fallback for pages whose JSON-LD has no datePublished.

    LinkedIn activity IDs are snowflake-style: the top bits are the
    creation time in milliseconds since the Unix epoch (id >> 22). Checked
    against 300 stored posts: the decoded date matched the JSON-LD
    datePublished on all 300 (within one day). Returns (date, confidence)
    like extract_json_ld_date, with confidence "activity_id".
    """
    m = re.search(r"activity[-:](\d{16,20})", unquote(url or ""))

    if not m:
        return None, None

    try:
        created = datetime.fromtimestamp(
            (int(m.group(1)) >> 22) / 1000,
            tz=timezone.utc,
        )
    except (OverflowError, OSError, ValueError):
        return None, None

    # Sanity window: LinkedIn launched 2003; reject nonsense decodes.
    if not (2010 <= created.year <= datetime.now(timezone.utc).year + 1):
        return None, None

    return created.date().isoformat(), "activity_id"


def extract_json_ld_content(json_ld):
    if not json_ld:
        return None

    candidates = [
        json_ld.get("articleBody"),
        json_ld.get("description"),
        json_ld.get("headline"),
        json_ld.get("name"),
    ]

    for c in candidates:
        c = remove_linkedin_boilerplate(
            normalize_text(c)
        )

        if c and len(c) > 20:
            return c

    return None


def extract_json_ld_engagement(json_ld):
    comments = None
    reactions = None

    if not json_ld:
        return comments, reactions

    comment_count = json_ld.get("commentCount")

    if isinstance(comment_count, int):
        comments = comment_count

    stats = json_ld.get("interactionStatistic")

    if isinstance(stats, dict):
        stats = [stats]

    if isinstance(stats, list):

        for stat in stats:

            if not isinstance(stat, dict):
                continue

            interaction_type = str(
                stat.get("interactionType", "")
            )

            count = stat.get(
                "userInteractionCount"
            )

            if not isinstance(count, int):
                continue

            if "LikeAction" in interaction_type:
                reactions = count

    return comments, reactions


def _comment_author_name(author):
    if isinstance(author, dict):
        return normalize_text(author.get("name"))
    if isinstance(author, str):
        return normalize_text(author)
    return None


def extract_json_ld_comments(json_ld):
    """
    Pull the embedded comment array from a public LinkedIn post page.

    LinkedIn server-renders a `comment` list in the SocialMediaPosting
    JSON-LD for public posts. Each entry is a schema.org Comment with
    `text`, `author`, and `dateCreated`. This requires NO login and NO
    paid API -- it's in the same markup we already fetch.

    Returns (comments_list, count) where comments_list is a list of
    {"author","text","date"} dicts (possibly empty) and count is the
    number extracted.
    """
    if not json_ld:
        return [], 0

    raw = json_ld.get("comment")

    if isinstance(raw, dict):
        raw = [raw]

    if not isinstance(raw, list):
        return [], 0

    out = []
    for c in raw:
        if not isinstance(c, dict):
            continue

        text = normalize_text(c.get("text"))
        if not text:
            continue

        out.append({
            "author": _comment_author_name(c.get("author")),
            "text": text,
            "date": c.get("dateCreated") or c.get("datePublished"),
        })

    return out, len(out)


def normalize_text(text):
    if not text:
        return None

    return re.sub(r"\s+", " ", text.replace("\n", " ")).strip() or None


def remove_linkedin_boilerplate(text):
    if not text:
        return None

    stop_phrases = [
        "To view or add a comment, sign in",
        "More Relevant Posts",
        "View Profile",
        "Connect More from this author",
        "Explore related topics",
        "LinkedIn ©",
        "Never miss a beat on the app",
        "Open the app",
    ]

    cleaned = text

    for phrase in stop_phrases:
        idx = cleaned.find(phrase)
        if idx != -1:
            cleaned = cleaned[:idx]

    noisy_patterns = [
        r"Agree & Join LinkedIn.*?Skip to main content",
        r"By clicking Continue.*?Cookie Policy",
        r"Sign in to view more content.*?Join now",
        r"LinkedIn is better on the app.*?Open the app",
        r"Sign in Join now",
        r"Join now Sign in",
        r"Report this post",
        r"Report this article",
        r"Like Comment Share Copy LinkedIn Facebook X",
    ]

    for pattern in noisy_patterns:
        cleaned = re.sub(pattern, " ", cleaned, flags=re.IGNORECASE | re.DOTALL)

    return normalize_text(cleaned)


def extract_visible_text(html):
    if not html:
        return None

    soup = BeautifulSoup(html, "html.parser")

    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    text = soup.get_text(" ", strip=True)
    text = normalize_text(text)

    return remove_linkedin_boilerplate(text)


def extract_title_author(title):
    """
    Parse the LinkedIn page <title> / og:title.

    Real LinkedIn post titles look like:
        "SIPRI on LinkedIn: #PeaceAndDevelopmentWeek | 3 comments"
        "Anit Mukherjee on LinkedIn: defence reforms | 41 reactions"
        "<Author> posted on LinkedIn"

    Returns (title_snippet, author). title_snippet is the part AFTER
    "on LinkedIn:" (the human-written post preview), which is what we
    actually want as a title. author is the name before "on LinkedIn".
    Either may be None.
    """
    if not title:
        return None, None

    # Strip trailing " | N comments" / " | N reactions" / " | LinkedIn"
    t = re.sub(
        r"\s*\|\s*(\d[\d,]*\s+(comments?|reactions?|likes?)|LinkedIn)\s*$",
        "",
        title,
        flags=re.IGNORECASE,
    ).strip()

    author = None
    snippet = None

    # Pattern: "<Author> on LinkedIn: <snippet>"
    m = re.search(r"^(.*?)\s+on LinkedIn:\s*(.*)$", t, flags=re.IGNORECASE)
    if m:
        author = m.group(1).strip() or None
        snippet = m.group(2).strip() or None
        return snippet, author

    # Pattern: "<Author> posted on LinkedIn" / "... | <Author> posted"
    m = re.search(r"\|\s*(.*?)\s+posted", title, flags=re.IGNORECASE)
    if m:
        author = m.group(1).strip() or None

    # Fallback: strip a leading "<Author> posted ..." prefix if present
    m2 = re.search(r"^(.*?)\s+posted on LinkedIn", t, flags=re.IGNORECASE)
    if m2 and not author:
        author = m2.group(1).strip() or None

    # Whatever's left of a pipe split becomes the title candidate
    snippet = t.split("|")[0].strip() if "|" in t else t
    snippet = snippet or None

    return snippet, author


def _norm_for_compare(s):
    if not s:
        return ""
    return re.sub(r"\s+", " ", s).strip().lower()


def _looks_like_body_prefix(candidate, main_text, ratio=0.9):
    """
    True if `candidate` is essentially just the opening of `main_text`.

    This is the core of the title bug: LinkedIn's JSON-LD `headline`
    is frequently just the first line/sentence of the post body, so a
    naive title == first line of the post. We detect that overlap and
    reject such candidates as titles.
    """
    c = _norm_for_compare(candidate)
    b = _norm_for_compare(main_text)

    if not c or not b:
        return False

    # Exact prefix of the body -> it's body text, not a title.
    if b.startswith(c):
        return True

    # Candidate is a long leading chunk that is mostly contained at the
    # start of the body (handles minor punctuation/ellipsis differences).
    head = b[: max(len(c), 1)]
    if len(c) >= 25:
        # crude char-overlap ratio on the leading window
        same = sum(1 for x, y in zip(c, head) if x == y)
        if same / len(c) >= ratio:
            return True

    return False


def _snippet_from_text(text, max_len=90):
    """Last-resort title: first sentence/line of body, trimmed."""
    if not text:
        return None
    text = normalize_text(text)
    if not text:
        return None
    # first sentence boundary or first line
    m = re.split(r"(?<=[.!?])\s+", text, maxsplit=1)
    first = m[0] if m else text
    if len(first) > max_len:
        first = first[:max_len].rsplit(" ", 1)[0].rstrip() + "…"
    return first or None


def derive_title(json_ld, og_title, page_title, main_text):
    """
    Produce a real title, avoiding the 'title == first line of post' bug.

    Priority:
      1. Parsed <title>/og:title snippet ("<Author> on LinkedIn: <snippet>")
         when it is NOT just a prefix of the body.
      2. JSON-LD headline/name when it is NOT just a prefix of the body.
      3. A trimmed first-sentence snippet of the body (clearly derived,
         short, and ellipsised so it reads as a preview, not a dup line).
    """
    # 1. Prefer the human-facing page title snippet.
    for source in (og_title, page_title):
        snippet, _author = extract_title_author(source)
        if snippet and not _looks_like_body_prefix(snippet, main_text):
            return normalize_text(snippet)

    # 2. JSON-LD headline / name, only if it's a genuine title.
    for key in ("headline", "name"):
        val = normalize_text((json_ld or {}).get(key))
        if val and not _looks_like_body_prefix(val, main_text):
            return val

    # 3. Derived preview snippet from the body.
    return _snippet_from_text(main_text)


def extract_author_from_url(url):
    try:
        path = urlparse(url).path.strip("/")
        parts = path.split("/")

        if len(parts) >= 2 and parts[0] == "posts":
            slug = re.sub(r"_.*$", "", parts[1])
            slug = slug.replace("-", " ").strip()
            return slug.title() if slug else None

    except Exception:
        pass

    return None


def choose_main_text(
    json_ld_content,
    meta_description,
    og_description,
    visible_text
):
    candidates = [
        json_ld_content,
        og_description,
        meta_description,
        visible_text,
    ]

    for c in candidates:
        c = remove_linkedin_boilerplate(
            normalize_text(c)
        )

        if c and len(c) > 80:
            return c

    for c in candidates:
        c = remove_linkedin_boilerplate(
            normalize_text(c)
        )

        if c:
            return c

    return None


def extract_hashtags(text):
    if not text:
        return []

    tags = sorted(
        set(re.findall(r"#[A-Za-z0-9_]+", text)),
        key=str.lower
    )

    return tags


def extract_external_links(text):
    if not text:
        return []

    links = re.findall(r"https?://[^\s)]+", text)
    links = [x.rstrip(".,;") for x in links]

    unique = []
    seen = set()

    for link in links:
        if link not in seen:
            seen.add(link)
            unique.append(link)

    return unique


def extract_engagement_counts(text):
    if not text:
        return None, None

    top_text = text[:1500]

    comments = None
    reactions = None

    m = re.search(r"\b(\d[\d,]*)\s+comments?\b", top_text, flags=re.IGNORECASE)
    if m:
        comments = int(m.group(1).replace(",", ""))

    m = re.search(r"\b(\d[\d,]*)\s+reactions?\b", top_text, flags=re.IGNORECASE)
    if m:
        reactions = int(m.group(1).replace(",", ""))

    return comments, reactions


def extract_record(page, item, collected_dt):
    html = page["html"]

    soup = (
        BeautifulSoup(html, "html.parser")
        if html
        else BeautifulSoup("", "html.parser")
    )

    page_title = (
        soup.title.get_text(" ", strip=True)
        if soup.title
        else None
    )

    if page_title:

        lower_title = page_title.lower()

        if (
            "sign up" in lower_title
            or "login" in lower_title
        ):
            return None

    json_ld = extract_json_ld(soup)

    meta_description = get_meta(
        soup,
        name="description"
    )

    og_title = get_meta(
        soup,
        prop="og:title"
    )

    og_description = get_meta(
        soup,
        prop="og:description"
    )

    media_url = get_meta(
        soup,
        prop="og:image"
    )

    visible_text = extract_visible_text(html)

    json_content = extract_json_ld_content(
        json_ld
    )

    main_text = choose_main_text(
        json_content,
        meta_description,
        og_description,
        visible_text
    )

    # ---- Title: derived AFTER main_text so we can reject titles that
    # ---- are just the first line of the post body (the title bug). ----
    title = derive_title(
        json_ld,
        og_title,
        page_title,
        main_text,
    )

    # Author resolution order:
    #   JSON-LD author  ->  "<Author> on LinkedIn:" from page title
    #   ->  slug from URL
    author_or_page = extract_json_ld_author(json_ld)

    if not author_or_page:
        _snip, title_author = extract_title_author(
            og_title or page_title
        )
        if title_author:
            author_or_page = title_author

    if not author_or_page:
        author_or_page = extract_author_from_url(
            item["url"]
        )

    published_date, date_confidence = (
        extract_json_ld_date(json_ld)
    )

    # No datePublished in the page: derive the date from the activity ID in
    # the URL instead of dropping the post as "unknown_date".
    if not published_date:
        published_date, date_confidence = (
            extract_date_from_activity_id(item["url"])
        )

    # if not published_date:
    #     published_date, date_confidence = (
    #         extract_published_date(
    #             "",
    #             visible_text,
    #             collected_dt
    #         )
    #     )

    comment_count, reaction_count = (
        extract_json_ld_engagement(
            json_ld
        )
    )

    if (
        comment_count is None
        and reaction_count is None
    ):
        comment_count, reaction_count = (
            extract_engagement_counts(
                visible_text
            )
        )

    # Actual comment bodies from the embedded JSON-LD (no login / no API).
    comments, comments_extracted = extract_json_ld_comments(json_ld)

    # If JSON-LD gave us no numeric commentCount but we scraped comment
    # bodies, use the scraped count as the floor.
    if comment_count is None and comments_extracted:
        comment_count = comments_extracted

    # Field names match the SERVER columns so the local table mirrors
    # shaktidb 1:1 (pushToserver.py pushes these straight across).
    return {
        "post_url": item["url"],
        "keyword": item["keyword"],
        "content_type": item["content_type"],
        "title": title,
        "author_page": author_or_page,
        "main_text": main_text,
        "hashtags": extract_hashtags(main_text),
        "external_links": extract_external_links(main_text),
        "media_url": media_url,
        "posted_at": published_date,          # date str; cast on insert
        "date_confidence": date_confidence,
        "comment_count": comment_count,
        "reaction_count": reaction_count,
        "comments": comments,
        "scraped_at": collected_dt.replace(tzinfo=None),

        # kept in the returned dict for JSONL / debugging only -- not
        # a DB column, not inserted.
        "comments_extracted": comments_extracted,
    }


def is_recent_enough(record, collected_dt):
    if not record["posted_at"]:
        if SKIP_UNKNOWN_DATES:
            return False, "unknown_date"
        return True, "unknown_date_allowed"

    try:
        post_date = datetime.strptime(
            record["posted_at"],
            "%Y-%m-%d"
        ).date()

    except Exception:
        return False, "bad_date"

    days_old = (
        collected_dt.date() - post_date
    ).days

    # Reject future dates
    if days_old < 0:
        return False, "future_date"

    if days_old > MAX_POST_AGE_DAYS:
        return False, f"too_old_{days_old}_days"

    return True, f"recent_{days_old}_days"


def insert_record(conn, record):
    cur = conn.cursor()

    # Serialize the extracted comment bodies to JSON for the JSONB column.
    params = dict(record)

    params["hashtags_json"] = json.dumps(
        record.get("hashtags") or [],
        ensure_ascii=False,
    )

    params["external_links_json"] = json.dumps(
        record.get("external_links") or [],
        ensure_ascii=False,
    )


    params["comments_json"] = json.dumps(
        record.get("comments") or [],
        ensure_ascii=False,
    )

    cur.execute(f"""
        INSERT INTO {TABLE_NAME} (
            post_url, keyword, content_type, title, author_page,
            main_text, hashtags, external_links, media_url,
            posted_at, date_confidence, comment_count, reaction_count,
            comments, scraped_at
        )
        VALUES (
            %(post_url)s, %(keyword)s, %(content_type)s, %(title)s, %(author_page)s,
            %(main_text)s, %(hashtags_json)s::jsonb, %(external_links_json)s::jsonb, %(media_url)s,
            %(posted_at)s::timestamptz, %(date_confidence)s,
            %(comment_count)s, %(reaction_count)s,
            %(comments_json)s::jsonb,
            %(scraped_at)s
        )
        ON CONFLICT DO NOTHING;
    """, params)

    affected = cur.rowcount

    conn.commit()
    cur.close()

    return affected


def write_jsonl(record):
    """
    Append a single LinkedIn record to today's JSONL output file.

    Shares this file with linkedin_pipeline_v6.py (used for one-off
    topical pulls, e.g. PoJK), which can run standalone alongside this
    production pipeline, so the append is guarded by a cross-process
    lock in addition to the in-process JSONL_LOCK.
    """

    output_file = (
        OUTPUT_DIR /
        f"linkedin_results_{datetime.now().strftime('%Y%m%d')}.jsonl"
    )

    with JSONL_LOCK, file_lock(str(output_file) + ".lock"):

        with open(
            output_file,
            "a",
            encoding="utf-8"
        ) as f:

            json.dump(
                record,
                f,
                ensure_ascii=False,
                default=str
            )

            f.write("\n")


DDG_RETRY_ATTEMPTS = int(os.getenv("LINKEDIN_DDG_RETRY_ATTEMPTS", "3"))
DDG_RETRY_BACKOFF_SECONDS = float(
    os.getenv("LINKEDIN_DDG_RETRY_BACKOFF_SECONDS", "4")
)
# After this many queries in a row exhaust their retries, DuckDuckGo is
# treated as down for the rest of the run and queries go back to a single
# attempt, so an outage cannot stretch one run by tens of minutes.
DDG_BREAKER_THRESHOLD = 5


def _ddg_text_with_retry(ddgs, query, retry=True):
    """ddgs.text() with a short exponential backoff on transient failures
    (timeouts / rate limits). A single failed search used to drop the whole
    keyword for that cycle (see the Aug 5, Oct 30 and Nov 1 outage bursts)."""
    attempts = max(1, DDG_RETRY_ATTEMPTS) if retry else 1

    for attempt in range(1, attempts + 1):
        try:
            return ddgs.text(
                query,
                max_results=MAX_RESULTS_PER_QUERY
            )
        except Exception as e:
            if attempt == attempts:
                raise

            wait = (
                DDG_RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1))
                + random.uniform(0, 1)
            )

            print(
                f"[SEARCH RETRY {attempt}/{attempts - 1}] {query} "
                f"({type(e).__name__}) - waiting {wait:.1f}s"
            )

            time.sleep(wait)


def discover_urls(keywords):

    candidate_urls = []
    seen_urls = set()
    snippet_rejected = 0
    ddg_state = {"consecutive_failures": 0}

    with DDGS() as ddgs:

        for keyword in keywords:

            print(f"\n========== KEYWORD: {keyword} ==========")

            for query in build_queries(keyword):

                print(f"Searching: {query}")

                try:

                    results = _ddg_text_with_retry(
                        ddgs,
                        query,
                        retry=(
                            ddg_state["consecutive_failures"]
                            < DDG_BREAKER_THRESHOLD
                        ),
                    )
                    ddg_state["consecutive_failures"] = 0

                    for r in results:

                        url = r.get("href") or r.get("url")
                        url = normalize_url(url)

                        if not url:
                            continue

                        if not is_linkedin_url(url):
                            continue

                        content_type = classify_url(url)

                        if content_type not in ALLOWED_TYPES:
                            continue

                        if url in seen_urls:
                            continue

                        if not is_relevant_snippet(
                            keyword,
                            r.get("title"),
                            r.get("body"),
                        ):
                            snippet_rejected += 1
                            continue

                        seen_urls.add(url)

                        candidate_urls.append({

                            "keyword": keyword,

                            "search_query": query,

                            "url": url,

                            "content_type": content_type,

                            "raw_search_title": r.get("title"),

                            "raw_search_snippet": r.get("body"),

                        })

                except Exception as e:

                    ddg_state["consecutive_failures"] += 1

                    print(f"[SEARCH FAILED] {query}")

                    print(e)
                    PIPELINE_LOGGER.info(
                        f"DDG search failed: {query}"
                    )

                    PIPELINE_LOGGER.exception(
                        e,
                        friendly_message=type(e).__name__,
                        count_as_error=False
                    )
                time.sleep(0.5)

    print(f"Snippet-stage rejected: {snippet_rejected}")

    return candidate_urls


def process_url(
    item,
    collected_dt,
    seen_in_run,
    existing_activity_urns,
    counters
):
    try:

        PIPELINE_LOGGER.log_keyword(item["keyword"])
        conn = get_conn()

        activity_urn = extract_activity_urn(item["url"])
        dedupe_key = activity_urn or item["url"]

        with COUNTER_LOCK:
            counters["discovered"] += 1

        with SEEN_LOCK:

            if dedupe_key in seen_in_run:

                with COUNTER_LOCK:
                    counters["duplicate_run"] += 1

                return

            seen_in_run.add(dedupe_key)

        if (
            activity_urn
            and
            activity_urn in existing_activity_urns
        ):

            with COUNTER_LOCK:
                counters["duplicate_db"] += 1

            return

        print(f"Fetching: {item['url']}")
        PIPELINE_LOGGER.info(f"Fetching: {item['url']}")
        page = fetch_url(item["url"])

        with COUNTER_LOCK:
            counters["fetched"] += 1
            counters["fetch_time_total"] += page["fetch_seconds"]

        record = extract_record(
            page,
            item,
            collected_dt
        )

        if not record:

            with COUNTER_LOCK:
                counters["login_pages"] += 1

            PIPELINE_LOGGER.warning(
                f"LinkedIn login page encountered: {item['url']}"
            )

            print(f"Login page: {item['url']}")
            return

        if not is_relevant_content(
            item["keyword"],
            record.get("title"),
            record.get("main_text"),
            record.get("hashtags"),
        ):

            with COUNTER_LOCK:
                counters["irrelevant"] += 1

            print(
                f"Skipping irrelevant match ({item['keyword']}): "
                f"{item['url']}"
            )
            PIPELINE_LOGGER.info(
                f"Irrelevant match skipped for '{item['keyword']}': "
                f"{item['url']}"
            )
            return

        keep_record, reason = is_recent_enough(
            record,
            collected_dt
        )

        if not keep_record:

            with COUNTER_LOCK:
                counters["too_old"] += 1

            print(
                f"Skipping not-fresh record ({reason}): "
                f"{item['url']}"
            )

            return

        affected = insert_record(
            conn,
            record
        )

        if affected:

            with COUNTER_LOCK:
                counters["inserted"] += 1

            write_jsonl(record)

            print(f"Inserted: {item['url']}")

        else:

            with COUNTER_LOCK:
                counters["insert_conflicts"] += 1

            print(f"Duplicate insert: {item['url']}")

    except Exception as e:

        PIPELINE_LOGGER.exception(e)

        raise

    finally:
        conn.close()



def main():

    global PIPELINE_LOGGER

    PIPELINE_LOGGER = PipelineRunLogger(
        pipeline_name="linkedin_keyword_monitor",
        item_type="POST"
    )

    PIPELINE_LOGGER.start()

    keywords = load_keywords()

    search_start = time.perf_counter()

    candidate_urls = discover_urls(keywords)

    search_duration = time.perf_counter() - search_start

    print()

    print("=" * 60)

    print(f"URLs discovered : {len(candidate_urls)}")

    print("=" * 60)

    print()

    PIPELINE_LOGGER.set_items_loaded(len(keywords))

    collected_dt = datetime.now(timezone.utc)

    PIPELINE_LOGGER.log_section("Pipeline Configuration")

    PIPELINE_LOGGER.info("LinkedIn DAILY cron pipeline started")
    PIPELINE_LOGGER.info(f"Keyword file: {KEYWORDS_FILE or 'PostgreSQL monitor_targets (linkedin/keyword)'}")
    PIPELINE_LOGGER.info(f"Keywords loaded: {len(keywords)}")
    PIPELINE_LOGGER.info(f"Max results per query: {MAX_RESULTS_PER_QUERY}")
    PIPELINE_LOGGER.info(f"Max post age days: {MAX_POST_AGE_DAYS}")
    PIPELINE_LOGGER.info(f"Skip unknown dates: {SKIP_UNKNOWN_DATES}")
    PIPELINE_LOGGER.info(
        f"Search strategy: {SEARCH_STRATEGY}"
    )


    counters = {
        # Discovery
        "discovered": 0,

        # Duplicate filtering
        "duplicate_run": 0,
        "duplicate_db": 0,

        # Processing
        "fetched": 0,
        "login_pages": 0,
        "parse_failures": 0,
        "too_old": 0,
        "irrelevant": 0,

        # Database
        "inserted": 0,
        "insert_conflicts": 0,

        # Performance
        "fetch_time_total": 0,
    }

    seen_in_run = set()

    startup_conn = get_conn()

    # Self-provision: create the local table if it doesn't exist yet.
    ensure_schema(startup_conn)

    existing_activity_urns = load_existing_activity_urns(
        startup_conn
    )

    startup_conn.close()
    processing_start = time.perf_counter()

    try:

        MAX_WORKERS = 8

        with ThreadPoolExecutor(
            max_workers=MAX_WORKERS
        ) as executor:

            futures = {

                executor.submit(

                    process_url,

                    item,

                    collected_dt,

                    seen_in_run,

                    existing_activity_urns,

                    counters

                ): item

                for item in candidate_urls

            }

            for future in as_completed(futures):

                item = futures[future]

                try:

                    future.result()

                    print(f"✓ Finished: {item['url']}")

                    PIPELINE_LOGGER.info(
                        f"Finished url: {item['url']}"
                    )

                    PIPELINE_LOGGER.increment_items_processed()

                except Exception as e:

                    print(f"✗ Failed: {item['url']}")

                    PIPELINE_LOGGER.exception(
                        e,
                        friendly_message=type(e).__name__
                    )

    except Exception as e:

        friendly_message = PIPELINE_LOGGER.exception(e)

        PIPELINE_LOGGER.finish_failed(friendly_message)

        raise
    processing_duration = (
        time.perf_counter() - processing_start
    )
    if counters["fetched"] > 0:
        avg_fetch = (
            counters["fetch_time_total"]
            / counters["fetched"]
    )
    else:
        avg_fetch = 0

    print("\nPIPELINE SUMMARY")
    print("=" * 60)

    print(f"URLs discovered           : {counters['discovered']}")

    print(f"Duplicate (same run)      : {counters['duplicate_run']}")

    print(f"Duplicate (database)      : {counters['duplicate_db']}")

    print(f"Fetched pages             : {counters['fetched']}")

    print(f"Login pages               : {counters['login_pages']}")

    print(f"Too old / unknown         : {counters['too_old']}")

    print(f"Irrelevant (keyword mismatch) : {counters['irrelevant']}")

    print(f"Insert conflicts          : {counters['insert_conflicts']}")

    print(f"Inserted                  : {counters['inserted']}")

    PIPELINE_LOGGER.info(
        f"URLs discovered: {counters['discovered']}"
    )

    PIPELINE_LOGGER.info(
        f"Duplicate (same run): {counters['duplicate_run']}"
    )

    PIPELINE_LOGGER.info(
        f"Duplicate (database): {counters['duplicate_db']}"
    )

    PIPELINE_LOGGER.info(
        f"Fetched pages: {counters['fetched']}"
    )

    PIPELINE_LOGGER.info(
        f"Login pages: {counters['login_pages']}"
    )

    PIPELINE_LOGGER.info(
        f"Too old / unknown: {counters['too_old']}"
    )

    PIPELINE_LOGGER.info(
        f"Irrelevant (keyword mismatch): {counters['irrelevant']}"
    )

    PIPELINE_LOGGER.info(
        f"Insert conflicts: {counters['insert_conflicts']}"
    )

    PIPELINE_LOGGER.info(
        f"Inserted: {counters['inserted']}"
    )

    PIPELINE_LOGGER.increment_duplicates(
        counters["duplicate_run"]
        +
        counters["duplicate_db"]
    )
    PIPELINE_LOGGER.increment_rows_inserted(
        counters["inserted"]
    )
    PIPELINE_LOGGER.set_urls_discovered(
        counters["discovered"]
    )

    PIPELINE_LOGGER.set_urls_fetched(
        counters["fetched"]
    )

    PIPELINE_LOGGER.set_login_pages(
        counters["login_pages"]
    )

    PIPELINE_LOGGER.set_too_old(
        counters["too_old"]
    )

    PIPELINE_LOGGER.set_insert_conflicts(
        counters["insert_conflicts"]
    )

    PIPELINE_LOGGER.set_search_duration(
        search_duration
    )

    PIPELINE_LOGGER.set_processing_duration(
        processing_duration
    )

    PIPELINE_LOGGER.set_average_fetch_time(
        avg_fetch
    )

    PIPELINE_LOGGER.finish_success(
        f"Processed {len(keywords)} of {len(keywords)} keywords successfully."
    )


if __name__ == "__main__":
    main()
