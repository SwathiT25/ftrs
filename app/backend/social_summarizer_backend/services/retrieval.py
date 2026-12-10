"""Hybrid post retrieval for the Social Media Summarizer (2026-10-29).

Replaces the newest-first regex scan that used to feed the Report Generator, Daily Digest and Alert
Sessions. Two lanes run side by side and are merged:

  * Postgres lane (all 14 platforms): word-boundary match of the keyword phrases -- and of the
    LLM-expanded aliases -- over the post text, its `translated_*` column and the scraper's keyword
    column; or, with handles, every post of those accounts. Capped per author and per day so one
    account or one busy day cannot fill the pool. This lane also covers the days the index has not
    caught up with yet (`social-posts` trailed Postgres by 6-8 days on 2026-10-29) and the five
    platforms the index does not hold (mastodon, whatsapp, truthsocial, tiktok, baidu).
  * Index lane (the 10 platforms in OpenSearch `social-posts`, keyword searches only): the Social
    chatbot's retrieval -- BM25 + bge-m3 kNN per query per platform, fused by reciprocal rank -- which
    finds posts that say the same thing in other words or another language.

Every candidate is then scored by bge-m3 cosine similarity against the topic, embedded with the
one-line description the expansion step writes (see _score for why not the chatbot's cross-encoder);
near-duplicates (retweets, cross-posts, one link shared by many accounts) are folded into one; the
JUDGE_POOL most similar posts, literal matches included, are screened by the LLM ("is this post
about the topic?", _judge); and the posts handed to the report are picked round-robin across platforms
with a per-author and per-day cap. If the judge is unavailable, a post needs a literal keyword match
or a cosine of SOCIAL_SUMMARIZER_MIN_SIMILARITY (0.50).
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import psycopg2

from . import summarizer_service as svc

logger = logging.getLogger("backend.social_summarizer.retrieval")

SQL_CAP = 300               # rows per platform from the Postgres lane
SQL_PER_AUTHOR = 10         # ... of which at most this many from one account
SQL_WORKERS = 5             # platforms queried concurrently (one connection each)
SQL_TIMEOUT_MS = 60000
INDEX_LANE_SIZE = 40        # hits per (query, platform, lane) from OpenSearch
INDEX_PER_TABLE = 60        # fused index candidates kept per platform
MAX_INDEX_QUERIES = 12      # keyword + alias queries sent to the index
SCORE_POOL = 800            # candidates given a relevance score
EMBED_BATCH = 32
EMBED_WORKERS = 4
SCORE_CHARS = 700           # post text + translation embedded per post


def _min_similarity() -> float:
    """Without a judge verdict, a post that does not literally contain a keyword needs this cosine (read at use)."""
    return float(os.environ.get("SOCIAL_SUMMARIZER_MIN_SIMILARITY", "0.50"))
PER_AUTHOR = 3              # posts from one account in the final selection
EXPANSION_TIMEOUT_S = 20.0
MAX_ALIASES = 4


class RetrievalUnavailable(RuntimeError):
    """No lane could search at all (database and index both failed)."""


@dataclass
class Topic:
    keyword: str
    description: str = ""
    aliases: list[str] = field(default_factory=list)

    def score_query(self) -> str:
        return f"{self.keyword}: {self.description}" if self.description else self.keyword


# --- query expansion -------------------------------------------------------------------------------

def _clean_alias(value, keyword: str) -> str | None:
    text = re.sub(r"\s+", " ", str(value or "")).strip().strip('"\'')
    if not (2 <= len(text) <= 60) or len(text.split()) > 6:
        return None
    if text.casefold() == keyword.casefold() or "," in text:
        return None
    return text


def expand_topics(keywords: list[str]) -> list[Topic]:
    """One short LLM call: a description and up to MAX_ALIASES alternative names per keyword (full
    names of abbreviations, abbreviations of names, common spellings and transliterations). Any
    failure falls back to the bare keywords -- expansion only widens recall."""
    topics = [Topic(k) for k in keywords]
    if not topics or os.environ.get("SOCIAL_SUMMARIZER_QUERY_EXPANSION", "true").strip().lower() == "false":
        return topics
    try:
        client, model = svc._llm()
        prompt = (
            "For each search keyword below, used to find social media posts for an intelligence report "
            "(South Asia focus), give a one-sentence description of what it most likely refers to and up to "
            f"{MAX_ALIASES} alternative names a post could use instead: the full name of an abbreviation, the "
            "abbreviation of a name, common alternative spellings or transliterations. No broader or related "
            "topics, no hashtags. Answer with JSON only: "
            '{"topics": [{"keyword": "...", "description": "...", "aliases": ["..."]}]}\n\nKeywords:\n'
            + "\n".join(f"- {t.keyword}" for t in topics)
        )
        response = client.with_options(timeout=EXPANSION_TIMEOUT_S, max_retries=0).chat.completions.create(
            model=model, messages=[{"role": "user", "content": prompt}], temperature=0, max_tokens=700,
        )
        text = response.choices[0].message.content or ""
        match = re.search(r"\{.*\}", text, re.S)
        rows = json.loads(match.group(0)).get("topics", []) if match else []
        by_keyword = {str(r.get("keyword", "")).strip().casefold(): r for r in rows if isinstance(r, dict)}
        for topic in topics:
            row = by_keyword.get(topic.keyword.casefold())
            if not row:
                continue
            topic.description = re.sub(r"\s+", " ", str(row.get("description") or "")).strip()[:240]
            seen = {topic.keyword.casefold()}
            for alias in row.get("aliases") or []:
                clean = _clean_alias(alias, topic.keyword)
                if clean and clean.casefold() not in seen:
                    seen.add(clean.casefold())
                    topic.aliases.append(clean)
                if len(topic.aliases) >= MAX_ALIASES:
                    break
    except Exception as exc:
        logger.warning("social summarizer query expansion skipped (%s)", type(exc).__name__)
    return topics


# --- lanes ---------------------------------------------------------------------------------------

def _row_to_post(channel: str, row) -> dict:
    pk, author, content, translation, posted, url = row
    return {"platform": channel, "pk": str(pk), "author": author, "content": content or "",
            "translation": translation or "", "date": posted, "url": url}


def _sql_lane(channel: str, phrases: list[str], handles: set[str], start: str, end: str, per_day: int) -> list[dict]:
    # Accounts the analyst picked are not capped per author: they are the point of the report.
    query, params = svc.build_lane_query(channel, phrases, handles, start, end, cap=SQL_CAP,
                                         per_author=SQL_CAP if handles else SQL_PER_AUTHOR, per_day=per_day)
    if not query:
        return []
    conn = psycopg2.connect(**svc.db_config())
    try:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = %s", (SQL_TIMEOUT_MS,))
            cur.execute(query, params)
            return [_row_to_post(channel, row) for row in cur.fetchall()]
    finally:
        conn.close()


def _fetch_by_pk(table_pks: dict[str, list[str]]) -> dict[tuple[str, str], dict]:
    """Postgres rows for index hits, in the same shape as the Postgres lane."""
    out: dict[tuple[str, str], dict] = {}
    if not table_pks:
        return out
    conn = psycopg2.connect(**svc.db_config())
    try:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = %s", (SQL_TIMEOUT_MS,))
            for channel, pks in table_pks.items():
                query = svc.build_pk_query(channel)
                if not query or not pks:
                    continue
                cur.execute(query, (list(pks),))
                for row in cur.fetchall():
                    post = _row_to_post(channel, row)
                    out[(channel, post["pk"])] = post
    finally:
        conn.close()
    return out


def _index_lane(topics: list[Topic], channels: list[str], start: str, end: str) -> tuple[list[dict], dict]:
    """The Social chatbot's hybrid search (BM25 + kNN per query per platform, RRF) over `social-posts`."""
    from social_media_service.modules.social.infrastructure.opensearch import build_bm25_query, build_vector_query
    from unified_chat.adapters.social import _SocialRuntime

    table_to_channel = {svc.PLATFORM_MAP[ch]["table"]: ch for ch in channels if svc.PLATFORM_MAP[ch].get("indexed")}
    if not table_to_channel or not topics:
        return [], {"index_queries": 0}
    queries: list[tuple[int, str]] = []
    for i, topic in enumerate(topics):
        queries.extend((i, text) for text in [topic.keyword, *topic.aliases])
    queries = queries[:MAX_INDEX_QUERIES]
    # The index filter is inclusive and in UTC; widen it by a day and cut exactly on the Postgres date below.
    lo = (date.fromisoformat(start) - timedelta(days=1)).isoformat() if start else None
    hi = (date.fromisoformat(end) + timedelta(days=1)).isoformat() + "T23:59:59" if end else None
    runtime = _SocialRuntime()
    try:
        vectors: list[list[float]] = []
        try:
            vectors = runtime.embed_queries([text for _, text in queries])
        except Exception as exc:
            logger.warning("social summarizer embedding failed (%s); keyword index search only", type(exc).__name__)
        operations, keys = [], []
        for q_index, (topic_index, text) in enumerate(queries):
            for table in table_to_channel:
                lanes = [("bm25", build_bm25_query(text, size=INDEX_LANE_SIZE, platforms=[table], date_range=(lo, hi)))]
                if vectors:
                    lanes.append(("vector", build_vector_query(vectors[q_index], size=INDEX_LANE_SIZE,
                                                               platforms=[table], date_range=(lo, hi))))
                for lane, body in lanes:
                    body["_source"] = ["table", "pk"]
                    operations.append({"body": body})
                    keys.append((topic_index, table, lane))
        responses = runtime.search_many(operations)
    finally:
        runtime.close()

    fused: dict[tuple[str, str], dict] = {}
    failed = 0
    for (topic_index, table, lane), response in zip(keys, responses):
        if isinstance(response, Exception):
            failed += 1
            continue
        for hit in response:
            item = fused.setdefault((table, str(hit["pk"])), {"rrf": 0.0, "topics": set(), "lanes": set()})
            item["rrf"] += 1.0 / (60 + int(hit["rank"]))
            item["topics"].add(topic_index)
            item["lanes"].add(lane)
    if failed == len(keys):
        raise RetrievalUnavailable("every index search lane failed")
    per_table: dict[str, list] = defaultdict(list)
    for (table, pk), item in fused.items():
        per_table[table].append((pk, item))
    wanted: dict[str, list[str]] = {}
    meta: dict[tuple[str, str], dict] = {}
    for table, rows in per_table.items():
        rows.sort(key=lambda r: r[1]["rrf"], reverse=True)
        channel = table_to_channel[table]
        wanted[channel] = [pk for pk, _ in rows[:INDEX_PER_TABLE]]
        for pk, item in rows[:INDEX_PER_TABLE]:
            meta[(channel, pk)] = item
    rows = _fetch_by_pk(wanted)
    posts = []
    for key, post in rows.items():
        item = meta[key]
        post.update(rrf=item["rrf"], topics=set(item["topics"]), lanes={f"index_{lane}" for lane in item["lanes"]})
        posts.append(post)
    return posts, {"index_queries": len(queries), "index_lanes_failed": failed, "index_candidates": len(posts)}


# --- scoring, de-duplication, selection ----------------------------------------------------------

def _score_text(post: dict) -> str:
    content = svc._clean_content_for_matching(str(post.get("content") or ""))
    translation = str(post.get("translation") or "").strip()
    text = content[:SCORE_CHARS]
    if translation and translation.casefold() not in content.casefold():
        text = f"{content[:SCORE_CHARS // 2]}\n[EN] {translation}"[:SCORE_CHARS]
    return text


def _score(topics: list[Topic], posts: list[dict]) -> bool:
    """Sets post['relevance'] to the best bge-m3 cosine between the post and the topics that found it,
    each topic embedded as "keyword: description". Returns True when every post was scored.

    Not the cross-encoder the chatbot uses: against a bare report keyword it scores by surface overlap.
    Measured 2026-10-29: "Baloch Liberation Army claims responsibility for the attack on a Frontier
    Corps post" scored 0.003-0.06 against every BLA phrasing while "Bla bla bla" scored 0.84 against
    "BLA". The described-topic cosine put the on-topic posts at 0.48-0.64 and the rest at <= 0.45."""
    from unified_chat.adapters.social import _SocialRuntime

    runtime = _SocialRuntime()
    try:
        topic_vectors = runtime.embed_queries([t.score_query()[:2000] for t in topics])

        def embed(batch: list[int]):
            return batch, runtime.embed_queries([_score_text(posts[i]) for i in batch])

        batches = [list(range(i, min(i + EMBED_BATCH, len(posts)))) for i in range(0, len(posts), EMBED_BATCH)]
        vectors: dict[int, list[float]] = {}
        with ThreadPoolExecutor(max_workers=EMBED_WORKERS) as pool:
            for batch, rows in pool.map(embed, batches):
                vectors.update(zip(batch, rows))
    except Exception as exc:
        logger.warning("social summarizer relevance scoring failed (%s)", type(exc).__name__)
        for post in posts:
            post["relevance"] = None
        return False
    finally:
        runtime.close()

    def unit(v):
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    topic_units = [unit(v) for v in topic_vectors]
    for i, post in enumerate(posts):
        v = unit(vectors[i])
        post["relevance"] = max(sum(a * b for a, b in zip(v, topic_units[t])) for t in (post["topics"] or range(len(topics))))
    return bool(posts)


JUDGE_POOL = 240            # most similar candidates (literal matches included) shown to the LLM judge
JUDGE_MIN_SIMILARITY = 0.38 # non-literal candidates below this never reach the judge
JUDGE_BATCH = 30
JUDGE_WORKERS = 4
JUDGE_CHARS = 280
JUDGE_TIMEOUT_S = 60.0


def _judge(topics: list[Topic], posts: list[dict]) -> list[bool | None]:
    """Per post: does it discuss the topic? Short LLM calls over numbered excerpts, JUDGE_BATCH at a
    time and JUDGE_WORKERS in parallel. None = that batch failed (the caller falls back to literal
    match or high similarity). Neither the cross-encoder nor cosine alone separates topical posts
    reliably (see _score); "is this post about X" is what the report needs."""
    verdicts: list[bool | None] = [None] * len(posts)
    if not posts or os.environ.get("SOCIAL_SUMMARIZER_LLM_JUDGE", "true").strip().lower() == "false":
        return verdicts
    try:
        client, model = svc._llm()
    except Exception as exc:
        logger.warning("social summarizer judge unavailable (%s)", type(exc).__name__)
        return verdicts
    topic_lines = "\n".join(f"- {t.keyword}" + (f" ({t.description})" if t.description else "") for t in topics)

    def excerpt(post: dict) -> str:
        content = re.sub(r"\s+", " ", svc._clean_content_for_matching(str(post.get("content") or "")))[:JUDGE_CHARS]
        translation = re.sub(r"\s+", " ", str(post.get("translation") or "")).strip()
        if translation and translation.casefold() not in content.casefold():
            content += f" [EN: {translation[:200]}]"
        return content

    def run(offset: int):
        batch = posts[offset:offset + JUDGE_BATCH]
        prompt = (
            "You screen social media posts for an intelligence report on the topic(s):\n" + topic_lines + "\n\n"
            "A post is relevant if it reports, discusses or comments on the topic (in any language), not if it "
            "only shares a word with it. Answer with JSON only: {\"relevant\": [numbers of the relevant posts]}\n\n"
            + "\n".join(f"{i}. {excerpt(p)}" for i, p in enumerate(batch, 1))
        )
        try:
            response = client.with_options(timeout=JUDGE_TIMEOUT_S, max_retries=0).chat.completions.create(
                model=model, messages=[{"role": "user", "content": prompt}], temperature=0, max_tokens=300,
            )
            match = re.search(r"\{.*\}", response.choices[0].message.content or "", re.S)
            numbers = {int(n) for n in json.loads(match.group(0)).get("relevant", [])} if match else None
        except Exception as exc:
            logger.warning("social summarizer judge batch failed (%s)", type(exc).__name__)
            return offset, None
        if numbers is None:
            return offset, None
        return offset, [i in numbers for i in range(1, len(batch) + 1)]

    with ThreadPoolExecutor(max_workers=JUDGE_WORKERS) as pool:
        for offset, result in pool.map(run, range(0, len(posts), JUDGE_BATCH)):
            if result is not None:
                verdicts[offset:offset + len(result)] = result
    return verdicts


_URL = re.compile(r"https?://\S+|www\.\S+")
_RT = re.compile(r"^\s*rt\s+@\w+:?\s*", re.I)


def _dup_key(post: dict) -> str | None:
    text = _RT.sub("", _URL.sub(" ", str(post.get("content") or ""))).casefold()
    text = re.sub(r"[^\w]+", " ", text).strip()
    return text[:200] if len(text) >= 30 else None


def _dedupe(posts: list[dict]) -> list[dict]:
    """Folds near-identical posts into the best-scored copy; `duplicates` counts the others."""
    kept: list[dict] = []
    by_key: dict[str, dict] = {}
    for post in posts:                     # already sorted best first
        keys = [k for k in (_dup_key(post), (post.get("url") or "").strip() or None) if k]
        first = next((by_key[k] for k in keys if k in by_key), None)
        if first is not None:
            first["duplicates"] = first.get("duplicates", 0) + 1
            continue
        post.setdefault("duplicates", 0)
        kept.append(post)
        for k in keys:
            by_key[k] = post
    return kept


def _day(post: dict) -> str:
    value = post.get("date")
    return value.strftime("%Y-%m-%d") if hasattr(value, "strftime") else str(value or "")[:10]


def _select(posts: list[dict], total: int, days: int, per_author: int = PER_AUTHOR) -> list[dict]:
    """Round-robin across platforms over score-sorted lists, at most `per_author` posts per account and
    a per-day cap so a long window is not all from its busiest days; both caps are soft (see below)."""
    per_day = max(3, math.ceil(total * 2 / max(1, days)))
    queues: dict[str, list[dict]] = defaultdict(list)
    for post in posts:
        queues[post["platform"]].append(post)
    authors: dict[str, int] = defaultdict(int)
    day_count: dict[str, int] = defaultdict(int)
    chosen: list[dict] = []
    while len(chosen) < total and any(queues.values()):
        for platform in list(queues):
            queue = queues[platform]
            while queue:
                post = queue.pop(0)
                a = f"{platform}:{str(post.get('author') or '').casefold()}"
                d = _day(post)
                if authors[a] >= per_author or day_count[d] >= per_day:
                    continue
                authors[a] += 1
                day_count[d] += 1
                chosen.append(post)
                break
            if len(chosen) >= total:
                break
        queues = {k: v for k, v in queues.items() if v}
    # The caps only decide who gets in while slots are scarce: fill what is left by score, first within
    # the author cap (posts on the window's busiest days), then without it (prolific accounts).
    taken = {id(p) for p in chosen}
    for capped in (True, False):
        for post in posts:
            if len(chosen) >= total:
                return chosen
            a = f"{post['platform']}:{str(post.get('author') or '').casefold()}"
            if id(post) in taken or (capped and authors[a] >= per_author):
                continue
            authors[a] += 1
            taken.add(id(post))
            chosen.append(post)
    return chosen


def _window_days(start: str, end: str) -> int:
    try:
        return (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    except ValueError:
        return 1


# --- entry point ---------------------------------------------------------------------------------

def retrieve(keyword, start_date: str, end_date: str, handles: list[str], channels: list[str],
             total: int) -> tuple[list[dict], dict]:
    """(posts for the report, metrics). Posts are newest first and carry `relevance` (cross-encoder,
    or None), `literal` (contains a keyword phrase) and `duplicates` (near-copies folded into it)."""
    keywords, handle_set = svc.split_terms(keyword, handles)
    channels = [c.lower() for c in (channels or []) if c.lower() in svc.PLATFORM_MAP] or list(svc.SUPPORTED_PLATFORMS)
    start, end = svc._normalize_to_iso_date(start_date), svc._normalize_to_iso_date(end_date)
    days = _window_days(start, end) if start and end else 30
    topics = expand_topics(keywords) if keywords else []
    metrics: dict = {"keywords": keywords, "aliases": {t.keyword: t.aliases for t in topics}, "channels": channels}

    phrases = [p for t in topics for p in [t.keyword, *t.aliases]]
    per_day = max(5, math.ceil(SQL_CAP / max(1, days)))
    pool: dict[tuple[str, str], dict] = {}
    lanes_ok = 0
    sql_failed: list[str] = []

    def sql(channel):
        return channel, _sql_lane(channel, [] if handle_set else phrases, handle_set, start, end, per_day)

    with ThreadPoolExecutor(max_workers=SQL_WORKERS + 1) as ex:
        index_future = ex.submit(_index_lane, topics, channels, start, end) if topics and not handle_set else None
        sql_futures = [ex.submit(sql, ch) for ch in channels]
        for fut, ch in zip(sql_futures, channels):
            try:
                channel, rows = fut.result()
                lanes_ok += 1
            except Exception as exc:
                logger.warning("social summarizer Postgres lane failed for %s (%s)", ch, type(exc).__name__)
                sql_failed.append(ch)
                continue
            for post in rows:
                post.update(rrf=0.0, topics=set(range(len(topics))), lanes={"postgres"})
                pool[(channel, post["pk"])] = post
        if index_future is not None:
            try:
                index_posts, index_metrics = index_future.result()
                metrics.update(index_metrics)
                lanes_ok += 1
                for post in index_posts:
                    current = pool.get((post["platform"], post["pk"]))
                    if current is None:
                        pool[(post["platform"], post["pk"])] = post
                    else:
                        current["lanes"] |= post["lanes"]
                        current["rrf"] = post["rrf"]
            except Exception as exc:
                logger.warning("social summarizer index lane failed (%s)", type(exc).__name__)
                metrics["index_failed"] = True
    metrics["postgres_failed"] = sql_failed
    if lanes_ok == 0:
        raise RetrievalUnavailable("social media search is unavailable")

    candidates = [p for p in pool.values()
                  if (not start or _day(p) >= start) and (not end or _day(p) <= end)
                  and (str(p.get("content") or "").strip() or str(p.get("translation") or "").strip())]
    if handle_set:      # the index lane does not run with handles, but keep the check in one place
        candidates = svc._filter_relevant_posts(candidates, list(handle_set), [], "", "")
    for post in candidates:
        text = f"{svc._clean_content_for_matching(post['content'])}\n{post.get('translation') or ''}"
        post["literal"] = any(svc._matches_keyword_phrase(text, k) for k in keywords)
    metrics["candidates"] = len(candidates)

    if topics:
        # Literal matches first, then index rank, then newest -- only the first SCORE_POOL are scored.
        candidates.sort(key=lambda p: (not p["literal"], -p["rrf"], -(p["date"].timestamp() if hasattr(p["date"], "timestamp") else 0)))
        candidates = candidates[:SCORE_POOL]
        scored = _score(topics, candidates)
        metrics["scored"] = scored
        candidates.sort(key=lambda p: (p["relevance"] if p["relevance"] is not None else -1.0, p["literal"]), reverse=True)
        candidates = _dedupe(candidates)
        pool = [p for p in candidates
                if p["literal"] or (p["relevance"] is not None and p["relevance"] >= JUDGE_MIN_SIMILARITY)][:JUDGE_POOL]
        verdicts = _judge(topics, pool)
        floor = _min_similarity()
        kept = []
        for post, verdict in zip(pool, verdicts):
            if verdict is None:     # judge unavailable for this post: literal, or clearly similar
                verdict = post["literal"] or (post["relevance"] is not None and post["relevance"] >= floor)
            if verdict:
                kept.append(post)
        metrics["judged"] = sum(v is not None for v in verdicts)
        metrics["judge_rejected"] = sum(v is False for v in verdicts)
        metrics["low_relevance_dropped"] = len(candidates) - len(kept)
        candidates = kept
    else:
        for post in candidates:
            post["relevance"] = None
        candidates.sort(key=lambda p: _day(p), reverse=True)
        candidates = _dedupe(candidates)

    metrics["matched"] = len(candidates)
    chosen = _select(candidates, total, days, per_author=total if handle_set else PER_AUTHOR)
    chosen.sort(key=lambda p: (_day(p), str(p.get("date"))), reverse=True)
    metrics["selected"] = len(chosen)
    for post in chosen:
        post.pop("topics", None)
        post["lanes"] = sorted(post.get("lanes", ()))
    return chosen, metrics


__all__ = ["RetrievalUnavailable", "Topic", "expand_topics", "retrieve"]
