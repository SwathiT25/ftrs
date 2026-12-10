"""Build docs/prod/architecture/crawling-analysis.html: the per-lane crawling analysis (before / after), one self-contained
interactive page. Inputs: the code+schema inventory from crawler_inventory.py (tables, columns, keys) and the curated
facts below (read from the code and the 01/12/2026 shadow run). No secret values anywhere: key NAMES only.

usage: python -I build_crawl_analysis.py <inventory.json> <out.html>
"""
from __future__ import annotations

import json
import re
import sys

# ---------------------------------------------------------------- curated sources (one row per thing that is crawled)
# m = method: api | browser | http | feed | client ; a = access: paid | free | account (free but a logged-in account)
S = []


def src(lane, name, m, a, provider, how, hosts, cred, tables, key, sched, fields, risk="", shadow=""):
    S.append(dict(lane=lane, name=name, m=m, a=a, provider=provider, how=how, hosts=hosts, cred=cred, tables=tables,
                  key=key, sched=sched, fields=fields, risk=risk, shadow=shadow))


SOC_CRED = "per-folder .env / config.json on the social server, not in git (G-66)"
# ---- social (22 platforms, one orchestrator main12.py every 50 min: scrape 35 min -> clean -> ingest -> detect language -> translate -> embed -> FAISS)
src("social", "Facebook", "api", "paid", "Apify (actor runs, billed per result)", "Keyword search + profile monitor through Apify actors; results saved as JSON, then ingested", ["api.apify.com"], ["APIFY_API_TOKEN"], ["facebook_posts", "facebook_profile_posts"], "facebook_posts (url, keywords) · facebook_profile_posts (url)", "every cycle", "url, text, author, reactions, comments, shares, media, posted_at, keyword", "One post is stored once per keyword", "blocked: facebook/config/*.json and .env exist only on the server")
src("social", "Instagram", "browser", "account", "instagram.com (logged-in session)", "Playwright with a saved login (session.json); keyword + profile monitor; optional INSTAGRAM_PROXY", ["www.instagram.com"], ["session.json", "INSTAGRAM_PROXY"], ["instagram_posts"], "(post_url, keyword)", "every cycle, time budget", "post_url, caption, owner, likes, comments_data, posted_at", "Account can be challenged/banned; session expires", "blocked: session.json only on the server")
src("social", "Reddit", "api", "paid", "EnsembleData (units per call)", "EnsembleData Reddit endpoints for keyword search; seen-cache table avoids re-buying", ["ensembledata.com", "www.reddit.com"], ["ENSEMBLEDATA_TOKEN"], ["reddit_posts", "reddit_profiles", "reddit_ensembledata_seen"], "(url, keyword) + post_id unique", "every cycle", "post_id, subreddit, title, selftext, author, score, num_comments, created_utc (63 columns)", "", "blocked: token not set")
src("social", "LinkedIn", "http", "free", "DuckDuckGo search results", "Searches DuckDuckGo for linkedin.com posts per keyword, then parses the snippet/page (no LinkedIn login)", ["html.duckduckgo.com", "www.linkedin.com"], ["(none)"], ["linkedin_posts"], "(post_url, keyword)", "every cycle", "post_url, author, text snippet, posted (estimated), keyword", "Dates often estimated; DDG rate limits", "ran: no keywords in monitor_targets (shadow DB)")
src("social", "YouTube", "http", "free", "youtube.com pages (no API key)", "Reads channel and search pages (ytInitialData) for videos, then comments; enricher fills metadata", ["www.youtube.com"], ["(none)"], ["youtube_videos", "youtube_comments", "youtube_video_metadata"], "video_id · comment_id", "every cycle", "video_id, title, channel, views, likes, published, description; comment_id, text, author", "Page structure changes break it", "blocked: config/youtube_*.json only on the server")
src("social", "Pinterest", "browser", "account", "pinterest.com (persistent profile)", "Playwright with a persistent browser profile; keyword pins", ["www.pinterest.com", "in.pinterest.com"], ["browser profile"], ["pinterest_posts", "pinterest_pins"], "pin_id", "every cycle", "pin_id, title, description, image, board, saves, created_at", "", "ran (no profile)")
src("social", "Snapchat", "browser", "free", "snapchat.com public Spotlight", "Playwright on public Spotlight/story pages", ["www.snapchat.com"], ["(none)"], ["snapchat_posts", "snap_spotlight_metadata"], "spotlight_url", "every cycle", "spotlight_url, creator, views, description, posted_at", "", "ran")
src("social", "Telegram", "client", "account", "Telegram MTProto (Telethon)", "Telethon client with api_id/api_hash and a phone login session; batched channel reads", ["t.me", "Telegram DCs (MTProto)"], ["api_id / api_hash in config.json", "session.session"], ["telegram_posts"], "(channel_id, message_id)", "every cycle, 2 h cap", "channel_id, message_id, text, views, forwards, media, date", "MTProto is not HTTP: needs the gateway's SOCKS port", "blocked: config.json + session only on the server")
src("social", "WhatsApp", "browser", "account", "web.whatsapp.com (phone-linked)", "Selenium drives WhatsApp Web of a linked phone; reads groups/channels", ["web.whatsapp.com"], ["chrome_profile (linked device)"], ["whatsapp_posts", "whatsapp_messages"], "message_id · message_key", "every cycle, 30 min cap", "message_id, group, sender, text, media, timestamp", "Linked device logs out after phone inactivity", "blocked: config.json only on the server")
src("social", "X (official API)", "api", "paid", "X API v2 (paid tier)", "Bearer-token search + user timelines for targets; own scheduler 15 min", ["api.x.com", "x.com"], ["X_BEARER_TOKEN"], ["twitter_posts", "twitter_profiles", "twitter_pipeline_runs"], "tweet_id · username", "15 min (APScheduler)", "tweet_id, text, author, metrics, entities, media, created_at (44 columns)", "Tier caps; cost", "blocked: config/input.json")
src("social", "X (crawler)", "browser", "account", "x.com (cookie session)", "Playwright with account cookies (auth_token, ct0); keyword search", ["x.com"], ["X_AUTH_TOKEN", "X_CT0", "X_PROXY"], ["x_posts", "x_profiles"], "tweet_id (PK)", "every cycle", "tweet_id, text, author, metrics, created_at (50 columns)", "Account suspension risk", "blocked: config/keywords.json")
src("social", "Mastodon", "api", "free", "mastodon.social public API", "Hashtag timelines through the public REST API (no key)", ["mastodon.social"], ["(none)"], ["mastodon_posts"], "id only: no natural key", "15 min", "status id, content, account, reblogs, favourites, created_at", "Duplicates possible (no unique key)", "blocked: config/hashtag.json")
src("social", "Truth Social", "feed", "free", "trumpstruth.org RSS mirror", "RSS pages of a public mirror (feedparser), WARP proxy optional", ["trumpstruth.org"], ["(none; TRUTHSOCIAL_* optional)"], ["truthsocial_posts"], "post_id (PK)", "every cycle", "post_id, content, url, created_at", "Depends on a third-party mirror", "ran")
src("social", "TikTok", "api", "paid", "EnsembleData", "EnsembleData TikTok keyword/hashtag endpoints", ["ensembledata.com", "www.tiktok.com"], ["ENSEMBLEDATA_TOKEN"], ["tiktok_posts"], "post_id (PK)", "every cycle", "post_id, desc, author, plays, likes, shares, create_time (43 columns)", "", "ran (no token)")
src("social", "Baidu Video", "browser", "free", "haokan.baidu.com", "Playwright through Cloudflare WARP (SOCKS) for China reachability; own scheduler 6 h", ["haokan.baidu.com", "www.baidu.com"], ["(none)"], ["baidu_video_posts"], "video_url", "6 h (APScheduler)", "video_url, title, author, plays, duration, published", "Needs WARP", "blocked: config/config.json")
src("social", "Baidu Image", "http", "free", "image.baidu.com", "requests via WARP; keyword pages; optional image download", ["image.baidu.com"], ["BAIDU_PROXY"], ["baidu_images"], "id only: no natural key", "every cycle", "image_url, title, source_page, keyword", "Duplicates possible (no unique key)", "ran")
src("social", "Baidu Tieba", "client", "free", "tieba.baidu.com (aiotieba)", "aiotieba client via WARP; forum threads", ["tieba.baidu.com"], ["(none)"], ["baidu_tieba_posts"], "post_url", "every cycle", "post_url, forum, title, text, author, replies, posted_time", "Needs WARP", "blocked: config/config.json")
src("social", "Weibo", "api", "paid", "Apify (budget-capped)", "Apify actor; DAILY_BUDGET_USD caps spend", ["api.apify.com"], ["APIFY_API_TOKEN", "DAILY_BUDGET_USD"], ["weibo_posts"], "weibo_id", "every cycle", "weibo_id, text, user, reposts, comments, attitudes, created_at", "", "ran (no token)")
src("social", "ChirpWire", "http", "account", "chirpwire.net (session cookie)", "httpx with a logged-in cookie; HTML parsed with BeautifulSoup", ["chirpwire.net"], ["CHIRPWIRE_COOKIE"], ["chirpwire_posts"], "post_id", "hourly", "post_id, text, author, posted_at, url", "Cookie expiry", "ran (no cookie)")
src("social", "Discord", "browser", "account", "discord.com (logged-in profile)", "Playwright with a saved browser profile; optional bot token", ["discord.com"], ["browser profile", "DISCORD_BOT_TOKEN"], ["discord_posts"], "message_id", "every cycle, 45 min cap", "message_id, channel, author, content, timestamp, keyword", "", "blocked: no profile")
src("social", "Element / Matrix (KashmirFight)", "browser", "account", "app.element.io (Matrix)", "Playwright on Element web with a logged-in profile; whole project folder not in git", ["app.element.io"], ["browser profile"], ["kashmirfight_posts"], "dedupe_key", "every cycle", "message, room, sender, links, media, posted_at", "Code itself is not in git", "blocked: project folder only on the server")
src("social", "Rocket.Chat", "api", "account", "open.rocket.chat REST", "REST API with a user id + token; last 24 h of channels", ["open.rocket.chat"], ["ROCKET_CHAT_AUTH_TOKEN", "ROCKET_CHAT_USER_ID"], ["rocketchat_messages"], "message_id", "every cycle", "message_id, channel, author, text, posted_at", "", "blocked: token not set")
# ---- news
src("news", "GDELT events / mentions / GKG", "feed", "free", "GDELT 2.0 (data.gdeltproject.org)", "Downloads every 15-min export/mentions/GKG zip, COPY-loads it; a file is processed once (gdelt_processed_files)", ["data.gdeltproject.org"], ["(none)"], ["gdelt_events", "gdelt_mentions", "gdelt_gkg", "gdelt_processed_files", "gdelt_ingest_log"], "globaleventid · gkgrecordid · mentions: surrogate id + file-level once", "hourly (run_hourly_pipeline.sh)", "event: actors, CAMEO code, Goldstein, tone, geo, sourceurl (63 cols); mention: event id, url, time, confidence; GKG: themes, persons, orgs, locations, tone", "gkg 178 GB, mentions 25 GB, events 12 GB", "OK as collector_news")
src("news", "GDELT article scraper", "http", "free", "the open web (every URL GDELT lists)", "aiohttp, up to 1,024 workers, per-domain limits + circuit breaker; trafilatura text; Playwright fallback; 12 MB cap", ["any public news site (open-web policy, port 3131)"], ["(none)"], ["scraped_articles", "article_publication_metadata"], "sourceurl", "hourly, retry pass", "sourceurl, globaleventid, article_title, article_content; publication date + source/confidence", "64 GB; denied/failed URLs stay pending and are retried", "OK: 4,757 articles as collector_news; 0 refusals")
src("news", "Trusted URL pipeline", "http", "free", "trusted article URLs (raw.trusted_sources_url)", "Same scraper on the curated URL list", ["trusted news/government sites"], ["(none)"], ["scraped_articles_trusted"], "sourceurl", "hourly", "sourceurl, title, content, site, published", "", "OK as collector_news")
src("news", "KeywordScout (trusted sites)", "browser", "free", "~120 news/government sites, RSS, DuckDuckGo/Bing/Yahoo/Google", "FastAPI app :8020 with scheduler (8 h); site adapters, RSS, search engines; Botasaurus + CloakBrowser sidecars; curl_cffi; optional ExpressVPN/Tor", ["www.dawn.com", "www.thedailystar.net", "www.chinadaily.com.cn", "lite.duckduckgo.com", "bing.com", "… ~120"], ["JWT_SECRET", "DATABASE_URL", "ExpressVPN keys"], ["scraped_articles_trusted", "trusted_source_sites", "search_queries", "search_schedules", "website_scraper_logs", "users"], "sourceurl (unique index) · domain", "every 8 h", "article url, title, text, site, keyword, published; search runs and logs", "Falls back to local SQLite silently when Postgres is down (G-63); own users table", "image builds; needs the owner's pip freeze (Q-X19)")
src("news", "SATP", "http", "free", "www.satp.org (South Asia Terrorism Portal)", "requests + BeautifulSoup; own scheduler with checkpoints; re-crawls from 2000 if a table is empty (G-62)", ["www.satp.org"], ["SATP_DB_DSN (search_path raw,public)"], ["satp_incidents", "satp_terrorism_updates", "satp_assessment", "satp_documents", "satp_second_sight_articles", "satp_militant_groups", "satp_scheduler_state"], "incidents (date, country, description_hash) · updates (date, country, headline) · others url", "own loop", "date, country, state, headline/description, url, document text", "", "OK: resumes from the production checkpoint")
src("news", "ACLED", "api", "account", "ACLED API (registered key; assumed)", "Unknown: no repo or owner identified (Q-X2/Q-X17)", ["api.acleddata.com (assumed)"], ["unknown"], ["acled_events", "acled_weekly_aggregated", "scraped_articles_acled", "acled_ingestion_runs"], "event_id_cnty", "unknown", "event id, date, actors, type, sub-type, location, fatalities, notes (34 cols)", "~10 GB written by an unknown program", "not migrated: owner unknown")
src("news", "OpenSearch sync (app work)", "client", "free", "internal OpenSearch (not internet)", "Embeds and indexes social + SATP into OpenSearch as admin; config only from fixed files (G-60)", ["10.10.180.241:9200 (internal)"], ["OPENSEARCH admin"], ["satp-v1 index", "social index", "full-articles index"], "document id", "continuous", "post/article text + vector", "This is app work, not crawling", "direct mode only (cannot be shadowed)")
# ---- ADS-B
src("adsb", "FR24 live feed (public)", "http", "free", "Flightradar24 web endpoints (unofficial)", "data-cloud/data-live JSON over 9 worldwide zones; aiohttp through the gateway", ["data-cloud.flightradar24.com", "data-live.flightradar24.com", "www.flightradar24.com"], ["(none)"], ["tactical_flights", "tactical_flight_history"], "hex (live upsert)", "every 15 s", "hex, callsign, reg, type, lat, lon, alt, speed, track, squawk, origin, destination", "Unofficial: may be blocked or break", "OK: 12,408 flights per sweep through the gateway")
src("adsb", "airplanes.live / adsb.lol / adsb.fi", "api", "free", "community ADS-B aggregators", "Open REST endpoints (no key); cross-source dedupe in a 5 s window (ADSB > OpenSky > FR24)", ["api.airplanes.live", "api.adsb.lol", "opendata.adsb.fi"], ["(none)"], ["tactical_flights", "tactical_flight_history"], "hex + 5 s window (in memory)", "every 5 s", "hex, flight, lat, lon, alt_baro, gs, track, squawk, category, emergency", "", "OK")
src("adsb", "OpenSky Network", "api", "account", "OpenSky (free account, credit budget)", "REST states with credits; OPENSKY_* budget and tier settings", ["opensky-network.org"], ["OPENSKY_USERNAME", "OPENSKY_PASSWORD"], ["tactical_flights"], "hex", "every 90 s", "icao24, callsign, origin country, position, velocity, on_ground", "Daily credit limit", "OK")
src("adsb", "FR24 official API", "api", "paid", "Flightradar24 API (credits)", "Flight recovery + historic tracks on demand; credit balance tracked", ["fr24api.flightradar24.com"], ["FR24_API_TOKEN"], ["fr24_credit_balance", "fr24_recovery_audit_log"], "request id", "on demand", "flight summary, track points", "Cost per call", "app side (on-demand lane planned)")
src("adsb", "Hijack watch (squawk 7500)", "api", "free", "adsb.fi /sqk/7500 + FR24", "Cross-check of 7500 squawks once a minute; episodes + observations", ["opendata.adsb.fi"], ["(none)"], ["emergency_episodes", "emergency_observations"], "(episode_id, ts, source)", "every 60 s", "hex, squawk, position, altitude, speed, source", "", "OK")
src("adsb", "Aircraft registry", "http", "free", "FAA registry, OpenSky DB, hexdb.io", "Daily FAA download, weekly OpenSky, hexdb lookups; ran inside the web API before", ["registry.faa.gov", "opensky-network.org", "hexdb.io"], ["(none)"], ["classification_master_aircraft_registry", "registry_sync_log"], "icao24 (PK)", "daily 05:30 UTC", "icao24, registration, type, operator, country, category, source", "", "feed in the lane (registry-sync-daily)")
src("adsb", "Free public proxies", "http", "free", "api.proxyscrape.com", "Was used to rotate free proxies; banned by policy (gateway denies it)", ["api.proxyscrape.com"], ["(none)"], [], "-", "-", "-", "Security: unknown third-party proxies", "denied at the gateway (tested)")
# ---- imagery
src("imagery", "OpenStreetMap / Overpass", "api", "free", "Overpass API + OSM API (fair use)", "Overpass queries per area; delivered by HTTP push to the app's ingest endpoint with a token", ["overpass-api.de", "api.openstreetmap.org"], ["INGEST_OSM_DELIVERY_* token"], ["own SQLite ledger: runs, requests, dead_letters"], "per feed + request id", "per feed (every/daily/times)", "OSM features (ways, nodes, tags) as GeoJSON", "Fair-use limits", "not shadowed (it delivers to the app)")
src("imagery", "Night lights (NASA)", "api", "account", "NASA LAADS / Earthdata (free account token)", "CMR search + NRT downloads of VIIRS night-light tiles; processed and delivered", ["cmr.earthdata.nasa.gov", "nrt3.modaps.eosdis.nasa.gov"], ["Earthdata token", "INGEST_NIGHTLIGHT_*"], ["own ledger + delivered files"], "granule id", "daily", "granule, date, tile, radiance raster", "", "not shadowed")
src("imagery", "Planet (app side)", "api", "paid", "Planet API", "On demand from the GeoInt app (planet_adapter.py); planned on-demand imagery feed", ["api.planet.com"], ["Planet API key"], ["app store"], "scene id", "on demand", "scene, footprint, tiles", "Cost; currently called from the app", "planned")

LANES = {
    "social": dict(title="Social", color=1, what="22 platforms through one orchestrator (main12.py): scrape → clean → ingest → language → translate → embed",
                   db="shaktidb_social.public", size="19 GB", owner="pazil", where="10.10.180.68 / 192.168.200.15",
                   shared="DB cleaning triggers (clean_text_content), ingest field mappings (mapping/*.json, server only), fastText language model, translate service (server only), BGE-M3 embedder, FAISS"),
    "news": dict(title="News", color=2, what="GDELT hourly + its article scraper, trusted URLs, KeywordScout sites, SATP; ACLED unknown",
                 db="shaktidb_news.raw", size="343 GB", owner="anjali / vinayaka / pazil", where="host to confirm; 192.168.200.15 (KeywordScout)",
                 shared="OpenSearch indexing (full-articles, satp-v1, social) and embeddings: app work done by crawler code today"),
    "adsb": dict(title="ADS-B", color=3, what="live flight positions every 5–15 s from 5 sources, registry, emergency watch; rules + alerts run in the same process",
                 db="shaktidb_flight.flight_tracking_adsb", size="71 GB", owner="shreya", where="host to confirm (by hand, PID file)",
                 shared="rules engine, MIL rules, geofences, alert e-mail/SMS (exception E3)"),
    "imagery": dict(title="Imagery", color=4, what="OSM/Overpass and NASA night lights, delivered by HTTP push to the GeoInt app",
                    db="own SQLite ledger (no shared DB)", size="—", owner="kavin / trisha", where="GeoInt host",
                    shared="delivery endpoints of the app (INGEST_*_DELIVERY_BASE_URL)"),
}

# ---------------------------------------------------------------- table classification per database
CLASS_RULES = {
    "shadow_social_public": [
        ("crawl", r"^(baidu_images|[a-z0-9_]+_posts|[a-z0-9_]+_pipeline_runs?|rocketchat_messages|whatsapp_messages|x_profiles|twitter_profiles|reddit_profiles|reddit_ensembledata_seen|snap_spotlight_metadata|pinterest_pins|youtube_videos|youtube_comments|scraper_runs|scraper_run_targets|platform_log_(entries|files).*|translation_logs|pipeline_logs|pipeline_process_logs|pipeline_runs|monitor_targets|backfill_watermark|crawler_connection_test|sent_pipeline_alerts|alert_emails)$", r"^(social_posts|sm_.*|cross_platform_.*)$"),
        ("junk", r"(_bak|_backup.*)$", None),
        ("derived", r"^(entity_.*|et_.*|metrics_daily|audience_metrics_daily|burst_episodes|post_enrichment|comment_enrichment|cross_platform_.*|social_posts|social_notable_quotes|social_media_avatars|avatar_events)$", None),
        ("app", r".*", None)],
    "shadow_news_raw": [
        ("junk", r"^(event_score_test|Gdelt_China_Myanmar_Data|labelled_dataset|china_myanmar_.*)$", None),
        ("derived", r"^(event_scores|gdelt_translated|trustedsource_translated|article_language|article_multilanguage|acled_weekly_aggregated)$", None),
        ("app", r"^(users|url_cache)$", None),
        ("unknown", r"^(articles|crawled_urls|keyword_progress|labelled_dataset)$", None),
        ("crawl", r".*", None)],
    "shadow_flight": [
        ("junk", r"_backup_\d+$", None),
        ("crawl", r"^(tactical_.*|flight_anomalies|border_zone_events|emergency_.*|watch_sightings|mil_track_state|zone_alert_state|flight_day_summary|daily_ingest_stats|dedup_cache|classification_master_aircraft_registry|registry_sync_log|aircraft_area_visits|area_tracker_state|pol_aircraft_profiles|fr24_.*|alert_delivered|sent_alerts_log|master_.*|airport_country)$", None),
        ("app", r".*", None)],
}
DB_LABEL = {"shadow_social_public": "shaktidb_social · public", "shadow_news_raw": "shaktidb_news · raw", "shadow_flight": "shaktidb_flight · flight_tracking_adsb"}


def classify(db, t):
    for cls, inc, exc in CLASS_RULES[db]:
        if re.search(inc, t) and not (exc and re.search(exc, t)):
            return cls
    return "app"


def build(inv_path, out_path):
    inv = json.load(open(inv_path, encoding="utf-8"))
    dbs = {}
    for db, tables in inv["schema"].items():
        if db not in DB_LABEL:
            continue
        rows = []
        for t, v in sorted(tables.items()):
            uniq = [", ".join(u) for u in v["unique"]] + [i for i in v["indexes"] if i.startswith("unique")]
            rows.append(dict(t=t, c=classify(db, t), cols=v["columns"], pk=v["pk"], uq=uniq))
        dbs[DB_LABEL[db]] = rows
    data = dict(sources=S, lanes=LANES, dbs=dbs)
    html = TEMPLATE.replace("/*DATA*/", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
    open(out_path, "w", encoding="utf-8", newline="\n").write(html)
    print(f"{len(S)} sources, " + ", ".join(f"{k}: {len(v)} tables" for k, v in dbs.items()) + f" -> {out_path}")


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Fortress crawling: before and after</title>
<style>
:root{--plane:#f9f9f9;--surface:#fff;--ink:#191919;--ink2:#666;--line:#e6e6e6;--chip:#f0f0f0;
--s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#f2a600;--good:#0aac23;--warn:#fbb315;--serious:#f18a59;--crit:#dc3c3d;--seq:#257de0;--seq2:#b6d5f8}
@media (prefers-color-scheme:dark){:root{--plane:#0b0b0b;--surface:#191919;--ink:#efefef;--ink2:#9c9c9c;--line:#2c2c2c;--chip:#262626;
--s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--good:#0aac23;--seq:#338ced;--seq2:#1757ac}}
*{box-sizing:border-box}body{margin:0;font:14px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--plane);color:var(--ink)}
header{padding:22px 28px 0;background:var(--surface);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5}
h1{margin:0;font-size:20px;font-weight:650;letter-spacing:-.01em}.sub{color:var(--ink2);margin:2px 0 14px;font-size:13px}
nav{display:flex;gap:2px;overflow-x:auto}nav button{all:unset;cursor:pointer;padding:9px 14px;border-bottom:2px solid transparent;color:var(--ink2);white-space:nowrap;font-weight:500}
nav button[aria-selected=true]{color:var(--ink);border-color:var(--ink)}nav button:hover{color:var(--ink)}
main{max-width:1280px;margin:0 auto;padding:24px 28px 60px}section{display:none}section.on{display:block}
h2{font-size:17px;margin:28px 0 10px;font-weight:650}h2:first-child{margin-top:0}h3{font-size:14px;margin:18px 0 6px}
p.lead{color:var(--ink2);max-width:900px;margin:0 0 16px}
.grid{display:grid;gap:14px}.g4{grid-template-columns:repeat(auto-fill,minmax(250px,1fr))}.g5{grid-template-columns:repeat(auto-fill,minmax(200px,1fr))}.g3{grid-template-columns:repeat(auto-fill,minmax(330px,1fr))}
.card{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.card.click{cursor:pointer;transition:border-color .12s}.card.click:hover{border-color:var(--ink2)}
.lane-dot{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:7px;vertical-align:-1px}
.tile .n{font-size:28px;font-weight:650;letter-spacing:-.02em}.tile .l{color:var(--ink2);font-size:12.5px}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}.chip{background:var(--chip);border-radius:20px;padding:2px 9px;font-size:12px;color:var(--ink)}
.chip.k{font-family:ui-monospace,Consolas,monospace;font-size:11.5px}
.badge{display:inline-flex;align-items:center;gap:5px;font-size:12px;font-weight:600;border-radius:6px;padding:1px 7px;border:1px solid var(--line)}
.badge i{width:8px;height:8px;border-radius:50%;display:inline-block}
.muted{color:var(--ink2)}.mono{font-family:ui-monospace,Consolas,monospace;font-size:12.5px}
.filters{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0 0 14px}
.filters input,.filters select{font:inherit;padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--surface);color:var(--ink)}
.seg{display:inline-flex;border:1px solid var(--line);border-radius:8px;overflow:hidden}.seg button{all:unset;cursor:pointer;padding:5px 11px;font-size:13px;color:var(--ink2)}
.seg button.on{background:var(--ink);color:var(--surface)}
table{border-collapse:collapse;width:100%;background:var(--surface);border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{text-align:left;padding:8px 11px;border-bottom:1px solid var(--line);vertical-align:top;font-size:13px}th{color:var(--ink2);font-weight:600;font-size:12px;background:var(--surface);position:sticky;top:0}
tr:last-child td{border-bottom:0}tbody tr.click{cursor:pointer}tbody tr.click:hover td{background:var(--chip)}
.flow{display:flex;flex-wrap:wrap;align-items:stretch;gap:0;margin:8px 0 4px}.flow .st{background:var(--surface);border:1px solid var(--line);border-radius:9px;padding:9px 12px;min-width:120px;flex:1}
.flow .ar{align-self:center;color:var(--ink2);padding:0 6px;font-size:18px}.flow .st b{display:block;font-size:13px}.flow .st span{font-size:12px;color:var(--ink2)}
.zone{border:1.5px dashed var(--line);border-radius:12px;padding:10px 12px 12px;position:relative}.zone>.zl{font-size:11.5px;font-weight:650;text-transform:uppercase;letter-spacing:.05em;color:var(--ink2);margin-bottom:8px}
.arch{display:grid;grid-template-columns:1fr 70px 1fr;gap:0;align-items:center}.arch .mid{text-align:center;color:var(--ink2);font-size:12px}
.box{background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:7px 10px;margin:6px 0;font-size:12.5px}.box b{font-size:13px}
.drawer{position:fixed;inset:0 0 0 auto;width:min(640px,100vw);background:var(--surface);border-left:1px solid var(--line);box-shadow:-12px 0 40px rgba(0,0,0,.18);transform:translateX(100%);transition:transform .18s;z-index:20;overflow:auto;padding:22px 24px 40px}
.drawer:not(.on){visibility:hidden;box-shadow:none}.drawer.on{transform:none}.drawer .x{all:unset;cursor:pointer;position:absolute;right:18px;top:16px;font-size:20px;color:var(--ink2)}
.kv{display:grid;grid-template-columns:140px 1fr;gap:6px 14px;margin:10px 0}.kv dt{color:var(--ink2);font-size:12.5px}.kv dd{margin:0}
.bars .row{display:grid;grid-template-columns:230px 1fr;align-items:center;gap:10px;margin:6px 0}.bars .track{display:flex;gap:2px;height:18px}
.bars .seg2{height:18px;border-radius:0}.bars .seg2:first-child{border-radius:4px 0 0 4px}.bars .seg2:last-child{border-radius:0 4px 4px 0}.bars .seg2:only-child{border-radius:4px}
.legend{display:flex;gap:14px;flex-wrap:wrap;font-size:12.5px;color:var(--ink2);margin:4px 0 8px}.legend span{display:inline-flex;align-items:center;gap:6px}.legend i{width:10px;height:10px;border-radius:3px;display:inline-block}
.tip{position:fixed;pointer-events:none;background:var(--ink);color:var(--surface);font-size:12px;padding:5px 8px;border-radius:6px;opacity:0;transition:opacity .08s;z-index:30}
.callout{border-left:3px solid var(--warn);background:var(--surface);padding:10px 14px;border-radius:0 8px 8px 0;margin:10px 0}
.callout.crit{border-color:var(--crit)}.callout.good{border-color:var(--good)}
ol.steps{padding-left:18px}ol.steps li{margin:6px 0}
@media (max-width:760px){.arch{grid-template-columns:1fr}.arch .mid{padding:6px}.bars .row{grid-template-columns:1fr}.kv{grid-template-columns:1fr}}
</style></head><body>
<header><h1>Fortress crawling — how it works today, and after the separation</h1>
<div class="sub">Four lanes, every source, every table. From the code (four crawler repos), the live catalog (read-only) and the local shadow run of 01/12/2026. Key <b>names</b> only, never values.</div>
<nav id="nav"></nav></header>
<main id="main"></main>
<aside class="drawer" id="drawer"><button class="x" onclick="closeDrawer()" aria-label="Close">×</button><div id="dbody"></div></aside>
<div class="tip" id="tip"></div>
<script>
const D=/*DATA*/;
var FS={};
const LC=i=>`var(--s${i})`, laneColor=l=>LC(D.lanes[l].color);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const MET={api:'API',browser:'Browser script',http:'HTTP script',feed:'Feed / file download',client:'Protocol client'};
const ACC={paid:['Paid','var(--serious)'],free:['Free','var(--good)'],account:['Needs an account','var(--warn)']};
const CLS={crawl:['Crawl (written by crawlers)','var(--s1)'],app:['App (written by the app)','var(--s2)'],derived:['Derived / analytics','var(--s3)'],junk:['Backup / test','var(--s4)'],unknown:['Owner unknown','var(--ink2)']};
const SHORT={crawl:'Crawl',app:'App',derived:'Derived',junk:'Backup/test',unknown:'Unknown'};
const keyCell=x=>x.uq.length?x.uq.map(esc).join('<br>'):(x.pk.length&&!(x.pk.length===1&&x.pk[0]==='id'))?'<span class="muted">primary key is the natural key</span>':'<span style="color:var(--crit)">none: duplicates possible</span>';
const badge=(t,c)=>`<span class="badge"><i style="background:${c}"></i>${esc(t)}</span>`;
const statusOf=s=>/^OK|^ok/.test(s)?['Verified in shadow','var(--good)']:/blocked/.test(s)?['Blocked: server-only files','var(--crit)']:/denied/.test(s)?['Denied by policy','var(--good)']:/not |unknown|planned|direct|app side|feed in/.test(s)?['Not shadowed','var(--ink2)']:['Ran, no data locally','var(--warn)'];
const TABS=[['overview','Overview'],['social','Social'],['news','News'],['adsb','ADS-B'],['imagery','Imagery'],['db','Databases & tables'],['gap','Across the air gap'],['fail','Failures & dedupe'],['cred','Keys & credentials'],['svc','Services map']];
const nav=document.getElementById('nav'), main=document.getElementById('main');
TABS.forEach(([id,t],i)=>{const b=document.createElement('button');b.textContent=t;b.setAttribute('role','tab');b.onclick=()=>show(id);b.id='t-'+id;nav.append(b);
 const s=document.createElement('section');s.id=id;main.append(s)});
function show(id){TABS.forEach(([t])=>{document.getElementById(t).classList.toggle('on',t===id);document.getElementById('t-'+t).setAttribute('aria-selected',t===id)});history.replaceState(null,'','#'+id);window.scrollTo(0,0)}
const tip=document.getElementById('tip');document.addEventListener('mousemove',e=>{const t=e.target.closest('[data-tip]');if(t){tip.textContent=t.dataset.tip;tip.style.opacity=1;tip.style.left=Math.min(e.clientX+12,innerWidth-260)+'px';tip.style.top=(e.clientY+14)+'px'}else tip.style.opacity=0});
function drawer(html){document.getElementById('dbody').innerHTML=html;document.getElementById('drawer').classList.add('on')}
function closeDrawer(){document.getElementById('drawer').classList.remove('on')}document.addEventListener('keydown',e=>{if(e.key==='Escape')closeDrawer()});
const tableIndex={};Object.entries(D.dbs).forEach(([db,rows])=>rows.forEach(r=>{tableIndex[r.t]=tableIndex[r.t]||[];tableIndex[r.t].push([db,r])}));
const tlink=t=>tableIndex[t]?`<a href="#" class="chip k" onclick="openTable('${esc(t)}');return false">${esc(t)}</a>`:`<span class="chip k">${esc(t)}</span>`;

/* ---------------- overview */
(function(){const s=document.getElementById('overview');const n=D.sources.length,paid=D.sources.filter(x=>x.a==='paid').length,acc=D.sources.filter(x=>x.a==='account').length,blk=D.sources.filter(x=>/blocked/.test(x.shadow)).length;
const tt=Object.values(D.dbs).reduce((a,r)=>a+r.length,0);
s.innerHTML=`<h2>The picture in one screen</h2><p class="lead">Every program that fetches from the internet moves into one crawler service with four lanes, behind one egress gateway. Release v1.0 changes <b>where</b> the crawlers run and <b>what they may reach</b>; it keeps the databases and tables exactly as they are. v2 then separates the crawl data from the app data, step by step.</p>
<div class="grid g5">${[[n,'sources crawled (all lanes)'],[paid,'paid APIs (cost + key)'],[acc,'need a logged-in account'],[tt,'tables in the three crawl schemas'],[blk,'social sources blocked by server-only files']].map(([v,l])=>`<div class="card tile"><div class="n">${v}</div><div class="l">${l}</div></div>`).join('')}</div>
<h2>Lanes</h2><div class="grid g4">${Object.entries(D.lanes).map(([k,l])=>`<div class="card click" onclick="show('${k}')"><b><span class="lane-dot" style="background:${LC(l.color)}"></span>${l.title}</b>
<div class="muted" style="margin:4px 0 8px;font-size:13px">${esc(l.what)}</div><div class="chips"><span class="chip">${D.sources.filter(x=>x.lane===k).length} sources</span><span class="chip">${esc(l.size)}</span><span class="chip">owner ${esc(l.owner)}</span></div></div>`).join('')}</div>
<h2>Before and after</h2><div class="seg" id="ba">${['Today','v1.0 (this release)','v2 (DB separation)'].map((t,i)=>`<button data-i="${i}" class="${i?'':'on'}">${t}</button>`).join('')}</div><div id="arch" style="margin-top:14px"></div>`;
const A=[
`<div class="arch"><div class="zone"><div class="zl">Many hosts, open internet</div>${['Social pipeline on .68 / .200.15 (nohup, screen)','GDELT + SATP (host to confirm)','KeywordScout on .200.15 (systemd, VPN/Tor options)','ADS-B ingestor (started by hand)','Imagery (Docker on GeoInt host)'].map(x=>`<div class="box">${x}</div>`).join('')}</div>
<div class="mid">superuser<br>DB logins<br>→</div><div class="zone"><div class="zl">Production (same network)</div>${['shaktidb_social · news · flight (crawl + app tables mixed)','OpenSearch (crawler writes as admin)','GPU embedder, IndicTrans, SMTP, Twilio'].map(x=>`<div class="box">${x}</div>`).join('')}</div></div>
<div class="callout crit">Crawlers hold superuser passwords (two equal to their account names, G-69), reach the GPUs and the app databases, and keep logins and configs only on their servers (G-66).</div>`,
`<div class="arch"><div class="zone"><div class="zl">Crawler zone (internet-facing)</div><div class="box"><b>Egress gateway</b> · Squid + Unbound + Dante: strict allow-lists per lane; news on its own open-web port 3131; every refusal logged with its reason</div>
${Object.entries(D.lanes).map(([k,l])=>`<div class="box"><span class="lane-dot" style="background:${LC(l.color)}"></span><b>${l.title} lane</b> · container, kit runner, run ledger, secrets from files</div>`).join('')}</div>
<div class="mid">lane roles<br>(non-superuser,<br>own tables only)<br>→</div><div class="zone"><div class="zl">Production (unchanged)</div><div class="box">Same databases, same tables, same columns</div><div class="box">App work still in the crawler, dated exceptions E2/E3 (translation, embeddings, ADS-B alerts)</div></div></div>
<div class="callout good">Green = every lane works exactly as before: doc 14 §7 checklist and a write-rate verdict within ±30 %.</div>`,
`<div class="arch"><div class="zone"><div class="zl">Crawler zone</div><div class="box"><b>Egress gateway</b></div><div class="box"><b>Lanes</b> write only to the <b>landing DB</b> (same tables + envelope columns, 14-day buffer)</div></div>
<div class="mid">← pulled by<br>logical replication<br>(app side connects out)</div><div class="zone"><div class="zl">Air-gapped app zone</div><div class="box">App DBs: app tables + read-only copies of crawl tables</div><div class="box">App workers: translation, embeddings, OpenSearch, ADS-B rules/alerts</div><div class="box">Mail/SMS relay</div></div></div>
<div class="callout good">No credential or route from the crawler zone to the app side. See "Across the air gap".</div>`];
const sh=i=>{document.getElementById('arch').innerHTML=A[i];document.querySelectorAll('#ba button').forEach(b=>b.classList.toggle('on',+b.dataset.i===i))};
document.querySelectorAll('#ba button').forEach(b=>b.onclick=()=>sh(+b.dataset.i));sh(0)})();

/* ---------------- lane pages */
function sourceCard(x){const [st,sc]=statusOf(x.shadow);return `<div class="card click" onclick="openSource(${D.sources.indexOf(x)})">
<b>${esc(x.name)}</b><div class="chips">${badge(MET[x.m],'var(--ink2)')} ${badge(ACC[x.a][0],ACC[x.a][1])}</div>
<div class="muted" style="font-size:12.5px">${esc(x.provider)}</div><div style="margin-top:8px;font-size:12.5px">${badge(st,sc)}</div></div>`}
function openSource(i){const x=D.sources[i];const [st,sc]=statusOf(x.shadow);drawer(`<div class="muted" style="font-size:12px;text-transform:uppercase;letter-spacing:.05em"><span class="lane-dot" style="background:${laneColor(x.lane)}"></span>${D.lanes[x.lane].title} lane</div>
<h2 style="margin:4px 0 6px">${esc(x.name)}</h2><div class="chips">${badge(MET[x.m],'var(--ink2)')} ${badge(ACC[x.a][0],ACC[x.a][1])} ${badge(st,sc)}</div>
<dl class="kv"><dt>Provider</dt><dd>${esc(x.provider)}</dd><dt>How it collects</dt><dd>${esc(x.how)}</dd><dt>Internet hosts</dt><dd>${x.hosts.map(h=>`<span class="chip k">${esc(h)}</span>`).join(' ')}</dd>
<dt>Schedule</dt><dd>${esc(x.sched)}</dd><dt>Credentials (names)</dt><dd>${x.cred.map(h=>`<span class="chip k">${esc(h)}</span>`).join(' ')}</dd>
<dt>Writes to</dt><dd>${x.tables.map(tlink).join(' ')||'—'}</dd><dt>Dedupe key</dt><dd class="mono">${esc(x.key)}</dd><dt>Main fields</dt><dd>${esc(x.fields)}</dd>
${x.risk?`<dt>Watch out</dt><dd>${esc(x.risk)}</dd>`:''}<dt>Shadow run 01/12</dt><dd>${esc(x.shadow)}</dd></dl>
<h3>Credentials: today → after</h3><table><tr><th>Today</th><th>v1.0</th></tr><tr><td>${x.lane==='social'?'per-folder .env / config.json / session files on the social server; not in git; never rotated':'env files or inline defaults on the host; some committed in the past (G-51/G-54); never rotated'}</td>
<td>one SOPS-encrypted file per lane, decrypted to tmpfs at deploy, mounted read-only at /run/secrets; the kit gives each feed only its declared files and redacts values from logs; rotate quarterly and when people leave${x.a==='paid'?'; budget alert on the provider':''}</td></tr></table>`)}
function openTable(t){const hits=tableIndex[t];if(!hits)return;let h='';hits.forEach(([db,r])=>{const [cl,cc]=CLS[r.c];const writers=D.sources.filter(s=>s.tables.includes(t)).map(s=>s.name);
h+=`<div class="muted" style="font-size:12px">${esc(db)}</div><h2 style="margin:4px 0 6px" class="mono">${esc(t)}</h2><div class="chips">${badge(cl,cc)} <span class="chip">${r.cols.length} columns</span></div>
<dl class="kv"><dt>Primary key</dt><dd class="mono">${esc(r.pk.join(', ')||'none')}</dd><dt>Unique</dt><dd class="mono">${keyCell(r)}</dd><dt>Written by</dt><dd>${writers.map(esc).join(', ')||'<span class="muted">see class</span>'}</dd></dl>
<table><thead><tr><th>Column</th><th>Type</th></tr></thead><tbody>${r.cols.map(([c,ty])=>`<tr><td class="mono">${esc(c)}</td><td class="mono muted">${esc(ty)}</td></tr>`).join('')}</tbody></table>`});drawer(h)}
['social','news','adsb','imagery'].forEach(l=>{const s=document.getElementById(l),L=D.lanes[l],xs=D.sources.filter(x=>x.lane===l);
const flows={social:['Scrape (22 in parallel, 35 min cap)','DB cleaning triggers','Ingest (mapping/*.json → tables)','Detect language','Translate (IndicTrans)','Embed + FAISS'],
news:['Download GDELT 15-min files','COPY-load events / mentions / GKG','Scrape every article URL (open web)','Publication dates','Retry pass','OpenSearch indexing (app work)'],
adsb:['Poll 5 sources (5–90 s)','Cross-source dedupe (5 s window)','Upsert live (tactical_flights)','Sample history (15 s)','Rules, MIL, geofences','Alerts e-mail / SMS (app work)'],
imagery:['Schedule per feed','Fetch (Overpass / NASA)','Process','Deliver by HTTP push to the app','Ledger: runs, retries, dead letters']}[l];
s.innerHTML=`<h2><span class="lane-dot" style="background:${LC(L.color)}"></span>${L.title} lane</h2><p class="lead">${esc(L.what)}. Data lands in <span class="mono">${esc(L.db)}</span> (${esc(L.size)}). Runs today on ${esc(L.where)}; owner ${esc(L.owner)}.</p>
<div class="flow">${flows.map((f,i)=>`${i?'<div class="ar">→</div>':''}<div class="st"><b>${i+1}</b><span>${esc(f)}</span></div>`).join('')}</div>
<p class="muted" style="font-size:12.5px">Shared parts: ${esc(L.shared)}</p>
<div class="filters"><input placeholder="Search sources, hosts, tables…" oninput="filt('${l}',this.value,null)"><div class="seg" id="acc-${l}">${[['all','All'],['paid','Paid'],['free','Free'],['account','Account']].map(([k,t],i)=>`<button class="${i?'':'on'}" onclick="filt('${l}',null,'${k}')">${t}</button>`).join('')}</div>
<div class="seg" id="view-${l}"><button class="on" onclick="view('${l}','cards')">Cards</button><button onclick="view('${l}','table')">Table</button></div></div>
<div id="list-${l}"></div>`;filt(l,'','all')});
function filt(l,q,a){FS[l]=FS[l]||{q:'',a:'all',v:'cards'};if(q!==null)FS[l].q=q.toLowerCase();if(a!==null){FS[l].a=a;document.querySelectorAll(`#acc-${l} button`).forEach(b=>b.classList.toggle('on',b.getAttribute('onclick').includes(`'${a}'`)))}render(l)}
function view(l,v){FS[l].v=v;document.querySelectorAll(`#view-${l} button`).forEach(b=>b.classList.toggle('on',b.textContent.toLowerCase()===v));render(l)}
function render(l){const f=FS[l];const xs=D.sources.filter(x=>x.lane===l&&(f.a==='all'||x.a===f.a)&&(!f.q||JSON.stringify(x).toLowerCase().includes(f.q)));const el=document.getElementById('list-'+l);
if(f.v==='cards')el.innerHTML=`<div class="grid g3">${xs.map(sourceCard).join('')||'<p class="muted">No match.</p>'}</div>`;
else el.innerHTML=`<table><thead><tr><th>Source</th><th>Method</th><th>Access</th><th>Credentials</th><th>Tables</th><th>Dedupe key</th><th>Schedule</th><th>Shadow 01/12</th></tr></thead><tbody>${xs.map(x=>{const [st,sc]=statusOf(x.shadow);return `<tr class="click" onclick="openSource(${D.sources.indexOf(x)})"><td><b>${esc(x.name)}</b></td><td>${MET[x.m]}</td><td>${badge(ACC[x.a][0],ACC[x.a][1])}</td><td class="mono">${x.cred.map(esc).join('<br>')}</td><td class="mono">${x.tables.map(esc).join('<br>')}</td><td class="mono">${esc(x.key)}</td><td>${esc(x.sched)}</td><td>${badge(st,sc)}</td></tr>`}).join('')}</tbody></table>`}

/* ---------------- databases */
(function(){const s=document.getElementById('db');const dbs=Object.keys(D.dbs);
const max=Math.max(...dbs.map(d=>D.dbs[d].length));const order=['crawl','derived','app','junk','unknown'];
s.innerHTML=`<h2>What is in the three crawl schemas today</h2><p class="lead">Crawl tables sit next to app tables, analytics and leftover backups in the same schemas. That mix is what v2 untangles. Classes come from the code (who writes the table) and the names; "owner unknown" needs an answer from the team.</p>
<div class="legend">${order.map(c=>`<span><i style="background:${CLS[c][1]}"></i>${CLS[c][0]}</span>`).join('')}</div>
<div class="bars">${dbs.map(d=>{const cnt=order.map(c=>[c,D.dbs[d].filter(r=>r.c===c).length]).filter(x=>x[1]);return `<div class="row"><div class="mono" style="font-size:12.5px">${esc(d)} <span class="muted">(${D.dbs[d].length})</span></div><div class="track" style="width:${D.dbs[d].length/max*100}%">${cnt.map(([c,v])=>`<div class="seg2" data-tip="${CLS[c][0]}: ${v} tables" style="flex:${v};background:${CLS[c][1]}"></div>`).join('')}</div></div>`}).join('')}</div>
<h2>Table explorer</h2><div class="filters"><select id="dbsel">${dbs.map(d=>`<option>${esc(d)}</option>`).join('')}</select><select id="clsel"><option value="">all classes</option>${order.map(c=>`<option value="${c}">${CLS[c][0]}</option>`).join('')}</select><input id="tq" placeholder="table or column name…"><label class="muted"><input type="checkbox" id="nokey"> no unique key only</label></div><div id="tlist"></div>`;
const r=()=>{const d=dbsel.value,c=clsel.value,q=tq.value.toLowerCase(),nk=nokey.checked;const rows=D.dbs[d].filter(x=>(!c||x.c===c)&&(!q||x.t.toLowerCase().includes(q)||x.cols.some(([n])=>n.toLowerCase().includes(q)))&&(!nk||(!x.uq.length&&(x.pk.length<=1&&/^id$/.test(x.pk[0]||'id')))));
tlist.innerHTML=`<table><thead><tr><th>Table</th><th>Class</th><th>Columns</th><th>Primary key</th><th>Unique keys</th></tr></thead><tbody>${rows.map(x=>`<tr class="click" onclick="openTable('${esc(x.t)}')"><td class="mono">${esc(x.t)}</td><td>${badge(SHORT[x.c],CLS[x.c][1])}</td><td>${x.cols.length}</td><td class="mono">${esc(x.pk.join(', '))}</td><td class="mono">${keyCell(x)}</td></tr>`).join('')}</tbody></table><p class="muted" style="font-size:12px">${rows.length} tables. Click a row for its columns and types.</p>`};
[dbsel,clsel,tq,nokey].forEach(e=>e.oninput=r);r()})();

/* ---------------- across the air gap */
document.getElementById('gap').innerHTML=`<h2>How crawl data reaches the air-gapped side (v2)</h2>
<p class="lead">After separation the crawlers write into a <b>landing database</b> in the crawler zone. The app side <b>pulls</b> from it. Nothing in the internet zone ever holds a password or a route into the secure side.</p>
<div class="flow"><div class="st"><b>Lane</b><span>writes landing (same tables + envelope)</span></div><div class="ar">→</div><div class="st"><b>Landing DB</b><span>crawler zone, 14-day buffer, publication per lane</span></div><div class="ar">←</div><div class="st"><b>Subscription</b><span>app DB connects out (one firewall rule secure → DMZ:5432)</span></div><div class="ar">→</div><div class="st"><b>App DB</b><span>read-only copies of crawl tables + app tables</span></div><div class="ar">→</div><div class="st"><b>App workers</b><span>translate, embed, index, ADS-B rules + alerts</span></div></div>
<h3>Options compared</h3><table><thead><tr><th>Option</th><th>Who connects</th><th>Latency</th><th>Verdict</th></tr></thead><tbody>
<tr><td><b>Postgres logical replication</b></td><td>the app side (subscriber pulls)</td><td>seconds</td><td>${badge('Chosen','var(--good)')} native, per table, inserts/updates/deletes, resumes from its slot, no code</td></tr>
<tr><td>Batch export (COPY → Parquet + manifest + checksum)</td><td>a transfer service or a data diode</td><td>minutes–hours</td><td>${badge('Fallback','var(--warn)')} if a hardware diode is mandated; also for OpenSearch</td></tr>
<tr><td>Kafka + MirrorMaker</td><td>either</td><td>seconds</td><td>${badge('Not needed','var(--ink2)')} more moving parts than the problem</td></tr></tbody></table>
<h3>Should the structure be the same?</h3><p>Yes: <b>same tables, same columns</b>, so no app query changes. Six envelope columns are added on the landing side:</p>
<table><thead><tr><th>Column</th><th>Why</th></tr></thead><tbody>${[['_ingest_seq','monotonic watermark per table: lag and gap checks'],['_collected_at','when the crawler fetched it (not when the source says it was published)'],['_lane, _feed','who wrote it (also the DB session name, PGAPPNAME)'],['_run_id','the kit run that produced it → its log and its egress record'],['_content_hash','sha256 of the normalised payload: dedupe and change detection'],['_schema_version','which mapping produced the row']].map(([a,b])=>`<tr><td class="mono">${a}</td><td>${b}</td></tr>`).join('')}</tbody></table>
<h3>Known limits</h3><ul><li>DDL is not replicated → schema changes become versioned migrations (landing first, then the app copy), generated from the live catalog.</li><li>Every replicated table needs a primary key: the few without one are test/backup tables (archive them).</li><li>No initial copy of the big history (GKG 178 GB, flight history 60 GB): the subscription starts at the cutover, the app DB already has the past.</li><li>ADS-B live (5 s refresh) is measured in the parallel run before its switch.</li><li>ShaktiDB 18.4: <span class="mono">wal_level=logical</span> and publications to be confirmed with the DB owner.</li></ul>
<h3>Strangler steps</h3><table><thead><tr><th>Step</th><th>What</th><th>Done when</th><th>Rollback</th></tr></thead><tbody>${[
['S0','v1.0: separated, same DBs, lane roles + owner group','doc 14 §7 green per lane','old hosts kept 2 weeks'],
['S1','Classify every table (this page), archive backups/tests after DBA approval','table map signed by owners','restore from dump'],
['S2','Landing DB: live DDL + envelope + real dedupe keys; lane roles move there','schema diff = envelope only','drop landing'],
['S3','Per lane, parallel run: landing → subscription → <table>_v2 copies, old direct write continues; compare 7 days','diff < 0.5 %, lag p99 < 30 s (ADS-B) / 5 min','stop subscription'],
['S4','Per lane switch: subscription feeds the real tables, direct write stops','24 h green','re-enable the lane role (kept 2 weeks)'],
['S5','Move app tables out of crawl schemas, compatibility views','app code off the views','views stay'],
['S6','No route crawler → app DBs, superusers retired, passwords rotated','network test + role audit','—']].map(r=>`<tr>${r.map((c,i)=>`<td${i?'':' class="mono"'}>${esc(c)}</td>`).join('')}</tr>`).join('')}</tbody></table>
<p class="muted">Lane order: SATP → GDELT → Social (after its server-only files are in git) → ADS-B (latency, last) → Imagery. Full plan: <span class="mono">docs/DB_SEPARATION_PLAN.md</span> on branch <span class="mono">v2/db-separation</span>.</p>`;

/* ---------------- failures and dedupe */
document.getElementById('fail').innerHTML=`<h2>Failures: today vs this release</h2><table><thead><tr><th>Concern</th><th>Today</th><th>v1.0</th></tr></thead><tbody>${[
['Who restarts a crash','nohup / screen / by hand; a dead process stays dead','the kit supervises: restart with backoff, restart budget per hour, crash-loop pause, run ledger per feed'],
['How you see a failure','log files on each server; social monitor e-mails; several silent outages (satp-v1 unindexed 2.5 months, social index 6–8 days behind)','/status per lane, Prometheus metrics, Grafana; freshness alert per table; "ran OK but 0 rows" alert (seen in shadow: social said OK with nothing collected)'],
['Network refusals','none (open internet)','every refusal logged with its rule (ERR_FC_*), sent to the crawler in X-Fortress-Deny, counted per run; capacity refusals retried, policy refusals stay pending and are reviewed daily (denial_report.py)'],
['Wrong target','hardcoded production defaults in code (G-54, G-67)','env_alias forces every DB name to the lane setting; the shadow guard refuses any test run that could reach production'],
['Schema drift','start-up DDL on every run, as superuser','lane role + owner group (works as before); v2: versioned migrations only'],
['Logins expiring','noticed when data stops','session files in a persistent volume; per-source freshness alert names the source']].map(r=>`<tr><td><b>${esc(r[0])}</b></td><td>${esc(r[1])}</td><td>${esc(r[2])}</td></tr>`).join('')}</tbody></table>
<h2>Deduplication</h2><table><thead><tr><th>Where</th><th>Today</th><th>Release / v2</th></tr></thead><tbody>${[
['Social posts','unique keys per table; ingest re-reads accumulated JSON files every cycle and relies on ON CONFLICT DO NOTHING/UPDATE; several keys include the keyword (one post per keyword); mastodon_posts and baidu_images have no natural key','v1.0 unchanged; v2: post key + post_keywords link table, _content_hash, keys added where missing'],
['GDELT','once per 15-min file (gdelt_processed_files); events/GKG by id; mentions only by surrogate id; articles unique by URL','v2: mentions key (event, url, time); _content_hash across scraped, trusted and ACLED articles'],
['ADS-B','in memory: 5 s cross-source window (ADSB > OpenSky > FR24); live table keyed by hex; history has no natural key; alerts deduped 6 h','v2: history key (hex, timestamp, source)'],
['SATP','natural keys (date + country + hash/headline, url); checkpoint state','unchanged'],
['Imagery','own ledger per feed + request id','unchanged']].map(r=>`<tr><td><b>${esc(r[0])}</b></td><td>${esc(r[1])}</td><td>${esc(r[2])}</td></tr>`).join('')}</tbody></table>
<p class="muted">Use the "no unique key only" filter in Databases & tables to list every table that can take duplicates today.</p>`;

/* ---------------- credentials */
(function(){const rows=D.sources.filter(x=>x.cred.some(c=>!/^\(none/.test(c)));document.getElementById('cred').innerHTML=`<h2>Keys and logins</h2>
<p class="lead">${rows.length} sources need a key, a token, a cookie or a logged-in session. Today none is rotated, most live in files beside the code on the crawler servers, and the two shared DB passwords equal their account names (G-69).</p>
<table><thead><tr><th>Source</th><th>Lane</th><th>Access</th><th>Credential (names only)</th><th>Where today</th></tr></thead><tbody>${rows.map(x=>`<tr class="click" onclick="openSource(${D.sources.indexOf(x)})"><td><b>${esc(x.name)}</b></td><td><span class="lane-dot" style="background:${laneColor(x.lane)}"></span>${D.lanes[x.lane].title}</td><td>${badge(ACC[x.a][0],ACC[x.a][1])}</td><td class="mono">${x.cred.map(esc).join('<br>')}</td><td>${x.lane==='social'?'.env / config / session file on the social server':'env file / host config'}</td></tr>`).join('')}</tbody></table>
<h2>After (v1.0)</h2><ol class="steps"><li>One SOPS-encrypted secrets file per lane in the deploy repo; decrypted to tmpfs on the crawler host at deploy.</li><li>Mounted read-only at <span class="mono">/run/secrets</span>; the kit hands each feed only the files it declares, and redacts the values from every log line.</li><li>Logins (Telegram, WhatsApp, Instagram, X, Discord, Element, Pinterest) live in an encrypted <span class="mono">social-state</span> volume, copied once from the social server (CUTOVER_FILES.md).</li><li>Rotation: DB passwords now (G-69), then quarterly and on staff change; paid keys get a spend alert.</li><li><span class="mono">gitleaks</span> + an exact-value scan before every push.</li></ol>`})();

/* ---------------- services map */
(function(){const ext={};D.sources.forEach(x=>x.hosts.forEach(h=>{(ext[h]=ext[h]||[]).push(x)}));
const internal=[['PostgreSQL news / gdelt','10.10.180.241:13355','GDELT, SATP, trusted, KeywordScout','lane role collector_news (non-superuser)','landing DB (v2)'],['PostgreSQL social','10.10.180.241:13366','social pipeline + monitor','collector_social + owner group, crawler tables only','landing DB (v2)'],['PostgreSQL flight','10.10.180.241:13388','ADS-B ingestor','collector_adsb + owner group','landing DB (v2)'],['OpenSearch','10.10.180.241:9200','GDELT indexer, social/SATP sync (as admin)','unchanged in v1.0 (direct-only feed)','app-side indexer'],['BGE-M3 embedder (GPU)','192.168.200.22:11450','social embed stage, GDELT/OpenSearch','fails harmlessly in the crawler; app-side job (G-68)','app side'],['IndicTrans / translate service','social server :8048 / .68:8200','social translation','app-side job (G-68)','app side'],['SMTP','external','pipeline alerts, ADS-B alerts','mail relay; only the relay holds the password','relay'],['Twilio SMS','api.twilio.com','ADS-B alerts','relay','relay'],['Log archive (SSH)','10.10.180.68','GDELT, SATP','off (LOG_ARCHIVE_ENABLED=0); logs to Loki','Loki']];
document.getElementById('svc').innerHTML=`<h2>Internal services the crawlers use</h2><table><thead><tr><th>Service</th><th>Address</th><th>Used by</th><th>v1.0</th><th>v2</th></tr></thead><tbody>${internal.map(r=>`<tr>${r.map((c,i)=>`<td${i==1?' class="mono"':''}>${i?esc(c):'<b>'+esc(c)+'</b>'}</td>`).join('')}</tr>`).join('')}</tbody></table>
<h2>External hosts by lane</h2><div class="grid g4">${Object.keys(D.lanes).map(l=>{const hs=[...new Set(D.sources.filter(x=>x.lane===l).flatMap(x=>x.hosts))];return `<div class="card"><b><span class="lane-dot" style="background:${laneColor(l)}"></span>${D.lanes[l].title}</b> <span class="muted">· ${hs.length} hosts</span><div class="chips" style="margin-top:8px">${hs.map(h=>`<span class="chip k">${esc(h)}</span>`).join('')}</div></div>`}).join('')}</div>
<p class="muted">Gateway policy: social, ADS-B and imagery may reach only their allow-list on port 3128 (WARP/SOCKS for Baidu and Telegram); news uses the open-web port 3131 with internal ranges, IP literals and a blocklist refused. Approved by the lead 01/12/2026 on the condition that nothing is lost silently.</p>`})();

show((location.hash||'#overview').slice(1));
</script></body></html>
"""

if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    build(sys.argv[1], sys.argv[2])
