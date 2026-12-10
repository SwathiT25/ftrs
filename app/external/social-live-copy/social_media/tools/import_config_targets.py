"""One-time / repeatable import of scraper config files into public.monitor_targets.

    python tools/import_config_targets.py --root /path/to/social_media            # dry run
    python tools/import_config_targets.py --root /path/to/social_media --apply    # write

Rules (deliberately conservative so UI edits are never lost):
  * a target that already exists for (platform, target_type) -- compared on
    lower(value), ignoring group -- is NEVER modified;
  * missing targets are inserted with the enabled flag taken from the file;
  * enabled-flag differences on existing rows are only reported.
Platforms that already read the DB natively (twitter, weibo, chirpwire, baidu_video,
rocketchat) are not imported: their DB rows are the source of truth.

DB connection: DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD from the environment.
"""
from __future__ import annotations

import argparse, json, os, sys
from pathlib import Path

import psycopg2
from psycopg2.extras import Json, execute_values

DEFAULT_GROUP = "general"


def _load(root: Path, rel: str):
    with open(root / rel, encoding="utf-8-sig") as fh:
        return json.load(fh)


def _on(v) -> bool:
    return v not in (False, "False", "false", 0, "0", "no", "off")


def _row(platform, ttype, value, *, url=None, external_id=None, group=None, enabled=True, extra=None):
    value = str(value or "").strip()
    return None if not value else dict(
        platform=platform, target_type=ttype, value=value, url=url or None,
        external_id=str(external_id) if external_id not in (None, "") else None,
        group_name=(group or DEFAULT_GROUP), enabled=bool(enabled), extra=extra or {})


def _items(rows):
    return [r for r in rows if r]


def _kw(platform, ttype, data, key="keyword"):
    return _items(_row(platform, ttype, i[key], enabled=_on(i.get("enabled", True)),
                       extra={"src_id": i["id"]} if "id" in i else {}) for i in data)


def _groups(platform, ttype, d, skip=()):
    return _items(_row(platform, ttype, w, group=g) for g, ws in d.items()
                  if g not in skip and isinstance(ws, list) for w in ws if isinstance(w, str))


def extract(root: Path) -> list[dict]:
    out: list[dict] = []
    def add(fn):
        try:
            out.extend(fn())
        except FileNotFoundError as exc:
            print(f"  skip (file missing): {exc.filename}")
    rc = lambda: _load(root, "reddit/config.json")
    add(lambda: _groups("reddit", "keyword", rc()["keyword_groups"]))
    add(lambda: _items(_row("reddit", "source", u, url=u, group="rss") for u in rc()["sources"]["rss"]["feeds"]))
    add(lambda: _kw("facebook", "keyword", _load(root, "facebook/config/config.json")["TREND_KEYWORDS"]))
    def fb_profiles():
        # Several pages share a display name but have different URLs; the unique index is on
        # lower(value), so a repeated name gets its URL slug appended to stay distinct.
        seen_names: dict[str, str] = {}
        rows = []
        for p in _load(root, "facebook/config/facebook_profile.json")["PROFILES"]:
            name, url = (p.get("name") or "").strip(), (p.get("url") or "").strip()
            key = name.casefold()
            if key in seen_names and seen_names[key] != url.rstrip("/").lower():
                slug = url.rstrip("/").rsplit("/", 1)[-1] or url
                name = f"{name} ({slug})"
            else:
                seen_names.setdefault(key, url.rstrip("/").lower())
            rows.append(_row("facebook", "profile", name, url=url, enabled=_on(p.get("enabled", True)),
                             extra={"src_id": p.get("id")}))
        return _items(rows)
    add(fb_profiles)
    add(lambda: _kw("instagram", "hashtag", _load(root, "instagram/config/hashtags.json")["hashtags"]))
    add(lambda: _kw("instagram", "profile", _load(root, "instagram/config/profiles.json")["profiles"], key="profile"))
    add(lambda: _kw("linkedin", "keyword", _load(root, "linkedIn/config/keywords.json")["keywords"]))
    add(lambda: _items(_row("linkedin", "source", s["name"], url=s.get("url"), enabled=_on(s.get("enabled", True)))
                       for s in _load(root, "linkedIn/config/linkedin_sources.json")["sources"]))
    add(lambda: _kw("pinterest", "keyword", _load(root, "pinterest/config/keywords.json")["keywords"]))
    add(lambda: _kw("snapchat", "keyword", _load(root, "snapchat/config/snapchat_keywords.json")["keywords"]))
    tg = lambda: _load(root, "telegram/config/config.json")
    add(lambda: _items(_row("telegram", "channel", c.get("channel_id") or c.get("name"), url=c.get("url"),
                            external_id=c.get("channel_id"), enabled=_on(c.get("enabled", True)))
                       for c in tg()["channels"]))
    add(lambda: _items(_row("telegram", "aggression_keyword", k) for k in tg().get("aggression_keywords", [])))
    add(lambda: _items(_row("whatsapp", "channel", c["name"], enabled=_on(c.get("enabled", True)))
                       for c in _load(root, "whatsapp/config/whatsapp_channels.json")["channels"]))
    add(lambda: _kw("youtube", "keyword", _load(root, "YOUTUBE1/config/youtube_keywords.json")["keywords"]))
    add(lambda: _items(_row("youtube", "channel", c["name"], url=c.get("url"), external_id=c.get("channel_id"),
                            enabled=_on(c.get("enabled", True)))
                       for c in _load(root, "YOUTUBE1/config/youtube_channels.json")["channels"]))
    def tiktok():
        d = _load(root, "tiktok/config/keywords.json")
        return _kw("tiktok", "keyword", d if isinstance(d, list) else d.get("keywords", []))
    add(tiktok)
    add(lambda: _groups("truthsocial", "keyword", _load(root, "truth_social/config/keywords.json")))
    add(lambda: _kw("mastodon", "hashtag", _load(root, "Mastodon_Social/config/hashtag.json")["hashtags"]))
    tb = lambda: _load(root, "BaiduTieba/config/zh_keywords.json")
    add(lambda: _groups("baidu_tieba", "keyword", tb(), skip=("forums",)))
    add(lambda: _items(_row("baidu_tieba", "forum", f) for f in tb().get("forums", [])))
    add(lambda: _items(_row("baidu_image", "keyword", k["keyword"], group=k.get("category"), enabled=_on(k.get("enabled", True)),
                            extra={"src_id": k.get("id")}) for k in _load(root, "BaiduImage/config/keywords.json")["keywords"]))
    def bv():
        out_ = []
        for fn in ("keywords_en.json", "keywords_zh.json"):
            try:
                out_.extend(_groups("baidu_video", "keyword", _load(root, "BaiduVideo/keywords/" + fn)))
            except FileNotFoundError as exc:
                print(f"  skip (file missing): {exc.filename}")
        return out_
    add(bv)
    dk = "discord_scraper/discord_scraper/config/"
    add(lambda: _groups("discord", "keyword", _load(root, dk + "keywords.json")))
    add(lambda: _items(_row("discord", "server", name, external_id=sid) for sid, name in
                       _load(root, dk + "known_servers.json").get("servers", {}).items()))
    add(lambda: _items(_row("element", "channel", r["room_name"], external_id=r.get("matrix_room_id"),
                            group=(r.get("room_alias") or ":").split(":", 1)[-1],
                            enabled=_on(r.get("enabled", True)), extra={"room_alias": r.get("room_alias")})
                       for r in _load(root, "element/kashmirfight/config/rooms.json")["rooms"]))
    return out


# Platforms whose keywords legitimately repeat under several groups (the DB unique index is
# (platform, type, lower(value), group)), so identity must include the group.
GROUPED = {("truthsocial", "keyword"), ("discord", "keyword"), ("baidu_tieba", "keyword"), ("baidu_video", "keyword")}


def ident(platform, ttype, value, group):
    base = (platform, ttype, str(value).casefold())
    return base + ((group or DEFAULT_GROUP).casefold(),) if (platform, ttype) in GROUPED else base


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, type=Path, help="scraper root (the social_media folder)")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    rows = extract(a.root)
    # dedupe inside the file set on (platform, type, lower(value))
    uniq: dict[tuple, dict] = {}
    for r in rows:
        uniq.setdefault(ident(r["platform"], r["target_type"], r["value"], r["group_name"]), r)
    conn = psycopg2.connect(host=os.environ["DB_HOST"], port=int(os.environ["DB_PORT"]), dbname=os.environ["DB_NAME"],
                            user=os.environ["DB_USER"], password=os.environ["DB_PASSWORD"], connect_timeout=10,
                            application_name="import_config_targets")
    cur = conn.cursor()
    cur.execute("SELECT platform, target_type, lower(value), group_name, enabled FROM public.monitor_targets")
    have = {ident(p, t, v, g): e for p, t, v, g, e in cur.fetchall()}
    new, same, diff = [], 0, []
    for k, r in uniq.items():
        if k in have:
            same += 1
            if have[k] != r["enabled"]:
                diff.append((k, have[k], r["enabled"]))
        else:
            new.append(r)
    per: dict[tuple, int] = {}
    for r in new:
        per[(r["platform"], r["target_type"])] = per.get((r["platform"], r["target_type"]), 0) + 1
    print(f"file targets (unique): {len(uniq)}  already in DB: {same}  to insert: {len(new)}  enabled-flag differences (not changed): {len(diff)}")
    for k in sorted(per):
        print(f"  insert {k[0]}/{k[1]}: {per[k]}")
    if not a.apply:
        print("dry run - nothing written (use --apply)")
        conn.rollback(); return 0
    cur.execute("SELECT platform, target_type, COALESCE(MAX(sort_order), -1) FROM public.monitor_targets GROUP BY 1,2")
    nxt = {(p, t): m + 1 for p, t, m in cur.fetchall()}
    vals = []
    for r in new:
        k = (r["platform"], r["target_type"]); so = nxt.get(k, 0); nxt[k] = so + 1
        vals.append((r["platform"], r["target_type"], r["value"], r["url"], r["external_id"], r["group_name"],
                     r["enabled"], so, Json(r["extra"])))
    if vals:
        execute_values(cur, """INSERT INTO public.monitor_targets
            (platform,target_type,value,url,external_id,group_name,enabled,sort_order,extra) VALUES %s
            ON CONFLICT DO NOTHING""", vals)
    conn.commit()
    print(f"inserted {len(vals)} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
