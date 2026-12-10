"""OpenSearch `full-articles` reader: search_after over a stable sort, plus the intake filters of PIPELINE.md stage 1."""

from collections import Counter

from config.settings import MIN_CONTENT_CHARS

FIELDS = ["url", "title", "content", "article_id", "source_table", "published_at", "ingested_at", "content_hash",
          "embedding"]
# Newest first; ties broken on keyword fields so a page boundary never reorders or skips a doc.
SORT = [{"ingested_at": "desc"}, {"source_table": "asc"}, {"article_id": "asc"}]


def iter_before(client, index, before, page=500):
    """Yield _source dicts of docs with ingested_at < before (ISO timestamp), newest first."""
    body = {"size": page, "_source": FIELDS, "sort": SORT,
            "query": {"bool": {"filter": [{"range": {"ingested_at": {"lt": before}}}]}}}
    after = None
    while True:
        if after is not None:
            body["search_after"] = after
        hits = client.search(index=index, body=body, request_timeout=240)["hits"]["hits"]
        if not hits:
            return
        for h in hits:
            yield h["_source"]
        after = hits[-1]["sort"]


def select_population(docs, n, already=frozenset(), min_chars=MIN_CONTENT_CHARS):
    """First n docs that pass intake, in iteration order. Returns (population, counts).

    Intake: content >= min_chars after strip; first occurrence per content_hash; (source_table, article_id) not
    already classified by this model. Docs without a numeric article_id are rejected (the key is BIGINT).
    """
    out, seen_hash, seen_key, c = [], set(), set(), Counter()
    for d in docs:
        if len(out) == n:
            break
        c["scanned"] += 1
        if len((d.get("content") or "").strip()) < min_chars:
            c["dropped_short_content"] += 1
            continue
        try:
            key = (d["source_table"], int(d["article_id"]))
        except (KeyError, TypeError, ValueError):
            c["dropped_bad_key"] += 1
            continue
        if key in already:
            c["skipped_already_labelled"] += 1
            continue
        if key in seen_key:
            c["dropped_duplicate_key"] += 1
            continue
        h = d.get("content_hash")
        if h and h in seen_hash:
            c["dropped_duplicate_content_hash"] += 1
            continue
        if not d.get("url"):
            c["dropped_no_url"] += 1
            continue
        seen_key.add(key)
        if h:
            seen_hash.add(h)
        out.append(d)
    c["population"] = len(out)
    return out, dict(c)


def fetch_keys(client, index, keys, chunk=300, collapse_identical=False, collapse_latest=False):
    """Docs for an explicit list of (source_table, article_id), in that order. Each key must resolve to exactly one
    index doc; a missing or doubled key raises (an explicit population is never shrunk silently).

    collapse_identical=True (opt-in): a key held by several index docs (the same article indexed in two backing
    indices, e.g. after a re-ingest) is accepted when every copy has the same non-empty content_hash; the copy with
    the latest ingested_at is used. Copies that differ, and missing keys, still raise. fetch_keys.last_collapsed
    holds how many keys were collapsed by the last call.

    collapse_latest=True (opt-in, implies the above): copies whose content DIFFERS (the page was updated and re-ingested)
    are also resolved to the copy with the latest ingested_at, the current version of the article; they are counted in
    fetch_keys.last_collapsed_differing. Missing keys still raise."""
    got = {}
    fetch_keys.last_collapsed = 0
    fetch_keys.last_collapsed_differing = 0
    for i in range(0, len(keys), chunk):
        part = keys[i:i + chunk]
        by_table = {}
        for t, a in part:
            by_table.setdefault(t, []).append(str(a))
        for t, ids in by_table.items():
            hits = client.search(index=index, request_timeout=240, body={
                "size": 2 * len(ids), "_source": FIELDS,
                "query": {"bool": {"filter": [{"term": {"source_table": t}}, {"terms": {"article_id": ids}}]}}})
            for h in hits["hits"]["hits"]:
                got.setdefault((t, int(h["_source"]["article_id"])), []).append(h["_source"])
    if collapse_identical or collapse_latest:
        for k, docs in got.items():
            if len(docs) > 1:
                same = bool(docs[0].get("content_hash")) and len({d.get("content_hash") for d in docs}) == 1
                if same or collapse_latest:
                    got[k] = [max(docs, key=lambda d: d.get("ingested_at") or "")]
                    if same:
                        fetch_keys.last_collapsed += 1
                    else:
                        fetch_keys.last_collapsed_differing += 1
    bad = {k: len(got.get((k[0], int(k[1])), [])) for k in keys if len(got.get((k[0], int(k[1])), [])) != 1}
    if bad:
        raise RuntimeError(f"{len(bad)} keys do not resolve to exactly one index doc, e.g. {list(bad.items())[:5]}")
    return [got[(t, int(a))][0] for t, a in keys]
