"""Tier-0 wave awareness: is the upstream writer rewriting documents right now? (OpenSearch aggregations only: kilobytes, no documents)

This gate is an EFFICIENCY and noise control, not a correctness mechanism: correctness comes from source-plane reconciliation,
immediate ineligibility on observation, build-time freshness and the 3-class QA. So it is conservative and can never authorize anything:
  * active wave, CONTENT BEING REWRITTEN -> the cycle is `deferred` (no failure, no halt, no watermark change);
  * active wave, RE-STAMP ONLY (the re-stamped documents carry the content we already labelled) -> proceed: waiting would only stall the
    pipeline, and content that changes later is caught by the freshness gates and reclassified. The measured share is always recorded;
  * quiet                          -> proceed (the other gates still apply);
  * deferred for a long time       -> ALERT and stay deferred. There is no timeout that resumes the cycle or bypasses a gate.
An explicit writer completion signal (TMC_REWRITE_SIGNAL: a Postgres row or control document with wave_id, started_at, finished_at,
n_docs, status) is an extra NECESSARY condition when configured; none exists today.
Population completeness (OpenSearch docs of a partition stamped since T0 vs the source row count) and anomaly alerts (a partition not seen
before, an ingest_version change) are ALERTS ONLY: they never block and never authorize.
"""

import json
from datetime import datetime, timedelta, timezone

from config.settings import get_logger

log = get_logger("rewrite_watch")

BUCKET = "5m"
BURST_THRESHOLD = 5000          # docs per 5-minute bucket; normal ingest is under about 400, waves 20,000-40,000
QUIET_BUCKETS = 3               # the last 3 buckets (15 min) must all be below the threshold
LOOKBACK_MIN = 60
ALERT_AFTER_HOURS = 6.0
# option B (re-stamp vs content rewrite). Reference points measured on production: the table-wide share of labels whose source content has
# changed is 1.2% (1,913 / 158,691); of the 409 trusted documents re-stamped in run 1499, 61 (15%) carried new content. A wave that rewrites
# MOST of what it touches (>= 50% of the sampled re-stamped, labelled documents differ from their labels) is a mass content rewrite: wait.
CONTENT_SAMPLE = 400
CONTENT_LOOKBACK_MIN = 20          # must cover the activity window (QUIET_BUCKETS x BUCKET = 15 min): a wave that ended 10-15 min ago is still 'active' and must be sampleable
CONTENT_DEFER_SHARE = 0.50
CONTENT_ALERT_SHARE = 0.10          # proceed, but raise an alert event: more content change than the 15% seen in run 1499 is unusual
MIN_LABELLED_SAMPLE = 30            # fewer labelled documents than this: mostly NEW documents (nothing to compare), so there is no rewrite to wait for


def histogram(client, index, now=None, lookback_min=LOOKBACK_MIN):
    """{(index, source_table): [(bucket_start_iso, doc_count), ...]} plus max(ingested_at)"""
    now = now or datetime.now(timezone.utc)
    body = {"size": 0, "query": {"range": {"ingested_at": {"gte": (now - timedelta(minutes=lookback_min)).isoformat(), "lte": now.isoformat()}}},
            "aggs": {"idx": {"terms": {"field": "_index", "size": 10}, "aggs": {
                "st": {"terms": {"field": "source_table", "size": 10}, "aggs": {
                    "h": {"date_histogram": {"field": "ingested_at", "fixed_interval": BUCKET}},
                    "mx": {"max": {"field": "ingested_at"}}}}}}}}
    r = client.search(index=index, body=body, request_timeout=60)
    out = {}
    for ib in r["aggregations"]["idx"]["buckets"]:
        for sb in ib["st"]["buckets"]:
            out[(ib["key"], sb["key"])] = dict(buckets=[(b["key_as_string"], b["doc_count"]) for b in sb["h"]["buckets"]],
                                               max_ingested_at=sb["mx"].get("value_as_string"))
    return out


def _bucket_start(t):
    return datetime.fromisoformat(str(t).replace("Z", "+00:00"))


def evaluate(hist, threshold=BURST_THRESHOLD, quiet=QUIET_BUCKETS, now=None):
    """-> dict(active, partitions_active, reason). A partition is active if a burst bucket (> threshold docs) STARTED within the last QUIET buckets
    (15 min) of the CLOCK. Without `now` (unit tests, offline analysis) it falls back to the last QUIET buckets of the response, which is only
    right when the response runs up to the present: date_histogram returns no bucket for an empty period, so after a wave has ended the response's
    'last buckets' are the wave's own and the gate would stay active until they leave the lookback window (up to 60 min). decide() always passes `now`."""
    active = {}
    for part, h in hist.items():
        if now is not None:
            cutoff = now - timedelta(minutes=5 * quiet)
            last = [c for t, c in h["buckets"] if _bucket_start(t) >= cutoff]
        else:
            last = [c for _, c in h["buckets"]][-quiet:]
        if any(c > threshold for c in last):
            active["/".join(part)] = max(last)
    return dict(active=bool(active), partitions_active=active,
                reason=("rewrite wave active: " + ", ".join(f"{k} ({v} docs/{BUCKET})" for k, v in active.items())) if active else "quiet")


def sample_content_change(conn, schema, client, index, partitions_active, now=None, n=CONTENT_SAMPLE, lookback_min=CONTENT_LOOKBACK_MIN):
    """random sample of documents re-stamped in the last LOOKBACK minutes in the active partitions, compared with the content hash of their labels.
    A document counts as CHANGED when it has labels and its current content hash equals none of them. -> dict(sampled, labelled, changed, share)"""
    now = now or datetime.now(timezone.utc)
    tables = sorted({k.split("/")[1] for k in partitions_active})
    body = {"size": n, "_source": ["source_table", "article_id", "content_hash"],
            "query": {"function_score": {"query": {"bool": {"filter": [{"terms": {"source_table": tables}},
                      {"range": {"ingested_at": {"gte": (now - timedelta(minutes=lookback_min)).isoformat(), "lte": now.isoformat()}}}]}},
                      "random_score": {}, "boost_mode": "replace"}}}
    hits = client.search(index=index, body=body, request_timeout=60)["hits"]["hits"]
    docs = {}
    for h in hits:
        d = h["_source"]
        if d.get("content_hash") and d.get("article_id") is not None:
            docs[(d["source_table"], int(d["article_id"]))] = d["content_hash"]
    if not docs:
        return dict(sampled=0, labelled=0, changed=0, share=None)
    keys = list(docs)
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass(%s) IS NOT NULL AS ok", (f"{schema}.v_article_label_all",))
        r = cur.fetchone()
        rel = f"{schema}.v_article_label_all" if (r["ok"] if isinstance(r, dict) else r[0]) else f"{schema}.article_label"
        cur.execute(f"""SELECT source_table, article_id, array_agg(DISTINCT content_hash) AS hashes FROM {rel}
                         WHERE (source_table, article_id) IN (SELECT * FROM unnest(%s::text[], %s::bigint[])) GROUP BY 1, 2""",
                    ([k[0] for k in keys], [k[1] for k in keys]))
        rows = cur.fetchall()
    conn.rollback()
    labelled = changed = 0
    for row in rows:
        st, aid, hs = (row["source_table"], row["article_id"], row["hashes"]) if isinstance(row, dict) else row
        labelled += 1
        changed += docs[(st, int(aid))] not in set(hs)
    return dict(sampled=len(docs), labelled=labelled, changed=changed, share=(changed / labelled) if labelled else None)


def population_completeness(client, index, partition, t0, source_rows):
    """alert-only: OpenSearch docs of PARTITION=(index, source_table) stamped since T0 versus the source row count"""
    idx, st = partition
    r = client.count(index=idx, body={"query": {"bool": {"filter": [{"term": {"source_table": st}}, {"range": {"ingested_at": {"gte": t0}}}]}}})
    n = r["count"]
    return dict(partition="/".join(partition), os_docs_since_t0=n, source_rows=source_rows, complete=n == source_rows, alert=n != source_rows)


def anomalies(hist, known_partitions, known_versions=None, versions_seen=None):
    out = []
    for part in hist:
        if known_partitions and part not in known_partitions and any(c > BURST_THRESHOLD for _, c in hist[part]["buckets"]):
            out.append(f"rewrite activity in a partition not seen before: {'/'.join(part)}")
    if known_versions is not None and versions_seen is not None and set(versions_seen) - set(known_versions):
        out.append(f"ingest_version changed: new {sorted(set(versions_seen) - set(known_versions))}")
    return out


def record(conn, schema, kind, detail):
    with conn.cursor() as cur:
        cur.execute(f"INSERT INTO {schema}.rewrite_gate_event (kind, detail) VALUES (%s, %s::jsonb)", (kind, json.dumps(detail, default=str)))
    conn.commit()


def deferred_since(conn, schema):
    """start of the current uninterrupted deferral (the first `defer` after the last `proceed`), or None"""
    with conn.cursor() as cur:
        cur.execute(f"""SELECT min(at) AS t FROM {schema}.rewrite_gate_event WHERE kind = 'defer'
                         AND at > coalesce((SELECT max(at) FROM {schema}.rewrite_gate_event WHERE kind = 'proceed'), '-infinity'::timestamptz)""")
        r = cur.fetchone()
    conn.rollback()
    return (r["t"] if isinstance(r, dict) else r[0]) if r else None


def explicit_signal_ok(signal):
    """signal: None (not configured) or a dict(status=..., finished_at=...). Only a COMPLETE signal passes; anything else blocks."""
    if signal is None:
        return True, "no explicit signal configured"
    if signal.get("status") == "complete" and signal.get("finished_at"):
        return True, "explicit signal: complete"
    return False, f"explicit signal says {signal.get('status')!r}"


def decide(conn, schema, client, index, signal=None, now=None, alert_after_hours=ALERT_AFTER_HOURS, threshold=BURST_THRESHOLD, content_check=True):
    """-> dict(proceed, reason, alert, deferred_since, content). NEVER proceeds because time passed.
    An active wave defers only when it is rewriting CONTENT (option B); a re-stamp-only wave proceeds and its measured share is recorded."""
    now = now or datetime.now(timezone.utc)
    ok, why_sig = explicit_signal_ok(signal)
    h = evaluate(histogram(client, index, now), threshold=threshold, now=now)
    content = None
    proceed, reason = ok and not h["active"], (why_sig if not ok else h["reason"])
    if ok and h["active"] and content_check:
        content = sample_content_change(conn, schema, client, index, h["partitions_active"], now)
        if content["sampled"] == 0:
            reason = f"{h['reason']}; could not sample the re-stamped documents, so the wave cannot be classified: staying deferred"
        elif content["labelled"] < MIN_LABELLED_SAMPLE:
            proceed, reason = True, f"{h['reason']}; only {content['labelled']} labelled documents in the sample (mostly new documents): no rewrite to wait for"
        elif content["share"] >= CONTENT_DEFER_SHARE:
            reason = f"{h['reason']}; CONTENT rewrite: {content['changed']}/{content['labelled']} sampled re-stamped documents differ from their labels"
        else:
            proceed = True
            reason = (f"{h['reason']}; re-stamp only: {content['changed']}/{content['labelled']} sampled re-stamped documents differ from their labels "
                      f"({content['share']:.1%} < {CONTENT_DEFER_SHARE:.0%})")
    if proceed:
        record(conn, schema, "proceed", dict(reason=reason, content=content))
        if content and content["labelled"] >= MIN_LABELLED_SAMPLE and content["share"] >= CONTENT_ALERT_SHARE:
            record(conn, schema, "alert", dict(reason=f"proceeding through a wave with an unusual share of changed content: {content['share']:.1%}", content=content))
        return dict(proceed=True, reason=reason, alert=False, deferred_since=None, content=content)
    record(conn, schema, "defer", dict(reason=reason, partitions=h["partitions_active"], content=content))
    since = deferred_since(conn, schema)
    alert = bool(since) and (now - since) >= timedelta(hours=alert_after_hours)
    if alert:
        record(conn, schema, "alert", dict(reason=f"deferred for more than {alert_after_hours} h: {reason}; remaining deferred (no timeout override)"))
        log.error("DEFERRED for more than %.1f h (%s); staying deferred", alert_after_hours, reason)
    return dict(proceed=False, reason=reason, alert=alert, deferred_since=since, content=content)
