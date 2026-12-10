"""Alerts on EVG events (the "All sources" view of Instability Analysis: GDELT + Trusted + SATP articles built into events).

Rules, the notification log, the cooldown and the e-mail are the v4.1 alert system's own (``service_v41``): an EVG rule is a row of ``alerts_v41.rules`` with
``source = 'evg'`` and its digests are ``alerts_v41.log`` rows with ``source = 'evg'``, so the bell, the Alert Center, the unread counts and the digest e-mail work for
both kinds with no change. What differs is where the events come from and how "new" is decided:

  * candidates are read from the EVG schema in the news database (``evg_backend.service``, read only): open events, not stray, not past, severity level >= 3;
  * an EVENT (taxonomy) alert matches on level (``min_level`` 1 = normal and up, 3 = elevated and up, 4 = critical only), the article lanes, the taxonomy, and the region (countries UNION picked S2 cells);
  * an event is alerted ONCE per rule, and again only when its level goes UP (a new pipeline run re-scored it higher); ids merged into another event
    (``event_id_remap``) count as the same event;
  * a GRID INSTABILITY alert (``alert_type = 'tier'``) watches the colour of grid cells (Normal / Elevated / Critical from the worst level of the events active in the last
    24 h of data) and alerts when a cell turns a worse colour (``min_tier``: Elevated or Critical, or Critical only); its first look only records the colours;
  * delivery is INSTANT (the rule is evaluated for every new successful pipeline run) or a TIME INTERVAL (every N hours/minutes the events found since the last delivery go out
    in one digest); the poller checks every minute under advisory lock (7303, 3).

The GDELT engine never sees these rules (``service_v41._active_rules41`` filters ``source = 'v41'``).
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.types.json import Jsonb

from . import config, region, s2
from . import service_v41 as v41

logger = logging.getLogger("backend.evg_alerts")

EVG_LOCK = (7303, 3)
LANES = ("gdelt", "trusted", "satp")
LEVEL_CUTS = (1, 3, 4)                 # the severity choices of an event alert, as the lowest level reported: 1 = Normal and up (every event), 3 = Elevated and up, 4 = Critical only
LEVEL_BAND = {1: "green", 3: "yellow", 4: "red"}
MIN_INTERVAL_MINUTES = 1             # "every N hours / minutes": at least a minute, at most a day
MAX_INTERVAL_MINUTES = 24 * 60
TIER_WINDOW_HOURS = 24                 # a grid cell's colour is the worst level among the events active in the last 24 h of data
MAX_CANDIDATES = 30_000
POLL_SECONDS = 60


def _evg():
    """The EVG read service, imported late: it imports s2grid_backend itself, and the news database is only needed when a rule runs."""
    from evg_backend import service
    return service


def band_of(level) -> str:
    return "red" if level >= 4 else "yellow" if level == 3 else "green"


def _level(v) -> int:
    try:
        return int(str(v))
    except (TypeError, ValueError):
        return 0


# ------------------------------------------------------------------------------------------------ validation

def validate_evg_rule(body):
    """-> (clean, None) or (None, message). The same recipient / cooldown / cap rules as a GDELT rule; the severity is a level 3-5, the sources are lanes."""
    nodes = v41._tree()["nodes"]
    atype = "tier" if body.get("alert_type") == "tier" else "event"
    taxa = [str(t).strip() for t in (body.get("taxa") or [])] if atype == "event" else []
    bad = [t for t in taxa if not (v41.TAXA_RE.match(t) and t in nodes)]
    if bad:
        return None, f"unknown taxonomy code(s): {', '.join(bad[:5])}"
    countries = list(dict.fromkeys(c.upper() for c in (body.get("countries") or []) if isinstance(c, str) and re.fullmatch(r"[A-Za-z]{2}", c)))
    level = body.get("cell_level")
    tokens = list(dict.fromkeys(t for t in (body.get("cell_tokens") or []) if isinstance(t, str) and v41.service.CELL_TOKEN_RE.fullmatch(t)))
    if tokens:
        if not isinstance(level, int) or isinstance(level, bool) or not 0 <= level <= 30:
            return None, "invalid cell level"
        if len(tokens) > v41.MAX_RULE_CELLS:
            return None, f"too many cells (max {v41.MAX_RULE_CELLS})"
        for t in tokens:
            try:
                if s2.cell_from_token(t).level != level:
                    return None, f"every cell must be at S2 level {level}"
            except ValueError:
                return None, "invalid grid cell"
    else:
        level = 4
    if not tokens and not countries:
        return None, "choose at least one country or add a grid cell"
    sev_in = body.get("severities")
    if sev_in is not None:
        # the ticked severities (Critical = red, Elevated = yellow, Normal = green); a grid instability alert cannot report a cell turning Normal
        allowed = ("red", "yellow") if atype == "tier" else ("red", "yellow", "green")
        severities = [x for x in allowed if x in (sev_in or [])]
        if not severities or any(x not in ("red", "yellow", "green") for x in (sev_in or [])):
            return None, "tick at least one severity (Critical, Elevated" + ("" if atype == "tier" else ", Normal") + ")"
        min_level = None if atype == "tier" else min({"red": 4, "yellow": 3, "green": 1}[x] for x in severities)
        min_tier = "yellow" if "yellow" in severities else "red"
    else:                                                # the older lowest-level fields
        severities = []
        min_level = body.get("min_level", 4)
        if atype == "event" and min_level not in LEVEL_CUTS:
            return None, "min_level must be 1 (normal and up), 3 (elevated and up) or 4 (critical only)"
        if atype == "tier":
            min_level = None
        min_tier = body.get("min_tier") or "yellow"
        if min_tier not in v41.TIER_FLOORS:
            return None, "min_tier must be 'yellow' (elevated or critical) or 'red' (critical only)"
    mode = body.get("delivery_mode") or "instant"
    if mode not in ("instant", "interval"):
        return None, "delivery_mode must be 'instant' or 'interval'"
    interval = None
    if mode == "interval":
        interval = body.get("interval_minutes")
        if not isinstance(interval, int) or isinstance(interval, bool) or not MIN_INTERVAL_MINUTES <= interval <= MAX_INTERVAL_MINUTES:
            return None, f"choose how often to be told: {MIN_INTERVAL_MINUTES} minute to {MAX_INTERVAL_MINUTES // 60} hours"
    lanes = [x for x in dict.fromkeys(body.get("lanes") or []) if x in LANES]
    cooldown = v41._num(body.get("cooldown_minutes"), v41.RULE_DEFAULTS["cooldown_minutes"], 0, 10080, int)
    cap = v41._num(body.get("daily_cap"), v41.RULE_DEFAULTS["daily_cap"], 1, 500, int)
    if None in (cooldown, cap):
        return None, "cooldown_minutes must be 0-10080 and daily_cap 1-500"
    extra, seen = [], set()
    for item in (body.get("extra_emails") or [])[:v41.MAX_EXTRA_EMAILS]:
        e = str(item or "").strip().lower()
        if not e or e in seen:
            continue
        if not v41.service.EMAIL_RE.fullmatch(e):
            return None, f"{e!r} is not a valid email address"
        seen.add(e)
        extra.append(e)
    user_id = body.get("recipient_user_id")
    if user_id is not None and (not isinstance(user_id, int) or isinstance(user_id, bool)):
        return None, "choose a valid user"
    if user_id is None and not extra:
        return None, "choose a recipient"
    bn, bs, be, bw = region.bbox_of_tokens(tokens) or (None, None, None, None)
    name = (str(body.get("name") or "").strip() or ("grid instability alert (all sources)" if atype == "tier" else "event alert (all sources)"))[:200]
    return {"alert_type": atype, "name": name, "taxa": taxa, "countries": countries, "cell_level": level, "cell_tokens": tokens, "min_level": min_level, "min_tier": min_tier,
            "min_band": LEVEL_BAND.get(min_level, "red"), "severities": severities, "delivery_mode": mode, "interval_minutes": interval, "lanes": lanes, "cooldown_minutes": cooldown, "daily_cap": cap,
            "recipient_user_id": user_id, "extra_emails": extra, "bbox": (bn, bs, be, bw)}, None


def scope_changed(rule, clean) -> bool:
    """An edit that changes WHAT the rule watches restarts it from now (like a new rule), so it never floods with events from before the edit."""
    return (set(rule["taxa"] or []) != set(clean["taxa"]) or set(rule["countries"] or []) != set(clean["countries"])
            or set(rule["cell_tokens"] or []) != set(clean["cell_tokens"]) or rule["cell_level"] != clean["cell_level"]
            or rule.get("min_level") != clean["min_level"] or set(rule.get("lanes") or []) != set(clean["lanes"]) or set(rule.get("severities") or []) != set(clean["severities"])
            or (rule.get("alert_type") == "tier" and (rule.get("min_tier") or "yellow") != clean["min_tier"]))


def rules_post(body, user):
    if v41._uid(user) is None:
        return {"error": "sign in to set an alert"}
    clean, err = validate_evg_rule(body or {})
    err = err or (clean and v41._check_recipient(clean))
    if err:
        return {"error": err}
    bn, bs, be, bw = clean.pop("bbox")
    rows = v41.aq("INSERT INTO @S.rules (name, taxa, countries, cell_level, cell_tokens, bbox_n, bbox_s, bbox_e, bbox_w, min_band, cooldown_minutes, daily_cap, "
                  "recipient_user_id, extra_emails, owner_id, owner_name, alert_type, source, min_level, lanes, min_tier, severities, delivery_mode, interval_minutes) "
                  "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'evg',%s,%s,%s,%s,%s,%s) RETURNING *",
                  (clean["name"], clean["taxa"], clean["countries"], clean["cell_level"], clean["cell_tokens"], bn, bs, be, bw, clean["min_band"],
                   clean["cooldown_minutes"], clean["daily_cap"], clean["recipient_user_id"], clean["extra_emails"], v41._uid(user), v41._display_name(user),
                   clean["alert_type"], clean["min_level"], clean["lanes"], clean["min_tier"], clean["severities"], clean["delivery_mode"], clean["interval_minutes"]))
    return {"rule": rows[0]}


def rules_update(rule, body, user):
    clean, err = validate_evg_rule({**(body or {}), "alert_type": rule.get("alert_type") or "event"})       # a rule's type never changes
    err = err or (clean and v41._check_recipient(clean))
    if err:
        return {"error": err}
    active = (body or {}).get("active", rule["active"])
    if not isinstance(active, bool):
        return {"error": "active must be true or false"}
    bn, bs, be, bw = clean.pop("bbox")
    restart = scope_changed(rule, clean)
    rows = v41.aq("UPDATE @S.rules SET name=%s, taxa=%s, countries=%s, cell_level=%s, cell_tokens=%s, bbox_n=%s, bbox_s=%s, bbox_e=%s, bbox_w=%s, min_band=%s, "
                  "cooldown_minutes=%s, daily_cap=%s, recipient_user_id=%s, extra_emails=%s, active=%s, min_level=%s, lanes=%s, min_tier=%s, severities=%s, delivery_mode=%s, interval_minutes=%s, updated_at=now(), last_error=NULL, "
                  "owner_id = COALESCE(owner_id, %s), owner_name = COALESCE(owner_name, %s)"
                  + (", created_at=now(), watermark=now(), last_run_at=NULL" if restart else "") + " WHERE id=%s RETURNING *",
                  (clean["name"], clean["taxa"], clean["countries"], clean["cell_level"], clean["cell_tokens"], bn, bs, be, bw, clean["min_band"],
                   clean["cooldown_minutes"], clean["daily_cap"], clean["recipient_user_id"], clean["extra_emails"], active, clean["min_level"], clean["lanes"], clean["min_tier"], clean["severities"], clean["delivery_mode"], clean["interval_minutes"],
                   v41._uid(user), v41._display_name(user), rule["id"]))
    if restart:             # a new scope starts from a clean first look: no colours recorded for the old one
        v41.aq("DELETE FROM @S.cell_tier_state WHERE rule_id = %s", (rule["id"],))
    return {"rule": rows[0], "restarted": restart}


# ------------------------------------------------------------------------------------------------ candidates and matching

def _actor_name(a) -> str:
    ident = a.get("id") if isinstance(a, dict) else str(a or "")
    if not ident:
        return ""
    rest = ident.split(":", 1)[1] if ":" in ident else ident
    return rest.upper() if ident.startswith("country:") else " ".join(w.capitalize() for w in rest.split("_") if w)


def _actors(lst) -> str:
    return ", ".join(x for x in (_actor_name(a) for a in (lst or [])[:2]) if x)


EVENT_COLS = ("e.event_id, e.headline, e.primary_domain, e.topic_id, e.category_id, e.country, e.loc_name, e.lat, e.lon, e.s2_l4, e.s2_l6, e.s2_l8, e.s2_l10, "
              "e.initiators, e.targets, e.killed, e.killed_total, e.injured, e.n_articles, e.n_sources, e.lane_mix, e.first_seen, e.last_seen, e.updated_at, e.sev_s, e.sev_level")


def read_candidates(last_seen_from, min_level=3):
    """Open events at level `min_level`+ (located or not) that were active since `last_seen_from`. Read only (the EVG connection refuses writes)."""
    rows = _evg().q(
        f"select {EVENT_COLS} from events e where e.status = 'open' and not e.stray and not e.past and e.sev_level ~ '^[0-9]+$' and e.sev_level::int >= %s and e.last_seen >= %s "
        "limit %s", (int(min_level), last_seen_from, MAX_CANDIDATES + 1))
    if len(rows) > MAX_CANDIDATES:
        raise v41.AlertTruncated(f"more than {MAX_CANDIDATES} EVG events in the window")
    return rows


def _token(e, level):
    if e.get("lat") is not None and e.get("lon") is not None:
        return v41._cell(float(e["lat"]), float(e["lon"]), level).token
    return e.get(f"s2_l{level}") if level in (4, 6, 8, 10) else None


def prefilter(rule, cands):
    """The events this rule watches (level, lanes, taxonomy, region), before the 'is it new' and dedup tests."""
    cats = set(v41.parse_taxa({"taxa": list(rule.get("taxa") or [])})[0]) if rule.get("taxa") else None
    countries, tokens, level = set(rule.get("countries") or []), set(rule.get("cell_tokens") or []), rule.get("cell_level") or 4
    lanes, min_level = set(rule.get("lanes") or []), int(rule.get("min_level") or 4)
    bands = set(rule.get("severities") or [])           # the ticked severities; none = the older "this level and above"
    out = []
    for e in cands:
        lvl = _level(e["sev_level"])
        if (band_of(lvl) not in bands) if bands else lvl < min_level:
            continue
        if lanes and not (lanes & set((e.get("lane_mix") or {}).keys())):
            continue
        if cats is not None and e.get("category_id") not in cats:
            continue
        token = _token(e, level) if tokens else None
        if not v41.in_region(e.get("country"), token, countries, tokens):
            continue
        out.append({**e, "level": lvl, "band": band_of(lvl), "cell_token": token or (e.get("country") or "world")})
    return out


def is_new(rule, e, prev_level, *, manual, now):
    """New = first seen after the rule's start (or its watermark, less the overlap); escalated = already alerted but re-scored to a higher level since then."""
    if manual:
        return prev_level is None or e["level"] > prev_level
    floor = max(rule["created_at"], rule["watermark"] - timedelta(hours=config.alerts_v41_overlap_hours()))
    if e["last_seen"] > now + timedelta(minutes=5):
        return False
    if prev_level is None:
        return bool(e.get("first_seen") and e["first_seen"] > floor)
    return e["level"] > prev_level and bool(e.get("updated_at") and e["updated_at"] > floor)


def digest_items(events):
    """The JSON stored on the log row and shown in the bell and the mail: the same keys the GDELT digest carries, filled from the EVG event."""
    evg = _evg()
    ids = [e["event_id"] for e in events]
    arts: dict = {}
    if ids:
        for r in evg.q("select m.event_id, a.url, a.source, a.title, i.event_time from event_members m join items i using (item_uid) "
                       "join articles a on a.article_id = i.article_id where m.event_id = any(%s) order by i.event_time desc", (ids,)):
            arts.setdefault(r["event_id"], []).append(r)
    items = []
    for e in events[:v41.DIGEST_MAX_ITEMS]:
        listed = [{"url": r["url"], "source": r.get("source") or v41.service._host(r["url"]), "title": r.get("title"),
                   "mentioned_at": r["event_time"].isoformat() if r.get("event_time") else None} for r in arts.get(e["event_id"], [])[:v41.ALERT_ARTICLES_PER_EVENT]]
        dom_id, dom = v41._domain_of(e.get("category_id") or e.get("primary_domain"))
        killed = e.get("killed_total") if e.get("killed_total") is not None else e.get("killed")
        harm = {k: int(v) for k, v in (("killed", killed), ("wounded", e.get("injured"))) if v is not None}
        url = listed[0]["url"] if listed else None
        items.append({
            "data_source": "evg", "globaleventid": e["event_id"], "event_id": e["event_id"], "url": url, "source": listed[0]["source"] if listed else None, "title": e.get("headline"),
            "place": e.get("loc_name"), "country": e.get("country"), "domain_id": dom_id, "domain": dom, "event_type": None,
            "actor1": _actors(e.get("initiators")) or None, "actor2": _actors(e.get("targets")) or None, "goldstein": None, "harm": harm,
            "band": e["band"], "w": round(float(e.get("sev_s") or 0.0) / 100.0, 3), "sev_level": e["level"], "sev_s": float(e["sev_s"]) if e.get("sev_s") is not None else None,
            "escalated": bool(e.get("escalated")), "agreement": None, "n_articles": e.get("n_articles"), "n_sources": e.get("n_sources"), "n_mentions": None,
            "lanes": sorted((e.get("lane_mix") or {}).keys()), "articles": listed, "n_linked": max(len(arts.get(e["event_id"], [])), len(listed)), "also_events": 0, "tone": None,
            "cell_token": e["cell_token"], "lat": float(e["lat"]) if e.get("lat") is not None else None, "lon": float(e["lon"]) if e.get("lon") is not None else None,
            "labelled_at": e["updated_at"].isoformat() if e.get("updated_at") else None, "event_time": (e.get("last_seen") or e.get("first_seen")).isoformat(),
        })
    return items


# ------------------------------------------------------------------------------------------------ one rule

def run_rule(rule, cands, now, horizon, *, dry_run, manual=False):
    """Evaluate one EVG rule and (unless dry_run) commit the whole outcome in one transaction: log row, dedup rows, cooldown, watermark."""
    pre = prefilter(rule, cands)
    ids = [e["event_id"] for e in pre]
    remap: dict = {}
    if ids:
        for r in _evg().q("select old_id, new_id from event_id_remap where new_id = any(%s)", (ids,)):
            remap.setdefault(r["new_id"], []).append(r["old_id"])
    with v41._alert_conn() as conn:
        if not dry_run:
            conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (v41.RULE_LOCK_NS, rule["id"]))
        lookup = list(dict.fromkeys(ids + [o for olds in remap.values() for o in olds]))
        seen = {r["event_id"]: r["level"] for r in conn.execute(
            v41._S("SELECT event_id, level FROM @S.seen_evg_events WHERE rule_id = %s AND event_id = ANY(%s)"), (rule["id"], lookup)).fetchall()} if lookup else {}
        matches = []
        for e in sorted(pre, key=lambda x: (-x["level"], -float(x.get("sev_s") or 0), x["event_id"])):
            prevs = [seen[i] for i in [e["event_id"], *remap.get(e["event_id"], [])] if i in seen]
            prev = max(prevs) if prevs else None
            if is_new(rule, e, prev, manual=manual, now=now):
                matches.append({**e, "escalated": prev is not None})
        cooldowns = {} if manual else {r["cell_token"]: r["last_alert_at"] for r in conn.execute(
            v41._S("SELECT cell_token, last_alert_at FROM @S.cooldown WHERE rule_id = %s"), (rule["id"],)).fetchall()}
        n24 = conn.execute(v41._S("SELECT count(*) AS n FROM @S.seen_evg_events WHERE rule_id = %s AND outcome IN ('alerted','escalated') AND seen_at > %s"),
                           (rule["id"], now - timedelta(hours=24))).fetchone()["n"]
        included, suppressed, opened = v41.plan_digest(rule, matches, cooldowns, n24, now)
        watermark_to = max([rule["watermark"]] + [e["updated_at"] for e in cands if e.get("updated_at") and e["updated_at"] <= now])
        result = {"rule_id": rule["id"], "matched": len(matches), "included": len(included),
                  "suppressed": {"cooldown": sum(1 for _, r in suppressed if r == "cooldown"), "cap": sum(1 for _, r in suppressed if r == "cap")},
                  "event_ids": [e["event_id"] for e in included], "merged": 0, "repeats": 0, "watermark_to": watermark_to, "log_id": None, "committed": False, "manual": manual,
                  "source": "evg"}
        if dry_run:
            return result
        log_id, items = None, []
        if included:
            email_status = "pending" if (config.alerts_v41_email_enabled() and v41._recipients(rule)) else "disabled"
            items = digest_items(included[:v41.DIGEST_MAX_ITEMS])
            row = conn.execute(
                v41._S("INSERT INTO @S.log (kind, rule_id, rule_name, tick_at, n_events, n_suppressed, top_band, items, build_horizon, email_status, owner_id, owner_name, run_kind, source) "
                       "VALUES ('digest', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'evg') ON CONFLICT (rule_id, tick_at) DO NOTHING RETURNING id"),
                (rule["id"], rule["name"], now, len(included), len(suppressed), max((e["band"] for e in included), key=v41.BAND_RANK.get), Jsonb(items), horizon,
                 email_status, rule.get("owner_id"), rule.get("owner_name"), "manual" if manual else "scheduled")).fetchone()
            if row is None:
                conn.rollback()
                result["included"] = 0
                return result
            log_id = row["id"]
        reason_of = {e["event_id"]: reason for e, reason in suppressed}
        rows = [(rule["id"], e["event_id"], e["level"], "escalated" if e["escalated"] else "alerted", log_id) for e in included]
        # a held-back event is remembered at the level it had, so only a HIGHER level can bring it back; it is not alerted again as a repeat
        rows += [(rule["id"], e["event_id"], e["level"], reason_of[e["event_id"]], log_id) for e, _ in suppressed]
        if rows:
            with conn.cursor() as cur:
                cur.executemany(v41._S("INSERT INTO @S.seen_evg_events (rule_id, event_id, level, outcome, log_id) VALUES (%s, %s, %s, %s, %s) "
                                       "ON CONFLICT (rule_id, event_id) DO UPDATE SET level = GREATEST(@S.seen_evg_events.level, EXCLUDED.level), "
                                       "outcome = EXCLUDED.outcome, log_id = EXCLUDED.log_id, seen_at = now()"), rows)
        for cell in opened:
            conn.execute(v41._S("INSERT INTO @S.cooldown (rule_id, cell_token, last_alert_at) VALUES (%s, %s, %s) "
                                "ON CONFLICT (rule_id, cell_token) DO UPDATE SET last_alert_at = EXCLUDED.last_alert_at"), (rule["id"], cell, now))
        if manual:
            conn.execute(v41._S("UPDATE @S.rules SET last_run_at = %s, last_error = NULL WHERE id = %s"), (now, rule["id"]))
        else:
            conn.execute(v41._S("UPDATE @S.rules SET watermark = GREATEST(watermark, %s), last_run_at = %s, last_error = NULL WHERE id = %s"),
                         (watermark_to, now, rule["id"]))
        conn.commit()
        result.update(log_id=log_id, committed=True)
    if log_id and included:
        result["email"] = v41._deliver_digest(rule, log_id, items, len(included), len(suppressed), horizon=horizon, manual=manual)
    return result



# ------------------------------------------------------------------------------------------------ grid instability (colour change) alerts

TIER_OF_LEVEL = lambda lvl: "red" if lvl >= 4 else "yellow" if lvl == 3 else "green"      # noqa: E731  Critical / Elevated / Normal, as on the map


def tier_snapshot(rule, ref):
    """-> (current {cell token: colour}, cells {token: info}, events by cell). A cell's colour is the WORST level among the open events active in the 24 h of data up to
    `ref`; a watched cell with no events is Normal. Watched = the rule's picked cells UNION every cell (at the rule's level) holding an event of a selected country."""
    level = rule.get("cell_level") or 4
    lanes = set(rule.get("lanes") or [])
    rows = _evg().q(
        f"select {EVENT_COLS} from events e where e.status = 'open' and not e.stray and not e.past and e.sev_level ~ '^[0-9]+$' and e.lat is not null and e.lon is not null "
        "and e.last_seen >= %s and e.last_seen <= %s limit %s", (ref - timedelta(hours=TIER_WINDOW_HOURS), ref, MAX_CANDIDATES + 1))
    if len(rows) > MAX_CANDIDATES:
        raise v41.AlertTruncated(f"more than {MAX_CANDIDATES} EVG events in the window")
    countries = set(rule.get("countries") or [])
    by_cell: dict = {}
    watched = set(rule.get("cell_tokens") or [])
    for e in rows:
        if lanes and not (lanes & set((e.get("lane_mix") or {}).keys())):
            continue
        lvl = _level(e["sev_level"])
        token = _token(e, level)
        if not token:
            continue
        by_cell.setdefault(token, []).append({**e, "level": lvl, "band": band_of(lvl), "cell_token": token})
        if e.get("country") in countries:
            watched.add(token)
    current, cells = {}, {}
    for tok in sorted(watched):
        evs = by_cell.get(tok, [])
        worst = max((e["level"] for e in evs), default=0)
        current[tok] = TIER_OF_LEVEL(worst)
        lat = sum(float(e["lat"]) for e in evs) / len(evs) if evs else None
        lon = sum(float(e["lon"]) for e in evs) / len(evs) if evs else None
        cells[tok] = {"n": len(evs), "critical_count": sum(1 for e in evs if e["level"] >= 4), "elevated_count": sum(1 for e in evs if e["level"] == 3),
                      "sev": max((float(e["sev_s"] or 0) for e in evs), default=None), "lat": round(lat, 4) if lat is not None else None, "lon": round(lon, 4) if lon is not None else None}
    return current, cells, by_cell


def run_tier_rule(rule, now, horizon, *, dry_run, manual=False):
    """One colour check of one EVG grid instability rule: commits (unless dry_run) the digest, the new recorded colours and the cooldowns. The first look only records the colours."""
    ref = horizon or now
    current, cells, by_cell = tier_snapshot(rule, ref)
    colours = {t: sum(1 for x in current.values() if x == t) for t in ("red", "yellow", "green")}
    with v41._alert_conn() as conn:
        if not dry_run:
            conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (v41.RULE_LOCK_NS, rule["id"]))
        state = {r["cell_token"]: r["last_tier"] for r in conn.execute(v41._S("SELECT cell_token, last_tier FROM @S.cell_tier_state WHERE rule_id = %s"), (rule["id"],)).fetchall()}
        cooldowns = {} if manual else {r["cell_token"]: r["last_alert_at"] for r in conn.execute(v41._S("SELECT cell_token, last_alert_at FROM @S.cooldown WHERE rule_id = %s"), (rule["id"],)).fetchall()}
        n24 = int(conn.execute(v41._S("SELECT coalesce(sum(n_events), 0) AS n FROM @S.log WHERE rule_id = %s AND kind = 'digest' AND alert_type = 'tier' AND triggered_at > %s"),
                               (rule["id"], now - timedelta(hours=24))).fetchone()["n"])
        ticked = set(rule.get("severities") or []) & {"yellow", "red"}
        plan_current = {t: (c if (not ticked or c in ticked or t not in state) else state[t]) for t, c in current.items()} if ticked else current
        plan = v41.plan_tier(rule, plan_current, state, cooldowns, n24, now, manual=manual, baseline=rule.get("last_run_at") is not None)
        result = {"rule_id": rule["id"], "alert_type": "tier", "matched": len(plan["changes"]), "included": len(plan["included"]),
                  "suppressed": {"cooldown": sum(1 for *_, r in plan["suppressed"] if r == "cooldown"), "cap": sum(1 for *_, r in plan["suppressed"] if r == "cap"), "no_new_articles": 0},
                  "seeded": len(plan["seeds"]), "cells": len(current), "colours": colours, "data_day": ref.astimezone(timezone(timedelta(hours=5, minutes=30))).date().isoformat(),
                  "changes": [{"cell_token": t, "from": a, "to": b} for t, a, b in plan["included"]], "log_id": None, "committed": False, "manual": manual, "source": "evg"}
        if dry_run:
            return result
        log_id, items = None, []
        if plan["included"]:
            items = []
            for tok, prev, cur in plan["included"]:
                c = cells.get(tok) or {}
                evs = sorted((e for e in by_cell.get(tok, []) if e["level"] >= 3), key=lambda e: (-e["level"], -float(e.get("sev_s") or 0), e["event_id"]))[:v41.TIER_EVIDENCE_PER_CELL]
                items.append({"kind": "cell", "data_source": "evg", "cell_token": tok, "tier_from": prev, "tier_to": cur, "n_events": c.get("n"), "sev": c.get("sev"),
                              "critical_count": c.get("critical_count"), "elevated_count": c.get("elevated_count"), "lat": c.get("lat"), "lon": c.get("lon"), "events": digest_items(evs)})
            email_status = "pending" if (config.alerts_v41_email_enabled() and v41._recipients(rule)) else "disabled"
            row = conn.execute(
                v41._S("INSERT INTO @S.log (kind, rule_id, rule_name, tick_at, n_events, n_suppressed, top_band, items, build_horizon, email_status, owner_id, owner_name, run_kind, alert_type, source) "
                       "VALUES ('digest', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'tier', 'evg') ON CONFLICT (rule_id, tick_at) DO NOTHING RETURNING id"),
                (rule["id"], rule["name"], now, len(plan["included"]), len(plan["suppressed"]), max((b for _t, _a, b in plan["included"]), key=v41.TIER_RANK.get), Jsonb(items), horizon,
                 email_status, rule.get("owner_id"), rule.get("owner_name"), "manual" if manual else "scheduled")).fetchone()
            if row is None:
                conn.rollback()
                result["included"] = 0
                return result
            log_id = row["id"]
        with conn.cursor() as cur:
            cur.executemany(v41._S("INSERT INTO @S.cell_tier_state (rule_id, cell_token, last_tier, data_day) VALUES (%s, %s, %s, %s) ON CONFLICT (rule_id, cell_token) DO UPDATE SET "
                                   "last_tier = EXCLUDED.last_tier, data_day = EXCLUDED.data_day, updated_at = now()"), [(rule["id"], t, c, result["data_day"]) for t, c in current.items()])
        for tok in plan["opened"]:
            conn.execute(v41._S("INSERT INTO @S.cooldown (rule_id, cell_token, last_alert_at) VALUES (%s, %s, %s) ON CONFLICT (rule_id, cell_token) DO UPDATE SET last_alert_at = EXCLUDED.last_alert_at"),
                         (rule["id"], tok, now))
        if manual:
            conn.execute(v41._S("UPDATE @S.rules SET last_run_at = %s, last_error = NULL WHERE id = %s"), (now, rule["id"]))
        else:
            conn.execute(v41._S("UPDATE @S.rules SET last_run_at = %s, last_error = NULL WHERE id = %s"), (now, rule["id"]))
        conn.commit()
        result.update(log_id=log_id, committed=True)
    if log_id and plan["included"]:
        result["email"] = v41._deliver_digest(rule, log_id, items, len(plan["included"]), len(plan["suppressed"]), horizon=horizon, manual=manual)
    return result


# ------------------------------------------------------------------------------------------------ tick, instant run, poller

def active_rules(conn=None):
    sql = v41._S("SELECT r.*, u.name AS user_name, u.email AS user_email FROM @S.rules r "
                 "LEFT JOIN alerts.users u ON u.id = r.recipient_user_id WHERE r.active AND r.source = 'evg' ORDER BY r.id")
    if conn is not None:
        return conn.execute(sql).fetchall()
    with v41._alert_conn() as c:
        return c.execute(sql).fetchall()


def tick(now=None, *, dry_run=False, rules=None):
    """One pass over the active EVG rules (a preview when dry_run: nothing is written)."""
    now = now or datetime.now(timezone.utc)
    out = {"at": now.isoformat(), "dry_run": dry_run, "skipped": None, "rules": {}, "errors": {}, "source": "evg"}
    rules = active_rules() if rules is None else rules
    if not rules:
        out["skipped"] = "no active rules"
        return out
    horizon = _evg().horizon()[0]
    cands = []
    event_rules = [r for r in rules if r.get("alert_type") != "tier"]
    if event_rules:
        try:
            cands = read_candidates(now - timedelta(hours=config.alerts_v41_max_event_age_hours()), min(int(r.get("min_level") or 4) for r in event_rules))
        except v41.AlertTruncated as exc:
            out["skipped"] = f"truncated: {exc}"
            return out
    for rule in rules:
        try:
            if rule.get("alert_type") == "tier":
                out["rules"][rule["id"]] = run_tier_rule(rule, now, horizon, dry_run=dry_run)
            else:
                out["rules"][rule["id"]] = run_rule(rule, cands, now, horizon, dry_run=dry_run)
        except Exception as exc:                     # one broken rule must not stop the others; nothing advanced for it
            logger.warning("EVG alert rule %s failed: %r", rule.get("id"), exc)
            out["errors"][rule.get("id")] = repr(exc)[:300]
            if not dry_run:
                try:
                    v41.aq("UPDATE @S.rules SET last_error = %s, last_run_at = %s WHERE id = %s", (repr(exc)[:500], now, rule["id"]))
                except Exception:
                    logger.exception("EVG alert: could not record the error for rule %s", rule.get("id"))
    if not dry_run:
        v41.aq("UPDATE @S.evg_state SET last_tick_at = %s, last_tick_status = %s WHERE id = 1", (now, "ok" if not out["errors"] else "errors"))
    return out


def run_now(rule, user):
    """INSTANT RUN: the rule over the latest 24 h of the data the pipeline has, as a real digest (bell + e-mail when enabled). Cooldown skipped, watermark not moved."""
    now = datetime.now(timezone.utc)
    horizon = _evg().horizon()[0]
    if horizon is None:
        return {"error": "the EVG data has no events yet"}
    if rule.get("owner_id") is None:
        rule = {**rule, "owner_id": v41._uid(user), "owner_name": v41._display_name(user)}
    if rule.get("alert_type") == "tier":
        try:
            out = run_tier_rule(rule, now, horizon, dry_run=False, manual=True)
        except v41.AlertTruncated as exc:
            return {"error": f"too many events to evaluate: {exc}"}
    else:
        try:
            cands = read_candidates(horizon - timedelta(hours=v41.MANUAL_WINDOW_HOURS), int(rule.get("min_level") or 4))
        except v41.AlertTruncated as exc:
            return {"error": f"too many events to evaluate: {exc}"}
        out = run_rule(rule, cands, now, horizon, dry_run=False, manual=True)
    age_h = round((now - horizon).total_seconds() / 3600, 1)
    out.update(window_hours=v41.MANUAL_WINDOW_HOURS, data_age_hours=age_h, stale=age_h > v41.STALE_AFTER_HOURS, horizon=horizon.isoformat())
    return out


def interval_due(rule, now) -> bool:
    """A time-interval rule is evaluated (and its digest delivered) when its interval has passed since its last evaluation; an INSTANT rule is evaluated for every new pipeline run."""
    if rule.get("delivery_mode") != "interval":
        return False
    last = rule.get("last_run_at")
    return last is None or now - last >= timedelta(minutes=int(rule.get("interval_minutes") or MAX_INTERVAL_MINUTES))


def tick_if_new_run(now=None):
    """The poller's decision. Instant rules are evaluated when the pipeline has finished a NEW run; time-interval rules when their interval is up (the events found in
    between wait for it: a rule's watermark only moves when it is evaluated); rules never run (just created or edited) get their first look at once."""
    now = now or datetime.now(timezone.utc)
    row = _evg().q("select max(run_id) as r from pipeline_run where status = 'ok'")
    latest = (row[0] or {}).get("r") if row else None
    st = v41.aq("SELECT last_run_id, retry_after FROM @S.evg_state WHERE id = 1")[0]
    if latest is None:
        return {"skipped": "no pipeline run yet"}
    active = active_rules()
    new_run = st["last_run_id"] is None or latest > st["last_run_id"]
    if new_run and st["retry_after"] is not None and now < st["retry_after"]:
        new_run = False
    targets = {r["id"]: r for r in active if r.get("last_run_at") is None or interval_due(r, now)}
    if new_run:
        targets.update({r["id"]: r for r in active if r.get("delivery_mode") != "interval"})
    if not targets:
        return {"skipped": "no new pipeline run" if not new_run else "no active rules", "run": latest}
    out = tick(now, rules=list(targets.values()))
    out["run"] = latest
    if new_run:
        if out["skipped"] in (None, "no active rules") and not out["errors"]:
            v41.aq("UPDATE @S.evg_state SET last_run_id = %s, retry_after = NULL WHERE id = 1", (latest,))
        else:
            v41.aq("UPDATE @S.evg_state SET retry_after = %s WHERE id = 1", (now + timedelta(minutes=v41.ALERT_RETRY_MINUTES),))
    return out


def check_all_evg():
    with psycopg.connect(v41.service._dsn(), autocommit=True) as lock_conn:
        if not lock_conn.execute("SELECT pg_try_advisory_lock(%s, %s)", EVG_LOCK).fetchone()[0]:
            return None
        return tick_if_new_run()


def poller_evg_loop(interval=POLL_SECONDS):
    while True:
        try:
            check_all_evg()
        except Exception as exc:
            logger.warning("EVG alert poller error: %r", exc)
        time.sleep(interval)
