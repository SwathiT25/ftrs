import asyncio
import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus, urlparse

from playwright.async_api import async_playwright


CONFIG_FILE = Path("config.json")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("youtube-crawler")


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def load_config():
    with CONFIG_FILE.open("r", encoding="utf-8") as f:
        config = json.load(f)

    config.setdefault("keywords", [])
    config.setdefault("channels", [])
    config.setdefault("max_scrolls_per_target", 5)
    config.setdefault("scroll_wait_ms", 2500)
    config.setdefault("initial_wait_ms", 4000)
    config.setdefault("database", "youtube_videos.db")
    config.setdefault("browser_profile", "youtube_browser_profile")
    config.setdefault("headless", False)
    config.setdefault("export_jsonl", "youtube_videos.jsonl")

    config["max_scrolls_per_target"] = max(
        0, int(config["max_scrolls_per_target"])
    )
    config["scroll_wait_ms"] = max(
        500, int(config["scroll_wait_ms"])
    )
    config["initial_wait_ms"] = max(
        500, int(config["initial_wait_ms"])
    )
    return config


def normalize_channel(value):
    """Accept @channel, channel name, or a YouTube channel URL."""
    value = value.strip()

    if value.startswith("@"):
        value = value[1:]

    if "://" in value:
        parsed = urlparse(value)

        if parsed.hostname not in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
            raise ValueError(f"Unsupported channel host: {parsed.hostname}")

        path = parsed.path.strip("/")
        if path.startswith("@"):
            channel = path.split("/")[0]
        else:
            parts = path.split("/")
            channel = parts[1] if parts[0] in {"channel", "c", "user"} and len(parts) > 1 else parts[0]
    else:
        channel = value.strip("/")

    return channel


def build_targets(config):
    targets = []

    for keyword in config["keywords"]:
        keyword = keyword.strip()
        if keyword:
            targets.append({
                "type": "keyword",
                "value": keyword,
                "url": (
                    "https://www.youtube.com/results?search_query="
                    + quote_plus(keyword)
                    + "&sp=CAI%253D"  # Sort by upload date for fresh results
                ),
            })

    seen_channels = set()

    for value in config["channels"]:
        channel = normalize_channel(value)
        key = channel.lower()

        if key in seen_channels:
            continue

        seen_channels.add(key)
        
        # Format channel videos tab URL
        channel_path = f"@{channel}" if not channel.startswith("@") else channel
        targets.append({
            "type": "channel",
            "value": channel,
            "url": f"https://www.youtube.com/{channel_path}/videos",
        })

    return targets


def connect_db(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)

    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row

    con.execute("PRAGMA busy_timeout = 5000")
    con.execute("PRAGMA journal_mode = WAL")

    con.executescript("""
        CREATE TABLE IF NOT EXISTS videos (
            video_id TEXT PRIMARY KEY,
            channel TEXT,
            title TEXT,
            description TEXT,
            video_url TEXT NOT NULL,
            media_url TEXT,
            posted_at TEXT,
            collected_at TEXT NOT NULL,
            source_type TEXT NOT NULL,
            source_value TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_videos_channel
            ON videos(channel);

        CREATE INDEX IF NOT EXISTS idx_videos_posted_at
            ON videos(posted_at);

        CREATE TABLE IF NOT EXISTS crawl_jobs (
            target_type TEXT NOT NULL,
            target_value TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            started_at TEXT,
            finished_at TEXT,
            posts_seen INTEGER NOT NULL DEFAULT 0,
            posts_inserted INTEGER NOT NULL DEFAULT 0,
            error_message TEXT,
            PRIMARY KEY (target_type, target_value)
        );
    """)

    con.commit()
    return con


def start_job(con, target):
    con.execute("""
        INSERT INTO crawl_jobs (
            target_type, target_value, status, started_at,
            finished_at, posts_seen, posts_inserted, error_message
        )
        VALUES (?, ?, 'running', ?, NULL, 0, 0, NULL)
        ON CONFLICT(target_type, target_value) DO UPDATE SET
            status = 'running',
            started_at = excluded.started_at,
            finished_at = NULL,
            posts_seen = 0,
            posts_inserted = 0,
            error_message = NULL
    """, (target["type"], target["value"], utc_now()))
    con.commit()


def finish_job(con, target, status, seen, inserted, error=None):
    con.execute("""
        UPDATE crawl_jobs
        SET status = ?,
            finished_at = ?,
            posts_seen = ?,
            posts_inserted = ?,
            error_message = ?
        WHERE target_type = ? AND target_value = ?
    """, (
        status, utc_now(), seen, inserted, error,
        target["type"], target["value"]
    ))
    con.commit()


# async def extract_visible_videos(page):
#     """
#     Extract video items from YouTube's rendered DOM layout (search results and channel feeds).
#     """
#     return await page.locator(
#         "ytd-video-renderer, ytd-rich-item-renderer, ytd-grid-video-renderer"
#     ).evaluate_all("""
#         elements => {
#             const results = [];
#             const seen = new Set();

#             for (const el of elements) {
#                 const link = el.querySelector('a#video-title, a[href*="/watch?v="]');
#                 if (!link) continue;

#                 const href = link.getAttribute('href') || '';
#                 const match = href.match(/v=([a-zA-Z0-9_-]+)/);
#                 if (!match) continue;

#                 const videoId = match[1];
#                 if (seen.has(videoId)) continue;
#                 seen.add(videoId);

#                 const title = (
#                     link.getAttribute('title') || 
#                     link.innerText || 
#                     ""
#                 ).trim();

#                 const channelEl = el.querySelector('ytd-channel-name, #channel-name, a.yt-simple-endpoint[href*="/@"]');
#                 const channel = channelEl ? channelEl.innerText.trim() : null;

#                 const imgEl = el.querySelector('img#img, ytd-thumbnail img');
#                 const mediaUrl = imgEl ? (imgEl.getAttribute('src') || imgEl.getAttribute('data-src')) : null;

#                 const metaEl = el.querySelector('#metadata-line, .metadata-snippet-text, span.inline-metadata-item:last-child');
#                 const postedAt = metaEl ? metaEl.innerText.trim() : null;

#                 const descEl = el.querySelector('#description-text, .metadata-snippet-text');
#                 const description = descEl ? descEl.innerText.trim() : null;

#                 const videoUrl = new URL(href, location.origin).href.split("&")[0];

#                 results.push({
#                     video_id: videoId,
#                     channel: channel || null,
#                     title: title || null,
#                     description: description || null,
#                     video_url: videoUrl,
#                     media_url: mediaUrl || null,
#                     posted_at: postedAt || null
#                 });
#             }

#             return results;
#         }
#     """)

# async def extract_visible_videos(page):
#     """
#     Extract video items and descriptions from YouTube's rendered DOM layout.
#     """
#     return await page.locator(
#         "ytd-video-renderer, ytd-rich-item-renderer, ytd-grid-video-renderer"
#     ).evaluate_all("""
#         elements => {
#             const results = [];
#             const seen = new Set();

#             for (const el of elements) {
#                 const link = el.querySelector('a#video-title, a[href*="/watch?v="]');
#                 if (!link) continue;

#                 const href = link.getAttribute('href') || '';
#                 const match = href.match(/v=([a-zA-Z0-9_-]+)/);
#                 if (!match) continue;

#                 const videoId = match[1];
#                 if (seen.has(videoId)) continue;
#                 seen.add(videoId);

#                 const title = (
#                     link.getAttribute('title') || 
#                     link.innerText || 
#                     ""
#                 ).trim();

#                 const channelEl = el.querySelector('ytd-channel-name, #channel-name, a.yt-simple-endpoint[href*="/@"]');
#                 const channel = channelEl ? channelEl.innerText.trim() : null;

#                 const imgEl = el.querySelector('img#img, ytd-thumbnail img');
#                 const mediaUrl = imgEl ? (imgEl.getAttribute('src') || imgEl.getAttribute('data-src')) : null;

#                 const metaEl = el.querySelector('#metadata-line, span.inline-metadata-item:last-child');
#                 const postedAt = metaEl ? metaEl.innerText.trim() : null;

#                 // Robust description selectors for search snippets and video feeds
#                 const descEl = el.querySelector('#description-text, .metadata-snippet-text, span.metadata-snippet-text, yt-formatted-string#description, span.ytd-video-meta-block');
#                 const description = descEl ? descEl.innerText.trim() : null;

#                 const videoUrl = new URL(href, location.origin).href.split("&")[0];

#                 results.push({
#                     video_id: videoId,
#                     channel: channel || null,
#                     title: title || null,
#                     description: description || null,
#                     video_url: videoUrl,
#                     media_url: mediaUrl || null,
#                     posted_at: postedAt || null
#                 });
#             }

#             return results;
#         }
#     """)

async def extract_visible_videos(page):
    """
    Extract video items, titles, descriptions, and metadata from YouTube's DOM.
    """
    return await page.locator(
        "ytd-video-renderer, ytd-rich-item-renderer, ytd-grid-video-renderer"
    ).evaluate_all("""
        elements => {
            const results = [];
            const seen = new Set();

            for (const el of elements) {
                const link = el.querySelector('a#video-title, a[href*="/watch?v="]');
                if (!link) continue;

                const href = link.getAttribute('href') || '';
                const match = href.match(/v=([a-zA-Z0-9_-]+)/);
                if (!match) continue;

                const videoId = match[1];
                if (seen.has(videoId)) continue;
                seen.add(videoId);

                // Robust title extraction handling nested elements & aria-labels
                const titleEl = el.querySelector('#video-title, yt-formatted-string.ytd-video-renderer');
                const title = (
                    (titleEl && titleEl.innerText) ||
                    link.getAttribute('title') || 
                    link.getAttribute('aria-label') ||
                    link.innerText || 
                    ""
                ).trim();

                const channelEl = el.querySelector('ytd-channel-name, #channel-name, a.yt-simple-endpoint[href*="/@"]');
                const channel = channelEl ? channelEl.innerText.trim().replace(/\\s+/g, ' ') : null;

                const imgEl = el.querySelector('img#img, ytd-thumbnail img');
                const mediaUrl = imgEl ? (imgEl.getAttribute('src') || imgEl.getAttribute('data-src')) : null;

                const metaEl = el.querySelector('#metadata-line, span.inline-metadata-item:last-child');
                const postedAt = metaEl ? metaEl.innerText.trim() : null;

                // Expanded description selectors
                const descEl = el.querySelector('#description-text, .metadata-snippet-text, span.metadata-snippet-text, yt-formatted-string#description, #detailed-metadata');
                const description = descEl ? descEl.innerText.trim() : null;

                const videoUrl = new URL(href, location.origin).href.split("&")[0];

                results.push({
                    video_id: videoId,
                    channel: channel || null,
                    title: title || null,
                    description: description || null,
                    video_url: videoUrl,
                    media_url: mediaUrl || null,
                    posted_at: postedAt || null
                });
            }

            return results;
        }
    """)

def store_videos(con, rows, target):
    inserted = 0
    now = utc_now()

    for row in rows:
        video_id = row.get("video_id")
        video_url = row.get("video_url")

        if not video_id or not video_url:
            continue

        cursor = con.execute("""
            INSERT OR IGNORE INTO videos (
                video_id, channel, title, description, video_url, media_url,
                posted_at, collected_at, source_type, source_value
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            video_id,
            row.get("channel"),
            row.get("title"),
            row.get("description"),
            video_url,
            row.get("media_url"),
            row.get("posted_at"),
            now,
            target["type"],
            target["value"],
        ))

        inserted += cursor.rowcount

    con.commit()
    return inserted


async def crawl_target(page, con, target, config):
    label = f'{target["type"]}: {target["value"]}'
    log.info("Starting %s", label)

    start_job(con, target)
    seen_ids = set()
    inserted_total = 0
    status = "completed"
    error = None

    try:
        response = await page.goto(
            target["url"],
            wait_until="domcontentloaded",
            timeout=60000,
        )

        if response and response.status >= 400:
            raise RuntimeError(f"YouTube returned HTTP {response.status}")

        await page.wait_for_timeout(config["initial_wait_ms"])

        for scroll_number in range(
            config["max_scrolls_per_target"] + 1
        ):
            rows = await extract_visible_videos(page)
            fresh_rows = []

            for row in rows:
                video_id = row.get("video_id")
                if video_id and video_id not in seen_ids:
                    seen_ids.add(video_id)
                    fresh_rows.append(row)

            inserted = store_videos(con, fresh_rows, target)
            inserted_total += inserted

            log.info(
                "%s | pass %d | visible %d | new IDs %d | inserted %d",
                label,
                scroll_number + 1,
                len(rows),
                len(fresh_rows),
                inserted,
            )

            if scroll_number >= config["max_scrolls_per_target"]:
                break

            # Scroll down to trigger YouTube's infinite lazy loading
            await page.evaluate("window.scrollBy(0, 1000)")
            await page.wait_for_timeout(config["scroll_wait_ms"])

        log.info(
            "Finished %s: %d unique IDs, %d inserted",
            label, len(seen_ids), inserted_total
        )

    except Exception as exc:
        status = "failed"
        error = str(exc)[:1000]
        log.exception("Failed target %s", label)

    finally:
        finish_job(
            con,
            target,
            status,
            len(seen_ids),
            inserted_total,
            error,
        )

    return status


def export_jsonl(con, output_path):
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    rows = con.execute("""
        SELECT video_id, channel, title, description, video_url, media_url,
               posted_at, collected_at, source_type, source_value
        FROM videos
        ORDER BY collected_at, video_id
    """).fetchall()

    with output.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(
                json.dumps(dict(row), ensure_ascii=False) + "\n"
            )

    return len(rows)


async def main():
    config = load_config()
    targets = build_targets(config)

    if not targets:
        raise SystemExit(
            "No targets configured. Add keywords or channels to config.json."
        )

    con = connect_db(config["database"])

    try:
        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(
                config["browser_profile"],
                headless=bool(config["headless"]),
                viewport={"width": 1440, "height": 1000},
            )

            try:
                page = (
                    context.pages[0]
                    if context.pages
                    else await context.new_page()
                )

                completed = 0
                failed = 0

                for target in targets:
                    result = await crawl_target(
                        page, con, target, config
                    )

                    if result == "completed":
                        completed += 1
                    else:
                        failed += 1

                total_exported = export_jsonl(
                    con, config["export_jsonl"]
                )

                total = con.execute(
                    "SELECT COUNT(*) FROM videos"
                ).fetchone()[0]

                print("\nYouTube crawl run finished.")
                print(f"Targets completed: {completed}")
                print(f"Targets failed: {failed}")
                print(f"Unique videos in database: {total}")
                print(f"Videos exported to JSONL: {total_exported}")
                print(f"SQLite database: {config['database']}")
                print(f"JSONL export: {config['export_jsonl']}")

            finally:
                await context.close()

    finally:
        con.close()


if __name__ == "__main__":
    asyncio.run(main())