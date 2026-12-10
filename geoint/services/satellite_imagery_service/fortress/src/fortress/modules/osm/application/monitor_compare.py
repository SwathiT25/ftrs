"""Past against now: two equal periods side by side (this week and the week before), so "is it getting busier, who is behind it, what are they changing" has an answer.
Pure functions over the stored edits; the caller reads the rows."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Optional

PERIODS = (1, 3, 7, 14, 30, 90)
TOP = 8


def stats(rows: list[dict[str, Any]]) -> dict[str, int]:
    return {"edits": len(rows), "sensitive": sum(1 for r in rows if r["hits"]), "editors": len({r["editor"] for r in rows if r["editor"]}),
            "objects": len({(r["type"], r["osm_id"]) for r in rows}), "new_objects": sum(1 for r in rows if r["version"] == 1),
            "moved": sum(1 for r in rows if (r["displacement_m"] or 0) > 0)}


def delta(cur: int, prev: int) -> dict[str, Any]:
    """The change from the past period to now: the difference and the percent (None when there was nothing before, so the screen can say 'new' instead of infinity)."""
    return {"now": cur, "before": prev, "diff": cur - prev, "pct": round(100 * (cur - prev) / prev) if prev else None}


def _tag_counts(rows: list[dict[str, Any]]) -> dict[str, Counter]:
    out: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        for key in {c.get("key") for c in r["changes"] if c.get("key")}:
            out[key]["edits"] += 1
        for c in r["changes"]:
            if c.get("key") and c.get("op"):
                out[c["key"]][c["op"].lower()] += 1
    return out


def compare(cur: list[dict[str, Any]], prev: list[dict[str, Any]], days: int, now: datetime) -> dict[str, Any]:
    cs, ps = stats(cur), stats(prev)
    start_cur, start_prev = now - timedelta(days=days), now - timedelta(days=2 * days)
    daily = []
    bucket = lambda rows, start, i: sum(1 for r in rows if start + timedelta(days=i) <= r["ts"] < start + timedelta(days=i + 1))
    for i in range(days if days > 1 else 1):
        daily.append({"offset": i, "now_date": (start_cur + timedelta(days=i)).date().isoformat(), "before_date": (start_prev + timedelta(days=i)).date().isoformat(),
                      "now": bucket(cur, start_cur, i), "before": bucket(prev, start_prev, i)})
    if days == 1:        # one day: show it in 6-hour parts so the chart has something to compare
        daily = [{"offset": i, "now_date": (start_cur + timedelta(hours=6 * i)).strftime("%d %H:00"), "before_date": (start_prev + timedelta(hours=6 * i)).strftime("%d %H:00"),
                  "now": sum(1 for r in cur if start_cur + timedelta(hours=6 * i) <= r["ts"] < start_cur + timedelta(hours=6 * (i + 1))),
                  "before": sum(1 for r in prev if start_prev + timedelta(hours=6 * i) <= r["ts"] < start_prev + timedelta(hours=6 * (i + 1)))} for i in range(4)]
    ec, ep = Counter(r["editor"] for r in cur if r["editor"]), Counter(r["editor"] for r in prev if r["editor"])
    editors = sorted(set(ec) | set(ep), key=lambda e: (-(ec[e] + ep[e]), e))[:TOP]
    tc, tp = _tag_counts(cur), _tag_counts(prev)
    keys = sorted(set(tc) | set(tp), key=lambda k: (-(tc[k]["edits"] + tp[k]["edits"]), k))[:TOP]
    movers = sorted((r for r in cur if (r["displacement_m"] or 0) > 0), key=lambda r: -r["displacement_m"])[:TOP]
    return {"days": days, "now_from": start_cur.isoformat() + "Z", "now_to": now.isoformat() + "Z", "before_from": start_prev.isoformat() + "Z", "before_to": start_cur.isoformat() + "Z",
            "totals": {k: delta(cs[k], ps[k]) for k in cs}, "daily": daily,
            "top_editors": [{"editor": e, "now": ec[e], "before": ep[e]} for e in editors],
            "top_tags": [{"key": k, "now": tc[k]["edits"], "before": tp[k]["edits"], "added": tc[k]["added"], "changed": tc[k]["changed"], "removed": tc[k]["removed"]} for k in keys],
            "movers": [{"type": r["type"], "osm_id": r["osm_id"], "name": r["name"], "displacement_m": r["displacement_m"], "editor": r["editor"], "ts": r["ts"].isoformat() + "Z",
                        "lat": r["lat"], "lon": r["lon"]} for r in movers],
            "sensitive": [{"type": r["type"], "osm_id": r["osm_id"], "name": r["name"], "editor": r["editor"], "ts": r["ts"].isoformat() + "Z", "hits": r["hits"]}
                          for r in sorted((r for r in cur if r["hits"]), key=lambda r: r["ts"], reverse=True)[:TOP]]}
