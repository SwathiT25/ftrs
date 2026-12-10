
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
log = logging.getLogger("reddit-crawler")


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def load_config():
    with CONFIG_FILE.open("r", encoding="utf-8") as f:
        config = json.load(f)

    config.setdefault("keywords", [])
    config.setdefault("subreddits", [])
    config.setdefault("max_scrolls_per_target", 5)
    config.setdefault("scroll_wait_ms", 2000)
    config.setdefault("initial_wait_ms", 4000)
    config.setdefault("database", "reddit_posts.db")
    config.setdefault("browser_profile", "reddit_browser_profile")
    config.setdefault("headless", False)
    config.setdefault("export_jsonl", "reddit_posts.jsonl")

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


def normalize_subreddit(value):
    """Accept r/name, name, or a Reddit subreddit URL."""
    value = value.strip()

    if "://" in value:
        parsed = urlparse(value)

        if parsed.hostname not in {
            "reddit.com",
            "www.reddit.com",
            "old.reddit.com",
        }:
            raise ValueError(
                f"Unsupported subreddit host: {parsed.hostname}"
            )

        match = re.match(r"^/r/([A-Za-z0-9_]+)/?", parsed.path)
        if not match:
            raise ValueError(f"Invalid subreddit URL: {value}")

        name = match.group(1)
    else:
        name = value.strip("/")

        if name.lower().startswith("r/"):
            name = name[2:]

    if not re.fullmatch(r"[A-Za-z0-9_]{1,21}", name):
        raise ValueError(f"Invalid subreddit: {value}")

    return name


def build_targets(config):
    targets = []

    seen_keywords = set()

    for keyword in config["keywords"]:
        keyword = str(keyword).strip()

        if not keyword or keyword.lower() in seen_keywords:
            continue

        seen_keywords.add(keyword.lower())
        targets.append({
            "type": "keyword",
            "value": keyword,
            "url": (
                "https://www.reddit.com/search/"
                f"?q={quote_plus(keyword)}&type=posts"
            ),
        })

    seen_subreddits = set()

    for value in config["subreddits"]:
        name = normalize_subreddit(value)

        if name.lower() in seen_subreddits:
            continue

        seen_subreddits.add(name.lower())
        targets.append({
            "type": "subreddit",
            "value": name,
            "url": f"https://www.reddit.com/r/{name}/new/",
        })

    return targets


# def connect_db(path):
#     Path(path).parent.mkdir(parents=True, exist_ok=True)

#     con = sqlite3.connect(path)
#     con.row_factory = sqlite3.Row
#     con.execute("PRAGMA busy_timeout = 5000")
#     con.execute("PRAGMA journal_mode = WAL")

#     con.executescript("""
#         CREATE TABLE IF NOT EXISTS posts (
#             post_id TEXT PRIMARY KEY,
#             author TEXT,
#             title TEXT,
#             text TEXT,
#             post_url TEXT NOT NULL,
#             media_url TEXT,
#             posted_at TEXT,
#             collected_at TEXT NOT NULL,
#             source_type TEXT NOT NULL,
#             source_value TEXT NOT NULL
#         );

#         CREATE INDEX IF NOT EXISTS idx_reddit_author
#             ON posts(author);

#         CREATE INDEX IF NOT EXISTS idx_reddit_posted_at
#             ON posts(posted_at);

#         CREATE TABLE IF NOT EXISTS crawl_jobs (
#             target_type TEXT NOT NULL,
#             target_value TEXT NOT NULL,
#             status TEXT NOT NULL DEFAULT 'pending',
#             started_at TEXT,
#             finished_at TEXT,
#             posts_seen INTEGER NOT NULL DEFAULT 0,
#             posts_inserted INTEGER NOT NULL DEFAULT 0,
#             error_message TEXT,
#             PRIMARY KEY (target_type, target_value)
#         );
#     """)

#     con.commit()
#     return con

def connect_db(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)

    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout = 5000")
    con.execute("PRAGMA journal_mode = WAL")

    con.executescript("""
        CREATE TABLE IF NOT EXISTS posts (
            post_id TEXT PRIMARY KEY,
            author TEXT,
            title TEXT,
            text TEXT,
            post_url TEXT NOT NULL,
            media_url TEXT,
            posted_at TEXT,
            collected_at TEXT NOT NULL,
            source_type TEXT NOT NULL,
            source_value TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_reddit_author
            ON posts(author);

        CREATE INDEX IF NOT EXISTS idx_reddit_posted_at
            ON posts(posted_at);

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
    
    # Safe column migration check for existing tables
    cursor = con.execute("PRAGMA table_info(posts)")
    columns = [col["name"] for col in cursor.fetchall()]
    if "media_url" not in columns:
        con.execute("ALTER TABLE posts ADD COLUMN media_url TEXT")
        con.commit()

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
    """, (
        target["type"],
        target["value"],
        utc_now(),
    ))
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
        status,
        utc_now(),
        seen,
        inserted,
        error,
        target["type"],
        target["value"],
    ))
    con.commit()


async def extract_visible_posts(page):
    """
    Extract posts, body text, and media URLs from Reddit's rendered DOM
    supporting both subreddit feeds and keyword search pages.
    """
    return await page.locator(
        "shreddit-post, faceplate-tracker shreddit-post, article, div[data-testid='post-container']"
    ).evaluate_all("""
        elements => {
            const results = [];
            const seen = new Set();

            for (const el of elements) {
                const attr = name => el.getAttribute(name);

                let postId =
                    attr("id") ||
                    attr("post-id") ||
                    attr("data-post-id");

                let href =
                    attr("permalink") ||
                    attr("data-permalink");

                const links = [...el.querySelectorAll("a[href]")];

                if (!href) {
                    const link = links.find(a =>
                        /\\/comments\\/[a-z0-9]+(?:\\/|$)/i.test(
                            a.getAttribute("href") || ""
                        )
                    );
                    if (link) href = link.getAttribute("href");
                }

                if (href) {
                    const match = href.match(
                        /\\/comments\\/([a-z0-9]+)/i
                    );
                    if (!postId && match) postId = match[1];
                }

                if (!postId || !href || seen.has(postId)) continue;

                // Title Selectors
                const titleEl =
                    el.querySelector('[slot="title"]') ||
                    el.querySelector('a[data-testid="post-title"]') ||
                    el.querySelector('h1') ||
                    el.querySelector('h2') ||
                    el.querySelector('[id^="post-title"]');

                // Body Text Selectors
                const bodyEl =
                    el.querySelector('[slot="text-body"]') ||
                    el.querySelector('[data-testid="post-content"]') ||
                    el.querySelector('.md') ||
                    el.querySelector('div[id^="post-rtjson-content"]');

                // Media URL Extraction (Images, Thumbnails, or External Previews)
                let mediaUrl = null;
                const imgEl = el.querySelector('img[alt="Post image"]') || 
                              el.querySelector('a[slot="thumbnail"] img') ||
                              el.querySelector('faceplate-img') ||
                              el.querySelector('.media-element img');
                
                if (imgEl) {
                    mediaUrl = imgEl.getAttribute("src") || imgEl.getAttribute("href");
                } else {
                    // Check for external link preview or video source
                    const videoEl = el.querySelector('video source') || el.querySelector('video');
                    if (videoEl) {
                        mediaUrl = videoEl.getAttribute("src");
                    }
                }

                const timeEl = el.querySelector("time");

                let author =
                    attr("author") ||
                    attr("data-author");

                if (!author) {
                    const authorLink = links.find(a =>
                        /\\/user\\/[A-Za-z0-9_-]+\\/?$/.test(
                            a.getAttribute("href") || ""
                        ) ||
                        /\\/u\\/[A-Za-z0-9_-]+\\/?$/.test(
                            a.getAttribute("href") || ""
                        )
                    );

                    if (authorLink) {
                        author = authorLink.innerText.trim();
                    }
                }

                const postUrl = new URL(
                    href, location.origin
                ).href.split("?")[0];

                seen.add(postId);

                results.push({
                    post_id: postId.replace(/^t3_/, ""),
                    author: author || null,
                    title: (
                        attr("post-title") ||
                        (titleEl && titleEl.innerText) ||
                        ""
                    ).trim() || null,
                    text: bodyEl
                        ? bodyEl.innerText.trim() || null
                        : null,
                    post_url: postUrl,
                    media_url: mediaUrl || null,
                    posted_at: (
                        (timeEl && timeEl.getAttribute("datetime")) ||
                        attr("created-timestamp") ||
                        null
                    )
                });
            }

            return results;
        }
    """)

# def store_posts(con, rows, target):
#     inserted = 0
#     now = utc_now()

#     for row in rows:
#         post_id = row.get("post_id")
#         post_url = row.get("post_url")

#         if not post_id or not post_url:
#             continue

#         cursor = con.execute("""
#             INSERT OR IGNORE INTO posts (
#                 post_id, author, title, text, post_url,
#                 posted_at, collected_at, source_type, source_value
#             )
#             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
#         """, (
#             post_id,
#             row.get("author"),
#             row.get("title"),
#             row.get("text"),
#             post_url,
#             row.get("posted_at"),
#             now,
#             target["type"],
#             target["value"],
#         ))

#         inserted += cursor.rowcount

#     con.commit()
#     return inserted

def store_posts(con, rows, target):
    inserted = 0
    now = utc_now()

    for row in rows:
        post_id = row.get("post_id")
        post_url = row.get("post_url")

        if not post_id or not post_url:
            continue

        cursor = con.execute("""
            INSERT OR IGNORE INTO posts (
                post_id, author, title, text, post_url, media_url,
                posted_at, collected_at, source_type, source_value
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            post_id,
            row.get("author"),
            row.get("title"),
            row.get("text"),
            post_url,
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
            raise RuntimeError(
                f"Reddit returned HTTP {response.status}"
            )

        await page.wait_for_timeout(config["initial_wait_ms"])

        current_url = page.url.lower()
        title = (await page.title()).lower()
        body_text = (
            await page.locator("body").inner_text()
        ).lower()

        log.info("Target URL: %s", target["url"])
        log.info("Final URL: %s", page.url)
        log.info("Page title: %s", title)

        if (
            "login" in current_url
            or "sign in" in title
            or "log in" in title
        ):
            raise RuntimeError(
                "Reddit requires authentication for this target."
            )

        if any(term in body_text for term in (
            "verify you are human",
            "request blocked",
            "whoa there, pardner",
        )):
            raise RuntimeError(
                "Reddit displayed a block or verification page."
            )

        for scroll_number in range(
            config["max_scrolls_per_target"] + 1
        ):
            rows = await extract_visible_posts(page)
            fresh_rows = []

            for row in rows:
                post_id = row.get("post_id")

                if post_id and post_id not in seen_ids:
                    seen_ids.add(post_id)
                    fresh_rows.append(row)

            inserted = store_posts(con, fresh_rows, target)
            inserted_total += inserted

            log.info(
                "%s | pass %d | visible %d | new IDs %d | inserted %d",
                label,
                scroll_number + 1,
                len(rows),
                len(fresh_rows),
                inserted,
            )

            if not rows:
                log.warning(
                    "No posts extracted. Inspect the page layout or "
                    "Reddit access state. URL: %s",
                    page.url,
                )

                await page.screenshot(
                    path="reddit_debug.png",
                    full_page=False,
                )
                break

            if scroll_number >= config["max_scrolls_per_target"]:
                break

            before = len(seen_ids)

            await page.evaluate(
                "window.scrollBy(0, 750)"
            )
            await page.wait_for_timeout(
                config["scroll_wait_ms"]
            )

            # Stop when scrolling produces no additional post IDs.
            next_rows = await extract_visible_posts(page)

            for row in next_rows:
                post_id = row.get("post_id")

                if post_id and post_id not in seen_ids:
                    seen_ids.add(post_id)
                    inserted_total += store_posts(
                        con, [row], target
                    )

            if len(seen_ids) == before:
                log.info("No new posts after scrolling; stopping.")
                break

        log.info(
            "Finished %s: %d unique IDs, %d inserted",
            label,
            len(seen_ids),
            inserted_total,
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


# def export_jsonl(con, output_path):
#     output = Path(output_path)
#     output.parent.mkdir(parents=True, exist_ok=True)

#     rows = con.execute("""
#         SELECT post_id, author, title, text, post_url,
#                posted_at, collected_at, source_type, source_value
#         FROM posts
#         ORDER BY collected_at, post_id
#     """).fetchall()

#     with output.open("w", encoding="utf-8") as f:
#         for row in rows:
#             f.write(
#                 json.dumps(dict(row), ensure_ascii=False) + "\\n"
#             )

#     return len(rows)

def export_jsonl(con, output_path):
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    rows = con.execute("""
        SELECT post_id, author, title, text, post_url, media_url,
               posted_at, collected_at, source_type, source_value
        FROM posts
        ORDER BY collected_at, post_id
    """).fetchall()

    with output.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(
                json.dumps(dict(row), ensure_ascii=False) + "\\n"
            )

    return len(rows)

async def main():
    config = load_config()
    targets = build_targets(config)

    if not targets:
        raise SystemExit(
            "No targets configured. Add keywords or subreddits "
            "to config.json."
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
                    "SELECT COUNT(*) FROM posts"
                ).fetchone()[0]

                print("\\nReddit crawl run finished.")
                print(f"Targets completed: {completed}")
                print(f"Targets failed: {failed}")
                print(f"Unique posts in database: {total}")
                print(f"Posts exported to JSONL: {total_exported}")
                print(f"SQLite database: {config['database']}")
                print(f"JSONL export: {config['export_jsonl']}")

            finally:
                await context.close()

    finally:
        con.close()


if __name__ == "__main__":
    asyncio.run(main())
