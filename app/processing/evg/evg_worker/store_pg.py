"""Persistence: one tick -> upserts into evg_implementation_testing in a single transaction (the watermark moves with it).

Only the EVG connection (search_path pinned, foreign-schema SQL refused by db.assert_evg_sql) is used here.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd
from psycopg2.extras import Json, execute_values

import db
import continuation
import dedupe
import refdate
import tolls
import geo_fallback as GF

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _clean_headline(h: str | None, cap: int = 160) -> str | None:
    if not h:
        return h
    h = re.sub(r"^[\s\-#*•]+", "", str(h)).strip()
    h = re.sub(r"\s+", " ", h)
    return h[:cap]


def _nan(v):
    """NaN / NaT / None -> None; numpy scalars -> python scalars (psycopg2 cannot adapt NaT or numpy types)."""
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):       # lists/dicts: not scalars
        pass
    if isinstance(v, pd.Timestamp):
        return v.to_pydatetime()
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return None if np.isnan(v) else float(v)
    return v


def _loads(x, default):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return default
    return json.loads(x) if isinstance(x, str) else x


class Tx:
    """Thin wrapper: every statement passes the schema guard."""

    def __init__(self):
        self.conn = db.evg_conn()
        self.cur = self.conn.cursor()

    def ex(self, sql, args=None):
        db.assert_evg_sql(sql)
        self.cur.execute(sql, args)
        return self.cur

    def many(self, sql, rows, page=500):
        if rows:
            db.assert_evg_sql(sql)
            execute_values(self.cur, sql, rows, page_size=page)

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()


# ----------------------------------------------------------------------------------------------- runs / watermarks
def start_run(kind: str, t0, t1, params: dict) -> int:
    tx = Tx()
    r = tx.ex("insert into pipeline_run(kind, slice_from, slice_to, params) values (%s,%s,%s,%s) returning run_id", (kind, t0, t1, Json(params))).fetchone()[0]
    tx.commit(); tx.close()
    return r


def finish_run(run_id: int, status: str, counts: dict, error: str | None = None, changed_days=None, stage_rows=None):
    tx = Tx()
    tx.ex("update pipeline_run set status=%s, ended_at=now(), counts=%s, error=%s, changed_days=%s where run_id=%s",
          (status, Json(counts), error, Json(changed_days or []), run_id))
    for s in stage_rows or []:
        tx.ex("insert into stage_log(run_id, stage, secs, items_in, items_out, gemma_calls, gpu_peak_gb, note) values (%s,%s,%s,%s,%s,%s,%s,%s) "
              "on conflict (run_id, stage) do update set secs=excluded.secs, items_in=excluded.items_in, items_out=excluded.items_out, "
              "gemma_calls=excluded.gemma_calls, gpu_peak_gb=excluded.gpu_peak_gb, note=excluded.note", s)
    tx.commit(); tx.close()


def get_watermark(lane: str):
    tx = Tx()
    r = tx.ex("select last_ingested_at from ingest_watermark where lane=%s", (lane,)).fetchone()
    tx.close()
    return r[0] if r else None


def existing_article_ids(t0, t1, overlap_min: int = 15) -> tuple[frozenset, frozenset]:
    """ids and urls already stored for arrivals near the slice (idempotent re-processing)."""
    tx = Tx()
    rows = tx.ex("select article_id, url from articles where ingested_at >= %s and ingested_at < %s",
                 (t0 - dt.timedelta(minutes=overlap_min), t1)).fetchall()
    tx.close()
    return frozenset(r[0] for r in rows), frozenset(r[1] for r in rows if r[1])


def known_urls(keys: list[str]) -> dict[str, str]:
    """url_key -> article_id of the kept (not dropped) article already stored for each page address."""
    keys = sorted({k for k in keys if k})
    if not keys:
        return {}
    tx = Tx()
    out: dict[str, str] = {}
    for i in range(0, len(keys), 2000):
        for k, aid in tx.ex("select url_key, min(article_id) from articles where url_key = any(%s) and status <> 'dropped' group by 1", (keys[i:i + 2000],)).fetchall():
            out[k] = aid
    tx.close()
    return out


def known_texts(hashes: list[str]) -> dict[str, list[tuple[str, str, str]]]:
    """text_hash -> [(outlet, headline key, item_uid)] of the items already stored with that passage text, earliest arrival first."""
    hashes = sorted({h for h in hashes if h})
    if not hashes:
        return {}
    tx = Tx()
    out: dict[str, list] = {}
    for i in range(0, len(hashes), 2000):
        rows = tx.ex("select i.text_hash, a.url_key, a.title_key, i.item_uid from items i join articles a on a.article_id = i.article_id "
                     "where i.text_hash = any(%s) order by a.ingested_at, i.item_uid", (hashes[i:i + 2000],)).fetchall()
        for h, uk, tk, uid in rows:
            out.setdefault(h, []).append((dedupe.host_key(uk), tk or "", uid))
    tx.close()
    return out


# ----------------------------------------------------------------------------------------------- tick persistence
def persist_tick(*, run_id: int, lanes_in_slice, slice_to, A: pd.DataFrame, D: pd.DataFrame, X_new: pd.DataFrame, E_new: np.ndarray,
                 W: pd.DataFrame, events: pd.DataFrame, severity: pd.DataFrame, stories: pd.DataFrame, story_events: pd.DataFrame,
                 metrics_daily: pd.DataFrame | None, top_movers: pd.DataFrame | None, hourly: pd.DataFrame | None, counts: dict, links=None, event_vecs=None) -> dict:
    """Write everything in one transaction. Returns summary counts (events upserted / retired / remapped)."""
    tx = Tx()
    try:
        _articles(tx, run_id, A, D, X_new)
        _items(tx, run_id, X_new, E_new, A)
        summary = _events(tx, run_id, W, events, severity, slice_to=slice_to, links=links, vecs=event_vecs)
        mark_stray(tx)
        mark_killed_total(tx, W, events)
        mark_past(tx, W, events)
        mark_event_dates(tx, W, events)
        _stories(tx, run_id, stories, story_events)
        _metrics(tx, run_id, metrics_daily, top_movers, hourly)
        for lane in lanes_in_slice:        # watermark advances in the same transaction as the data
            tx.ex("insert into ingest_watermark(lane, last_ingested_at, updated_at) values (%s,%s,now()) "
                  "on conflict (lane) do update set last_ingested_at=excluded.last_ingested_at, updated_at=now()", (lane, slice_to))
        tx.commit()
        return summary
    except Exception:
        tx.rollback()
        raise
    finally:
        tx.close()


def mark_stray(tx: "Tx") -> int:
    """An open event whose items all carry a passage shared by unrelated pages is not a story about anything: flag it (the UI leaves it out)."""
    tx.ex("update events e set stray = (exists (select 1 from event_members m where m.event_id = e.event_id) and not exists "
          "(select 1 from event_members m join items i using (item_uid) where m.event_id = e.event_id and i.shared_passage = 0)) where e.status = 'open'")
    return tx.ex("select count(*) from events where status='open' and stray").fetchone()[0]


def mark_killed_total(tx: "Tx", W: pd.DataFrame, events: pd.DataFrame) -> int:
    """Flag the events whose death figure the article gives as a running total (tolls.is_total), so the UI can say '(total)'."""
    if not len(events) or not len(W):
        return 0
    by_uid = W.set_index("item_uid")
    rows = []
    for r in events.itertuples():
        killed = (_loads(r.casualties, {}) or {}).get("killed")
        if not killed:
            rows.append((r.event_id, False))
            continue
        texts = []
        for u in _loads(r.member_item_uids, []):
            if u in by_uid.index:
                w = by_uid.loc[u]
                texts.append(f"{w.get('headline') or ''}. {w.get('event_summary') or ''} {str(w.get('text') or '')[:2500]}")
        rows.append((r.event_id, tolls.is_total(killed, texts)))
    tx.many("update events e set killed_total = v.f from (values %s) as v(eid, f) where e.event_id = v.eid", rows, page=1000)
    return sum(1 for _, f in rows if f)


def mark_past(tx: "Tx", W: pd.DataFrame, events: pd.DataFrame) -> int:
    """Set each event's referred date and whether it is a past event (refdate.event_ref): the UI labels it and keeps it out of the current views."""
    if not len(events) or not len(W):
        return 0
    by_uid = {}
    for u, f, p, t, h in zip(W.item_uid, W.frame, W.published_date, W.text, W.headline):
        try:
            by_uid[u] = (_loads(f, None), dt.date.fromisoformat(str(p)[:10]), str(t or '')[:3000], str(h or ''))
        except ValueError:
            continue
    rows = []
    for r in events.itertuples():
        items = [by_uid[u] for u in _loads(r.member_item_uids, []) if u in by_uid]
        ref, past = refdate.event_ref(items)
        rows.append((r.event_id, ref, past))
    tx.many("update events e set ref_date = v.d::date, past = v.p from (values %s) as v(eid, d, p) where e.event_id = v.eid", [(e, d.isoformat() if d else None, p) for e, d, p in rows], page=1000)
    return sum(1 for _, _, p in rows if p)


def mark_event_dates(tx: "Tx", W: pd.DataFrame, events: pd.DataFrame) -> int:
    """Event date priority: set each item's and each event's date (refdate.item_event_date / event_date). Items outside the working set keep what they had."""
    if not len(events) or not len(W):
        return 0
    by_uid = {}
    for u, f, p, t, h in zip(W.item_uid, W.frame, W.published_date, W.text, W.headline):
        try:
            by_uid[u] = (_loads(f, None), dt.date.fromisoformat(str(p)[:10]), str(t or "")[:3000], str(h or ""))
        except ValueError:
            continue
    item_rows, ev_rows = {}, []
    for r in events.itertuples():
        its = [(u, by_uid[u]) for u in _loads(r.member_item_uids, []) if u in by_uid]
        if not its:
            continue
        for u, it in its:
            d, b = refdate.item_event_date(*it)
            item_rows[u] = (u, d.isoformat(), b)
        d, b = refdate.event_date([it for _, it in its])
        ev_rows.append((r.event_id, d.isoformat(), b))
    tx.many("update items i set event_date = v.d::date, event_date_basis = v.b from (values %s) as v(uid, d, b) where i.item_uid = v.uid", list(item_rows.values()), page=1000)
    tx.many("update events e set event_date = v.d::date, event_date_basis = v.b from (values %s) as v(eid, d, b) where e.event_id = v.eid", ev_rows, page=1000)
    return sum(1 for _, _, b in ev_rows if b == "text")


def bump_shared(counts: dict[str, int]) -> None:
    """Items already stored whose passage turned up again on unrelated pages: remember it (item_uid -> number of new copies)."""
    if not counts:
        return
    tx = Tx()
    tx.many("update items i set shared_passage = i.shared_passage + v.n from (values %s) as v(uid, n) where i.item_uid = v.uid",
            [(u, int(n)) for u, n in counts.items()])
    tx.commit()
    tx.close()


def _articles(tx: Tx, run_id, A, D, X_new):
    rows = []
    for r in A.itertuples():
        rows.append((r.article_id, r.lane, r.source_table, r.url, r.source, r.title, _nan(r.published_at), r.event_time.to_pydatetime(), r.time_basis,
                     _nan(r.ingested_at), r.language, None if pd.isna(r.globaleventid) else int(r.globaleventid),
                     "processed", None, False, run_id, dedupe.url_key(r.url, r.lane), dedupe.title_key(r.title), None))
    for r in D.itertuples():
        rows.append((r.article_id, r.lane, r.article_id.split(":")[0].replace("raw.", ""), r.url, None, None, None, None, None, _nan(r.ingested_at), None,
                     None, "dropped", r.drop_reason, r.drop_reason == "outside_window", run_id, dedupe.url_key(r.url, r.lane), None, _nan(getattr(r, "dup_of", None))))
    tx.many("""insert into articles(article_id, lane, source_table, url, source, title, published_at, event_time, time_basis, ingested_at, language,
               globaleventid, status, drop_reason, late, run_id, url_key, title_key, dup_of) values %s
               on conflict (article_id) do update set status=excluded.status, drop_reason=excluded.drop_reason, event_time=coalesce(excluded.event_time, articles.event_time),
               time_basis=coalesce(excluded.time_basis, articles.time_basis), run_id=excluded.run_id, url_key=excluded.url_key,
               title_key=coalesce(excluded.title_key, articles.title_key), dup_of=excluded.dup_of""", rows)


def _items(tx: Tx, run_id, X, E, A):
    if not len(X):
        return
    lane = A.set_index("article_id")
    rows, emb, actors = [], [], []
    for r in X.itertuples():
        a = lane.loc[r.article_id]
        fr = _loads(r.frame, None)
        rows.append((r.item_uid, r.article_id, a.lane, a.event_time.to_pydatetime(), a.time_basis, _clean_headline(r.headline), (r.event_summary or "")[:600],
                     r.primary_domain, r.topic_id, r.category_id, _nan(r.subtopic_id), r.zone, _nan(r.seg_conf), bool(r.is_event),
                     Json(fr) if fr else None, Json(_loads(r.entities, [])), None, run_id, r.text[:20000], Json(_loads(r.domains, [])), dedupe.text_hash(r.text),
                     int(getattr(r, "shared_passage", 0) or 0)))
        emb.append((r.item_uid, E[int(r.emb_row)].astype(np.float16).tobytes()))
        for role in ("initiators", "targets"):
            for ac in (fr or {}).get(role, []) or []:
                if ac.get("name"):
                    actors.append((r.item_uid, "initiator" if role == "initiators" else "target", ac["name"][:300], ac.get("canonical_id"), ac.get("actor_type"),
                                   ac.get("country"), _nan(ac.get("score"))))
    tx.many("""insert into items(item_uid, article_id, lane, event_time, time_basis, headline, summary, primary_domain, topic_id, category_id, subtopic_id, zone,
               seg_conf, is_event, frame, entities, event_id, run_id, text, domains, text_hash, shared_passage) values %s
               on conflict (item_uid) do update set zone=excluded.zone, primary_domain=excluded.primary_domain, frame=excluded.frame, run_id=excluded.run_id,
               text_hash=excluded.text_hash, shared_passage=greatest(items.shared_passage, excluded.shared_passage)""", rows, page=100)
    tx.many("insert into item_embedding(item_uid, vec) values %s on conflict (item_uid) do nothing", emb, page=100)
    dedup = {(a[0], a[1], a[2]): a for a in actors}
    tx.many("""insert into item_actors(item_uid, role, name, canonical_id, actor_type, country, conf) values %s
               on conflict (item_uid, role, name) do nothing""", list(dedup.values()))


def _time_conf(share_fallback: float) -> str:
    return "good" if share_fallback < 0.2 else ("mixed" if share_fallback < 0.6 else "low")


def _events(tx: Tx, run_id, W: pd.DataFrame, events: pd.DataFrame, severity: pd.DataFrame, slice_to=None, links=None, vecs=None) -> dict:
    meta = W.set_index("item_uid")[["lane", "event_time", "time_basis", "article_id", "source"]]
    sev = severity[severity.is_primary].set_index("event_id") if len(severity) else pd.DataFrame()
    now_ids = set(events.event_id)
    ev_rows, mem_rows, loc_rows, tl_rows = [], [], [], []
    item_event = []
    for r in events.itertuples():
        members = [u for u in _loads(r.member_item_uids, []) if u in meta.index]
        if not members:
            continue
        m = meta.loc[members]
        times = pd.to_datetime(m.event_time, utc=True, format="ISO8601")
        lane_mix = m.lane.value_counts().to_dict()
        fb = float((m.time_basis == "ingest_fallback").mean())
        locs = _loads(r.locations, [])
        loc = GF.resolve_event_location(locs)
        cas = _loads(r.casualties, {}) or {}
        s = sev.loc[r.event_id] if r.event_id in getattr(sev, "index", []) else None
        n_src = int(r.n_unique_sources or m.source.nunique())
        ev_rows.append((r.event_id, times.min().to_pydatetime(), times.max().to_pydatetime(), _clean_headline(r.headline), (r.summary or "")[:600], r.primary_domain,
                        r.topic_id, r.category_id, int(len(members)), int(m.article_id.nunique()), n_src, Json(lane_mix), _time_conf(fb),
                        loc["lat"], loc["lon"], loc["loc_level"], loc["loc_name"], loc["country"], loc["admin1"],
                        loc.get("s2_l4"), loc.get("s2_l6"), loc.get("s2_l8"), loc.get("s2_l10"),
                        Json(_loads(r.initiators, [])), Json(_loads(r.targets, [])), _nan(cas.get("killed")), _nan(cas.get("injured")),
                        None if s is None else _nan(s.S), None if s is None else str(int(s.level)), None if s is None else _nan(s.A), None if s is None else _nan(s.P),
                        None if s is None else Json(_loads(s.factors, {})), "open", run_id))
        for u in members:
            mem_rows.append((r.event_id, u)); item_event.append((r.event_id, u))
        for k, l in enumerate(locs[:3]):
            lat, lon, by = l.get("lat"), l.get("lon"), "gazetteer"
            if lat is None:
                one = GF.resolve_event_location([l]); lat, lon, by = one["lat"], one["lon"], one["resolved_by"]
            loc_rows.append((r.event_id, k + 1, l.get("name"), l.get("level"), l.get("country"), l.get("admin1") or None, lat, lon, by))
        tl_rows.append((r.event_id, run_id, len(members), n_src, None if s is None else _nan(s.S)))

    # upsert events (guard: children first deleted for events being rewritten so membership reflects this run)
    ids = [e[0] for e in ev_rows]
    old = {r[0]: r for r in tx.ex("select event_id, headline, killed, injured, initiators, targets from events where event_id = any(%s)", (ids,)).fetchall()} if ids else {}
    tx.many("""insert into events(event_id, first_seen, last_seen, headline, summary, primary_domain, topic_id, category_id, n_items, n_articles, n_sources,
               lane_mix, time_conf, lat, lon, loc_level, loc_name, country, admin1, s2_l4, s2_l6, s2_l8, s2_l10, initiators, targets, killed, injured,
               sev_s, sev_level, sev_a, sev_p, sev_factors, status, run_id) values %s
               on conflict (event_id) do update set first_seen=excluded.first_seen, last_seen=excluded.last_seen, headline=excluded.headline,
               summary=excluded.summary, primary_domain=excluded.primary_domain, topic_id=excluded.topic_id, category_id=excluded.category_id,
               n_items=excluded.n_items, n_articles=excluded.n_articles, n_sources=excluded.n_sources, lane_mix=excluded.lane_mix, time_conf=excluded.time_conf,
               lat=excluded.lat, lon=excluded.lon, loc_level=excluded.loc_level, loc_name=excluded.loc_name, country=excluded.country, admin1=excluded.admin1,
               s2_l4=excluded.s2_l4, s2_l6=excluded.s2_l6, s2_l8=excluded.s2_l8, s2_l10=excluded.s2_l10, initiators=excluded.initiators, targets=excluded.targets,
               killed=excluded.killed, injured=excluded.injured, sev_s=excluded.sev_s, sev_level=excluded.sev_level, sev_a=excluded.sev_a, sev_p=excluded.sev_p,
               sev_factors=excluded.sev_factors, status='open', run_id=excluded.run_id,
               updated_at = case when events.n_items is distinct from excluded.n_items or events.n_sources is distinct from excluded.n_sources
                                      or events.sev_s is distinct from excluded.sev_s then now() else events.updated_at end""", ev_rows, page=100)
    if ids:
        # only the members that are in the window now are rewritten: the older members of a long-running event stay (it must not shrink as its first articles age out)
        tx.ex("delete from event_members where event_id = any(%s) and item_uid = any(%s)", (ids, sorted({u for _, u in mem_rows})))
        tx.ex("delete from event_locations where event_id = any(%s)", (ids,))
    tx.many("insert into event_members(event_id, item_uid) values %s on conflict do nothing", mem_rows, page=1000)
    tx.many("insert into event_locations(event_id, rank, name, level, country, admin1, lat, lon, resolved_by) values %s on conflict do nothing", loc_rows)
    tx.many("insert into event_timeline(event_id, run_id, n_items, n_sources, sev_s) values %s on conflict do nothing", tl_rows)
    tx.many("update items as i set event_id = v.eid from (values %s) as v(eid, uid) where i.item_uid = v.uid", item_event, page=1000)
    long_ids = _long_running(tx, run_id, ids, {e[0]: e[8] for e in ev_rows}, old)
    _record_links(tx, run_id, links)
    _centroids(tx, ids, {e[0]: e[8] for e in ev_rows}, events, vecs, long_ids)

    # events of the window that disappeared: merged / split / retired, with the remap recorded
    clock = slice_to.replace(tzinfo=dt.timezone.utc) if slice_to is not None and getattr(slice_to, "tzinfo", None) is None else slice_to       # the slice's own clock, not today's: a historical backfill must work
    seen = tx.ex("select event_id from events where status='open' and last_seen >= coalesce(%s::timestamptz, now()) - interval '8 days'", (clock,)).fetchall() if now_ids else []
    gone = [o[0] for o in seen if o[0] not in now_ids]            # an empty slice (no grouping this run) retires nothing
    remaps = 0
    for g in gone:
        mem = [r[0] for r in tx.ex("select item_uid from items where event_id is not null and item_uid in (select item_uid from event_members where event_id=%s)", (g,)).fetchall()]
        # event_members of the vanished event were not rewritten; find where its items live now
        tgt = tx.ex("select event_id, count(*) from event_members where item_uid in (select item_uid from event_members where event_id=%s) and event_id<>%s group by 1 order by 2 desc",
                    (g, g)).fetchall()
        if tgt:
            reason = "merge" if len(tgt) == 1 else "split"
            for t, _n in tgt[:3]:
                tx.ex("insert into event_id_remap(old_id, new_id, run_id, reason) values (%s,%s,%s,%s) on conflict do nothing", (g, t, run_id, reason)); remaps += 1
            tx.ex("update events set status='merged', run_id=%s where event_id=%s", (run_id, g))
        else:
            tx.ex("update events set status='retired', run_id=%s where event_id=%s", (run_id, g))
    return {"events_upserted": len(ev_rows), "events_gone": len(gone), "remaps": remaps, "long_running": len(long_ids), "links": len(links or [])}


def _long_running(tx: Tx, run_id, ids, n_window: dict, old: dict) -> list[str]:
    """Events that have members outside the window (they ran longer than it, or were continued): their counts, span and sources come from ALL stored members, the headline
    and the larger casualty figures of the earlier life are kept, and the actors are merged. Returns their ids."""
    if not ids:
        return []
    tot = dict(tx.ex("select event_id, count(*) from event_members where event_id = any(%s) group by 1", (ids,)).fetchall())
    long_ids = [e for e in ids if e in old and tot.get(e, 0) > n_window.get(e, 0)]
    if not long_ids:
        return []
    tx.ex("""update events e set n_items = x.n, n_articles = x.a, first_seen = x.f, last_seen = x.l, n_sources = greatest(1, x.s)
             from (select m.event_id, count(*) n, count(distinct i.article_id) a, min(i.event_time) f, max(i.event_time) l, count(distinct coalesce(i.text_hash, i.item_uid)) s
                   from event_members m join items i using (item_uid) where m.event_id = any(%s) group by 1) x where e.event_id = x.event_id""", (long_ids,))
    for eid in long_ids:
        _id, headline, killed, injured, ini, tgt = old[eid]
        tx.ex("""update events set headline = coalesce(%s, headline),
                 killed = case when killed is null and %s::int is null then null else greatest(coalesce(killed, 0), coalesce(%s::int, 0)) end,
                 injured = case when injured is null and %s::int is null then null else greatest(coalesce(injured, 0), coalesce(%s::int, 0)) end,
                 initiators = %s, targets = %s where event_id = %s""",
              (headline, killed, killed, injured, injured, Json(_max_counts(ini, tx_cur_value(tx, eid, "initiators"))), Json(_max_counts(tgt, tx_cur_value(tx, eid, "targets"))), eid))
    tx.ex("update event_timeline t set n_items = e.n_items, n_sources = e.n_sources from events e where e.event_id = t.event_id and t.run_id = %s and t.event_id = any(%s)", (run_id, long_ids))
    return long_ids


def _max_counts(a, b, top=5) -> list:
    """Two top-actor lists into one, the larger count per id (the window's members are in both, so adding would count them twice)."""
    best: dict = {}
    for lst in (_loads(a, []), _loads(b, [])):
        for x in lst or []:
            if isinstance(x, dict) and x.get("id") is not None and x.get("count", 1) >= best.get(x["id"], {}).get("count", 0):
                best[x["id"]] = dict(x)
    return sorted(best.values(), key=lambda x: -x.get("count", 0))[:top]


def tx_cur_value(tx: Tx, eid: str, col: str):
    r = tx.ex(f"select {col} from events where event_id = %s", (eid,)).fetchone()
    return r[0] if r else []


def _record_links(tx: Tx, run_id, links) -> None:
    """The audit trail of each continuation: which window event was folded into which older event, and how sure the score was."""
    for L in links or []:
        tx.ex("insert into event_alias(window_id, event_id, run_id, score, kind) values (%s,%s,%s,%s,%s) on conflict (window_id) do update set event_id=excluded.event_id, "
              "run_id=excluded.run_id, score=excluded.score, kind=excluded.kind, linked_at=now()", (L["n_id"], L["root_id"], run_id, L.get("score"), L.get("kind")))
        tx.ex("insert into event_id_remap(old_id, new_id, run_id, reason) values (%s,%s,%s,'continuation') on conflict do nothing", (L["n_id"], L["root_id"], run_id))


def _centroids(tx: Tx, ids, n_window: dict, events: pd.DataFrame, vecs, long_ids) -> None:
    """Store each event's headline+summary centroid (what a returning article is compared with). A long-running event's centroid blends its earlier members' centroid with the
    window's, weighted by how many members each stands for."""
    if vecs is None or not len(events) or len(vecs) != len(events) or not ids:
        return
    by = {eid: np.asarray(vecs[i], dtype=np.float32) for i, eid in enumerate(events.event_id) if eid in n_window}
    oldc = {r[0]: (np.frombuffer(bytes(r[1]), dtype=np.float16).astype(np.float32), r[2]) for r in tx.ex("select event_id, vec, n from event_centroid where event_id = any(%s)", (list(by),)).fetchall()}
    tot = dict(tx.ex("select event_id, count(*) from event_members where event_id = any(%s) group by 1", (list(by),)).fetchall()) if long_ids else {}
    rows = []
    for eid, v in by.items():
        n = n_window[eid]
        if eid in long_ids and eid in oldc:
            outside = max(1, tot.get(eid, n) - n)
            v = continuation._unit(oldc[eid][0] * outside + v * n)
            n = tot.get(eid, n)
        rows.append((eid, v.astype(np.float16).tobytes(), int(n)))
    tx.many("insert into event_centroid(event_id, vec, n) values %s on conflict (event_id) do update set vec=excluded.vec, n=excluded.n, updated_at=now()", rows, page=200)


def _stories(tx: Tx, run_id, S: pd.DataFrame, SE: pd.DataFrame):
    if not len(S):
        return
    S = S.drop_duplicates("story_id", keep="first")             # fix_duplicate_story_ids renames repeats first; this only guards the upsert
    rows = []
    for r in S.itertuples():
        rows.append((r.story_id, _nan(getattr(r, "title", None)), (_nan(getattr(r, "summary", None)) or "")[:600], r.primary_domain, _nan(getattr(r, "phase", None)),
                     pd.to_datetime(r.first_date).date(), pd.to_datetime(r.last_date).date(), int(r.n_events), int(r.n_items), int(r.n_unique_sources),
                     _nan(getattr(r, "mean_link", None)), Json(_loads(getattr(r, "top_actors", None), [])), run_id))
    tx.many("""insert into stories(story_id, title, summary, primary_domain, phase, first_date, last_date, n_events, n_items, n_sources, mean_link, top_actors, run_id)
               values %s on conflict (story_id) do update set title=excluded.title, summary=excluded.summary, phase=excluded.phase, first_date=excluded.first_date,
               last_date=excluded.last_date, n_events=excluded.n_events, n_items=excluded.n_items, n_sources=excluded.n_sources, mean_link=excluded.mean_link,
               top_actors=excluded.top_actors, run_id=excluded.run_id, updated_at=now()""", rows)
    sid = [r[0] for r in rows]
    tx.ex("delete from story_events where story_id = any(%s)", (sid,))
    valid = {r[0] for r in tx.ex("select event_id from events").fetchall()}
    mine = [(r.story_id, r.event_id, _nan(getattr(r, "link_to_story", None))) for r in SE.itertuples() if r.event_id in valid]
    tx.many("insert into story_events(story_id, event_id, link) values %s on conflict do nothing", mine)
    # An event belongs to ONE storyline, the one of the latest build: a storyline whose id changed or whose events moved to another one must not keep them too. The older storyline
    # is recounted, and removed once it has fewer than two events.
    moved = tx.ex("delete from story_events where event_id = any(%s) and story_id <> all(%s) returning story_id", (sorted({m[1] for m in mine}), sid)).fetchall() if mine else []
    touched = sorted({r[0] for r in moved})
    if touched:
        tx.ex("update stories s set n_events = c.n, n_items = c.i from (select se.story_id, count(*) n, coalesce(sum(e.n_items), 0) i from story_events se join events e using (event_id) "
              "where se.story_id = any(%s) group by 1) c where s.story_id = c.story_id", (touched,))
        thin = [r[0] for r in tx.ex("select s.story_id from stories s where s.story_id = any(%s) and (select count(*) from story_events se where se.story_id = s.story_id) < 2", (touched,)).fetchall()]
        if thin:
            tx.ex("delete from story_events where story_id = any(%s)", (thin,))
            tx.ex("delete from stories where story_id = any(%s)", (thin,))


def _metrics(tx: Tx, run_id, md: pd.DataFrame | None, tm: pd.DataFrame | None, hourly: pd.DataFrame | None):
    today = dt.datetime.now(IST).date()
    if md is not None and len(md):
        rows = []
        for r in md.itertuples():
            d = pd.to_datetime(r.date).date()
            rows.append((r.entity_kind, str(r.entity_id), d, _nan(r.items), _nan(r.unique_sources), _nan(r.velocity), _nan(r.acceleration), _nan(r.burst_z),
                         _nan(getattr(r, "burst_state", None)), _nan(getattr(r, "severity", None)), _nan(getattr(r, "killed_daily", None)),
                         bool(r.insufficient_history), d >= today, run_id))
        tx.many("""insert into metrics_daily(entity_kind, entity_id, day, items, unique_sources, velocity, acceleration, burst_z, burst_state, severity, killed_daily,
                   insufficient_history, partial_day, run_id) values %s on conflict (entity_kind, entity_id, day) do update set items=excluded.items,
                   unique_sources=excluded.unique_sources, velocity=excluded.velocity, acceleration=excluded.acceleration, burst_z=excluded.burst_z,
                   burst_state=excluded.burst_state, severity=excluded.severity, killed_daily=excluded.killed_daily,
                   insufficient_history=excluded.insufficient_history, partial_day=excluded.partial_day, run_id=excluded.run_id""", rows, page=1000)
    if tm is not None and len(tm):
        rows = [(run_id, r.entity_kind, str(r.entity_id), r.metric, int(r.rank), _nan(r.label), _nan(r.value),
                 Json({k: _nan(getattr(r, k, None)) for k in ("velocity", "acceleration", "items_last_day", "total_items", "burst_z", "insufficient_history", "severity_ewma", "dates", "series_items", "series_severity")}))
                for r in tm.itertuples()]
        tx.many("insert into top_movers(run_id, entity_kind, entity_id, metric, rank, label, value, payload) values %s on conflict do nothing", rows)
    if hourly is not None and len(hourly):
        rows = [(r.entity_kind, str(r.entity_id), r.bucket.to_pydatetime(), r.lane, int(r.items), int(r.sources), _nan(r.velocity), _nan(r.acceleration), _nan(r.burst_z), run_id)
                for r in hourly.itertuples()]
        tx.many("""insert into metrics_hourly(entity_kind, entity_id, bucket, lane, items, sources, velocity, acceleration, burst_z, run_id) values %s
                   on conflict (entity_kind, entity_id, bucket, lane) do update set items=excluded.items, sources=excluded.sources, velocity=excluded.velocity,
                   acceleration=excluded.acceleration, burst_z=excluded.burst_z, run_id=excluded.run_id""", rows, page=1000)


def hourly_metrics(W: pd.DataFrame) -> pd.DataFrame:
    """Hourly counts with velocity (diff of count), acceleration (diff of velocity) and a trailing-24h z-score.
    Kinds: global (all lanes + per lane) and domain. SATP is excluded from the 'all' series: its records carry a date, not a time."""
    I = W[(W.zone == "in_scope")].copy()
    if not len(I):
        return pd.DataFrame(columns=["entity_kind", "entity_id", "bucket", "lane", "items", "sources", "velocity", "acceleration", "burst_z"])
    I["bucket"] = pd.to_datetime(I.event_time, utc=True, format="ISO8601").dt.floor("h")
    out = []

    def series(df, kind, eid, lane):
        g = df.groupby("bucket").agg(items=("item_uid", "size"), sources=("source", "nunique"))
        if not len(g):
            return
        full = pd.date_range(g.index.min(), g.index.max(), freq="h", tz="UTC")
        g = g.reindex(full, fill_value=0)
        v = g["items"].diff()
        a = v.diff()
        mu, sd = g["items"].rolling(24, min_periods=6).mean().shift(1), g["items"].rolling(24, min_periods=6).std().shift(1)
        z = (g["items"] - mu) / sd.replace(0, np.nan)
        for t, row in g.iterrows():
            out.append((kind, eid, t, lane, int(row["items"]), int(row["sources"]), v[t], a[t], z[t]))

    timed = I[I.lane != "satp"]
    series(timed, "global", "all", "all")
    for lane in ("gdelt", "trusted"):
        series(timed[timed.lane == lane], "global", "all", lane)
    for d, g in timed.groupby("primary_domain"):
        series(g, "domain", d, "all")
    return pd.DataFrame(out, columns=["entity_kind", "entity_id", "bucket", "lane", "items", "sources", "velocity", "acceleration", "burst_z"])
