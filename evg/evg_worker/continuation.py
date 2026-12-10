"""Event continuation: an event that comes back after a gap keeps its identity.

TME groups on a 7-day working window and attaches a new article to an event only if it falls within about a day of the event's articles, so a story that
returns two days, two weeks or two months later starts a NEW event. This module decides, from the event level, which new event is really the continuation of
an older one (still in the window or long gone), and folds it into that older event.

A new event N continues an older event A when ALL of these hold:
  * their headline+summary centroids are close (cosine >= COS_MIN),
  * they share a domain,
  * they share an actor (Jaccard > 0 on canonical ids; country actors do not count) OR are in the same country (and the same state when both have one),
  * N starts at most one day before A ends and at most MAX_GAP_DAYS after it,
and the score (centroid closeness, actors, place, domain, decayed by the gap with the domain's horizon, the same horizons as story/link.py) is at least SCORE_MIN.
New events are taken oldest first against the older events AND against the groups the earlier new events have formed, so a chain of three comebacks becomes one event.

Deliberately conservative (precision over recall), uncalibrated (no labels): a threshold, not an accuracy figure. Pure functions: no database, no files.
"""
from __future__ import annotations

import datetime as dt
import json
import math

import numpy as np

COS_MIN = 0.85
SCORE_MIN = 0.55
MAX_GAP_DAYS = 90
TAU = {"D01": 7, "D09": 7, "D02": 14, "D03": 30, "D06": 30}          # days; the other domains 14 (story/link.py)


def tau_of(domain) -> int:
    return TAU.get(domain, 14)


def _loads(x, default):
    if isinstance(x, (list, dict)):
        return x
    try:
        v = json.loads(x) if isinstance(x, str) else None
    except ValueError:
        return default
    return v if v is not None else default


def _date(x):
    if isinstance(x, dt.datetime):
        return x.date()
    if isinstance(x, dt.date):
        return x
    try:
        return dt.date.fromisoformat(str(x)[:10])
    except (TypeError, ValueError):
        return None


def actor_ids(*lists) -> set:
    """Canonical actor ids of an event (initiators and targets). Country actors ('country:IN') are places, not actors: they would join unrelated events."""
    out = set()
    for lst in lists:
        for a in _loads(lst, []) or []:
            i = a.get("id") if isinstance(a, dict) else a
            if i and not str(i).startswith("country:"):
                out.add(str(i))
    return out


def row_from_event(r: dict) -> dict:
    """A comparable row from a TME events-parquet record."""
    locs = _loads(r.get("locations"), [])
    top = locs[0] if locs else {}
    doms = {d.get("domain") for d in _loads(r.get("domains"), []) if isinstance(d, dict) and d.get("domain")}
    dom = r.get("primary_domain")
    return {"id": r["event_id"], "first": _date(r.get("first_seen")), "last": _date(r.get("last_seen")), "domain": dom, "domains": doms | ({dom} if dom else set()),
            "actors": actor_ids(r.get("initiators"), r.get("targets")), "country": top.get("country") or None, "admin1": top.get("admin1") or None, "n": int(r.get("n_items") or 1)}


def row_from_db(r: dict, tz=dt.timezone(dt.timedelta(hours=5, minutes=30))) -> dict:
    """A comparable row from a stored event (events row + centroid size)."""
    def day(x):
        return x.astimezone(tz).date() if isinstance(x, dt.datetime) and x.tzinfo else _date(x)
    dom = r.get("primary_domain")
    return {"id": r["event_id"], "first": day(r.get("first_seen")), "last": day(r.get("last_seen")), "domain": dom, "domains": {dom} if dom else set(),
            "actors": actor_ids(r.get("initiators"), r.get("targets")), "country": r.get("country") or None, "admin1": r.get("admin1") or None, "n": int(r.get("n") or 1)}


def _jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def score_pair(a: dict, n: dict, cos: float, cos_min: float = COS_MIN, score_min: float = SCORE_MIN, max_gap: int = MAX_GAP_DAYS):
    """The link score of N continuing A, or None when a gate fails or the score is below the threshold."""
    if a["last"] is None or n["first"] is None or cos < cos_min:
        return None
    gap = (n["first"] - a["last"]).days
    if gap < -1 or gap > max_gap:
        return None
    if not (a["domains"] & n["domains"]):
        return None
    aj = _jaccard(a["actors"], n["actors"])
    same_place = 1.0 if (a["country"] and a["country"] == n["country"] and (not a["admin1"] or not n["admin1"] or a["admin1"] == n["admin1"])) else 0.0
    if aj <= 0 and same_place <= 0:
        return None
    cos_term = min(1.0, max(0.0, (cos - 0.5) / 0.5))
    score = (0.5 * cos_term + 0.25 * aj + 0.15 * same_place + 0.10) * math.exp(-max(gap, 0) / tau_of(n["domain"]))
    return score if score >= score_min else None


def _unit(v):
    v = np.asarray(v, dtype=np.float32)
    nrm = float(np.linalg.norm(v))
    return v / nrm if nrm > 0 else v


def link_groups(seed_rows: list[dict], seed_vecs, new_rows: list[dict], new_vecs, **kw) -> list[dict]:
    """Fold the new events into older events (the seeds) or into each other. New events are taken oldest first; each joins the best group above the threshold or starts one.
    Returns one record per new event that joined a group: {'n_id', 'root_id', 'score'} where root_id is the older event or the earliest new event of the group."""
    groups = [{"row": dict(r), "vec": np.asarray(v, dtype=np.float32), "n": max(1, r["n"])} for r, v in zip(seed_rows, seed_vecs)]
    for g in groups:
        g["row"]["actors"] = set(g["row"]["actors"]); g["row"]["domains"] = set(g["row"]["domains"])
    links = []
    for i in sorted(range(len(new_rows)), key=lambda k: (new_rows[k]["first"] or dt.date.max, new_rows[k]["id"])):
        n, v = new_rows[i], _unit(new_vecs[i])
        best = None
        if groups:
            cents = np.stack([_unit(g["vec"]) for g in groups])
            cos = cents @ v
            for gi in np.argsort(-cos)[:25]:                     # only the closest groups can pass the gate
                sc = score_pair(groups[gi]["row"], n, float(cos[gi]), **kw)
                if sc is not None and (best is None or sc > best[0]):
                    best = (sc, int(gi))
        if best is None:
            groups.append({"row": {**n, "actors": set(n["actors"]), "domains": set(n["domains"])}, "vec": v * max(1, n["n"]), "n": max(1, n["n"])})
            continue
        sc, gi = best
        g = groups[gi]
        links.append({"n_id": n["id"], "root_id": g["row"]["id"], "score": round(sc, 4)})
        g["row"]["last"] = max(g["row"]["last"], n["last"] or g["row"]["last"])
        g["row"]["actors"] |= n["actors"]; g["row"]["domains"] |= n["domains"]
        g["row"]["n"] += n["n"]
        g["vec"] = _unit(g["vec"]) * g["n"] + v * max(1, n["n"]); g["n"] += max(1, n["n"])
    return links


# ------------------------------------------------------------------------------------------------ applying links to the window files
def _merge_counts(a, b, key="id", top=5):
    """Two top-actor lists ([{id, count}]) into one: counts added per id, the biggest `top` kept."""
    tot: dict = {}
    first: dict = {}
    for lst in (_loads(a, []), _loads(b, [])):
        for x in lst or []:
            k = x.get(key) if isinstance(x, dict) else x
            if k is None:
                continue
            tot[k] = tot.get(k, 0) + (x.get("count", 1) if isinstance(x, dict) else 1)
            first.setdefault(k, dict(x) if isinstance(x, dict) else {key: k})
    return json.dumps([{**first[k], "count": tot[k]} for k in sorted(tot, key=lambda k: -tot[k])[:top]], ensure_ascii=False)


def _merge_locations(a, b, top=3):
    out: dict = {}
    for lst in (_loads(a, []), _loads(b, [])):
        for x in lst or []:
            k = (x.get("name"), x.get("country"), x.get("admin1"))
            if k in out:
                out[k]["count"] = out[k].get("count", 0) + x.get("count", 1)
            else:
                out[k] = dict(x)
    return json.dumps(sorted(out.values(), key=lambda x: -x.get("count", 0))[:top], ensure_ascii=False)


def merge_event_record(a: dict, n: dict) -> dict:
    """Fold the TME events-parquet record n into the older record a (a's id, headline and summary are kept)."""
    out = dict(a)
    ma, mn = _loads(a.get("member_item_uids"), []), _loads(n.get("member_item_uids"), [])
    seen = set(ma)
    out["member_item_uids"] = json.dumps(ma + [u for u in mn if u not in seen])
    out["n_items"] = len(_loads(out["member_item_uids"], []))
    out["n_unique_sources"] = int((a.get("n_unique_sources") or 0) + (n.get("n_unique_sources") or 0))
    out["first_seen"] = min(str(a.get("first_seen")), str(n.get("first_seen")))
    out["last_seen"] = max(str(a.get("last_seen")), str(n.get("last_seen")))
    out["initiators"] = _merge_counts(a.get("initiators"), n.get("initiators"))
    out["targets"] = _merge_counts(a.get("targets"), n.get("targets"))
    out["locations"] = _merge_locations(a.get("locations"), n.get("locations"))
    out["is_event"] = bool(a.get("is_event")) or bool(n.get("is_event"))
    return out


def apply_links(records: list[dict], vecs, links: list[dict], archived_ids=frozenset()):
    """records: the TME events-parquet records (dicts) with vecs aligned. links: from link_groups. archived_ids: older events that are NOT in `records`.
    A new event joining an archived event takes that id; joining an event that is in the records (older or the earliest of a chain) it is merged into it and removed.
    Returns (records, vecs, id_map {new id -> id it now has}, applied [{'n_id','root_id','score','kind'}])."""
    recs = [dict(r) for r in records]
    vs = [np.asarray(v, dtype=np.float32) for v in vecs]
    pos = {r["event_id"]: i for i, r in enumerate(recs)}
    drop, id_map, applied = set(), {}, []
    for L in links:
        n_id, root = L["n_id"], L["root_id"]
        root = id_map.get(root, root)
        if n_id not in pos or n_id == root:
            continue
        i = pos[n_id]
        if root in pos:                                           # the older event is in the records (or already took an archived id): merge into it
            j = pos[root]
            na, nn = max(1, int(recs[j].get("n_items") or 1)), max(1, int(recs[i].get("n_items") or 1))
            vs[j] = _unit(vs[j] * na + vs[i] * nn)
            recs[j] = merge_event_record(recs[j], recs[i])
            drop.add(i)
            kind = "window"
        elif root in archived_ids:                                # the older event left the window: this record takes its id
            recs[i]["event_id"] = root
            pos[root] = i
            kind = "archived"
        else:
            continue
        id_map[n_id] = root
        applied.append({"n_id": n_id, "root_id": root, "score": L.get("score"), "kind": kind})
    keep = [i for i in range(len(recs)) if i not in drop]
    return [recs[i] for i in keep], (np.stack([vs[i] for i in keep]) if keep else np.zeros((0, len(vs[0]) if vs else 1024), np.float32)), id_map, applied


def map_story_event_ids(rows: list[dict], id_map: dict) -> list[dict]:
    """The events of the storylines follow the new ids; an event that now appears twice in one story is kept once."""
    out, seen = [], set()
    for r in rows:
        r = dict(r)
        r["event_id"] = id_map.get(r["event_id"], r["event_id"])
        k = (r.get("story_id"), r["event_id"])
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def dedupe_story_ids(stories: list[dict], story_events: list[dict]) -> tuple[list[dict], list[dict], int]:
    """TME can hand the SAME story_id to two different storylines in one grouping (an id carried over by overlap to both halves of a split). The database keys a story by that id,
    so the second one gets a new deterministic id built from its own events; the biggest storyline keeps the id. Returns (stories, story_events, n_renamed)."""
    import hashlib
    seen: dict = {}
    for r in stories:
        seen[r["story_id"]] = seen.get(r["story_id"], 0) + 1
    if all(n == 1 for n in seen.values()):
        return stories, story_events, 0
    out, kept, renamed = [], set(), 0
    story_events = [dict(x) for x in story_events]
    for r in sorted(stories, key=lambda r: -int(r.get("n_events") or 0)):          # stable: ties keep their order
        r = dict(r)
        if r["story_id"] in kept:
            evs = _loads(r.get("event_ids"), [])
            old = r["story_id"]
            new = "ST-" + hashlib.md5((old + "|" + ",".join(sorted(map(str, evs)))).encode()).hexdigest()[:10]
            for x in story_events:
                if x["story_id"] == old and x["event_id"] in set(evs) and (old, x["event_id"]) not in kept_events(out, old):
                    x["story_id"] = new
            r["story_id"] = new
            renamed += 1
        kept.add(r["story_id"])
        out.append(r)
    return out, story_events, renamed


def kept_events(done: list[dict], story_id: str) -> set:
    """(story_id, event_id) pairs of the storylines that already kept `story_id`."""
    return {(r["story_id"], e) for r in done if r["story_id"] == story_id for e in _loads(r.get("event_ids"), [])}
