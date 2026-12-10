
# import asyncio
# import json
# import re
# import sqlite3
# from datetime import datetime, timezone
# from pathlib import Path
# from playwright.async_api import async_playwright

# PROFILE_DIR = "./x_browser_profile"
# DB_PATH = "x_posts.db"


# def init_db():
#     con = sqlite3.connect(DB_PATH)
#     con.execute("""
#         CREATE TABLE IF NOT EXISTS posts (
#             post_id TEXT PRIMARY KEY,
#             author TEXT,
#             text TEXT,
#             post_url TEXT,
#             posted_at TEXT,
#             collected_at TEXT
#         )
#     """)
#     con.commit()
#     con.close()


# def save_posts(posts):
#     con = sqlite3.connect(DB_PATH)
#     con.executemany("""
#         INSERT OR IGNORE INTO posts
#         (post_id, author, text, post_url, posted_at, collected_at)
#         VALUES (?, ?, ?, ?, ?, ?)
#     """, [
#         (
#             p["post_id"], p["author"], p["text"],
#             p["post_url"], p["posted_at"], p["collected_at"]
#         )
#         for p in posts
#     ])
#     con.commit()
#     con.close()


# async def extract_visible_posts(page):
#     return await page.locator('article').evaluate_all("""
#         articles => articles.map(article => {
#             const links = [...article.querySelectorAll('a[href]')];
#             const postLink = links.find(a =>
#                 /\\/status\\/\\d+/.test(a.getAttribute('href') || '')
#             );
#             if (!postLink) return null;

#             const href = postLink.getAttribute('href');
#             const match = href.match(/\\/status\\/(\\d+)/);
#             if (!match) return null;

#             const time = article.querySelector('time');
#             const text = [...article.querySelectorAll(
#                 '[data-testid="tweetText"]'
#             )].map(el => el.innerText).join('\\n');

#             const authorLink = links.find(a =>
#                 /^\\/@?[^/]+\\/status\\//.test(a.getAttribute('href') || '')
#             );

#             return {
#                 post_id: match[1],
#                 author: authorLink ? authorLink.innerText : null,
#                 text: text || null,
#                 post_url: new URL(href, location.origin).href,
#                 posted_at: time ? time.getAttribute('datetime') : null
#             };
#         }).filter(Boolean)
#     """)


# async def main():
#     init_db()

#     async with async_playwright() as p:
#         context = await p.chromium.launch_persistent_context(
#             PROFILE_DIR,
#             headless=False
#         )
#         page = context.pages[0] if context.pages else await context.new_page()

#         await page.goto("https://x.com/", wait_until="domcontentloaded")
#         print("Log in manually if needed.")
#         print("Navigate to a page you are authorized to access.")
#         input("When the desired timeline or search results are visible, press Enter... ")

#         collected = {}

#         # Bounded collection from currently rendered content.
#         for page_number in range(5):
#             rows = await extract_visible_posts(page)
#             now = datetime.now(timezone.utc).isoformat()

#             for row in rows:
#                 row["collected_at"] = now
#                 collected[row["post_id"]] = row

#             print(f"Pass {page_number + 1}: "
#                   f"{len(rows)} visible posts; "
#                   f"{len(collected)} unique posts")

#             # Stop if the page isn't showing new records.
#             before = len(collected)
#             await page.evaluate("window.scrollBy(0, 650)")
#             await page.wait_for_timeout(2000)

#             new_rows = await extract_visible_posts(page)
#             for row in new_rows:
#                 row["collected_at"] = now
#                 collected[row["post_id"]] = row

#             if len(collected) == before:
#                 break

#         save_posts(list(collected.values()))

#         Path("posts.jsonl").write_text(
#             "".join(json.dumps(row, ensure_ascii=False) + "\n"
#                     for row in collected.values()),
#             encoding="utf-8"
#         )

#         print(f"Saved {len(collected)} unique posts to SQLite and JSONL.")
#         await context.close()


# if __name__ == "__main__":
#     asyncio.run(main())


import asyncio
import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus, urlparse

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError


CONFIG_FILE = Path("config.json")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("x-crawler")


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def load_config():
    with CONFIG_FILE.open("r", encoding="utf-8") as f:
        config = json.load(f)

    config.setdefault("keywords", [])
    config.setdefault("profiles", [])
    config.setdefault("max_scrolls_per_target", 5)
    config.setdefault("scroll_wait_ms", 1800)
    config.setdefault("database", "x_posts.db")
    config.setdefault("browser_profile", "x_browser_profile")

    config["max_scrolls_per_target"] = max(
        0, int(config["max_scrolls_per_target"])
    )
    config["scroll_wait_ms"] = max(
        500, int(config["scroll_wait_ms"])
    )
    return config


def normalize_profile(value):
    """Accept @username, username, or an x.com profile URL."""
    value = value.strip()

    if value.startswith("@"):
        value = value[1:]

    if "://" in value:
        parsed = urlparse(value)

        if parsed.hostname not in {"x.com", "www.x.com", "twitter.com",
                                   "www.twitter.com"}:
            raise ValueError(f"Unsupported profile host: {parsed.hostname}")

        parts = parsed.path.strip("/").split("/")
        if not parts or not parts[0]:
            raise ValueError(f"Invalid profile URL: {value}")

        username = parts[0]
    else:
        username = value.strip("/")

    if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", username):
        raise ValueError(f"Invalid username: {value}")

    return username


def build_targets(config):
    targets = []

    for keyword in config["keywords"]:
        keyword = keyword.strip()
        if keyword:
            targets.append({
                "type": "keyword",
                "value": keyword,
                "url": (
                    "https://x.com/search?q="
                    + quote_plus(keyword)
                    + "&src=typed_query"
                ),
            })

    seen_profiles = set()

    for value in config["profiles"]:
        username = normalize_profile(value)
        key = username.lower()

        if key in seen_profiles:
            continue

        seen_profiles.add(key)
        targets.append({
            "type": "profile",
            "value": username,
            "url": f"https://x.com/{username}",
        })

    return targets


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
            text TEXT,
            post_url TEXT NOT NULL,
            posted_at TEXT,
            collected_at TEXT NOT NULL,
            source_type TEXT NOT NULL,
            source_value TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_posts_author
            ON posts(author);

        CREATE INDEX IF NOT EXISTS idx_posts_posted_at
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


# async def extract_visible_posts(page):
#     """Extract currently rendered posts; selectors may change on X."""
#     return await page.locator("article").evaluate_all("""
#         articles => articles.map(article => {
#             const links = [...article.querySelectorAll('a[href]')];

#             const statusLink = links.find(a =>
#                 /\\/status\\/\\d+/.test(a.getAttribute('href') || '')
#             );

#             if (!statusLink) return null;

#             const href = statusLink.getAttribute('href') || '';
#             const match = href.match(/\\/status\\/(\\d+)/);

#             if (!match) return null;

#             const time = article.querySelector('time');

#             const text = [
#                 ...article.querySelectorAll('[data-testid="tweetText"]')
#             ].map(el => el.innerText).join('\\n').trim();

#             const pathMatch = href.match(/^\\/@?([^/]+)\\/status\\//);

#             return {
#                 post_id: match[1],
#                 author: pathMatch ? pathMatch[1] : null,
#                 text: text || null,
#                 post_url: new URL(href, location.origin).href,
#                 posted_at: time
#                     ? time.getAttribute('datetime')
#                     : null
#             };
#         }).filter(Boolean)
#     """)

async def extract_visible_posts(page):
    count = await page.locator("article").count()

    if count == 0:
        log.warning(
            "No article elements. Current URL: %s",
            page.url,
        )
        return []

    return await page.locator("article").evaluate_all("""
        articles => articles.map(article => {
            const links = [...article.querySelectorAll('a[href]')];

            const statusLink = links.find(a =>
                /\\/status\\/\\d+/.test(a.getAttribute('href') || '')
            );

            if (!statusLink) return null;

            const href = statusLink.getAttribute('href') || '';
            const match = href.match(/\\/status\\/(\\d+)/);

            if (!match) return null;

            const time = article.querySelector('time');

            const text = [
                ...article.querySelectorAll('[data-testid="tweetText"]')
            ].map(el => el.innerText).join('\\n').trim();

            const pathMatch = href.match(/^\\/@?([^/]+)\\/status\\//);

            return {
                post_id: match[1],
                author: pathMatch ? pathMatch[1] : null,
                text: text || null,
                post_url: new URL(href, location.origin).href,
                posted_at: time
                    ? time.getAttribute('datetime')
                    : null
            };
        }).filter(Boolean)
    """)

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
                post_id, author, text, post_url, posted_at,
                collected_at, source_type, source_value
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            post_id,
            row.get("author"),
            row.get("text"),
            post_url,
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
        # await page.goto(
        #     target["url"],
        #     wait_until="domcontentloaded",
        #     timeout=60000,
        # )

        # await page.wait_for_timeout(2500)

        # if "login" in urlparse(page.url).path.lower():
        #     raise RuntimeError(
        #         "Login required. Sign in manually and rerun the crawler."
        #     )

        # # Wait briefly for the timeline to render.
        # try:
        #     await page.locator("article").first.wait_for(timeout=15000)
        # except PlaywrightTimeoutError:
        #     log.warning(
        #         "No visible posts yet for %s; the page may be empty, "
        #         "still loading, or using a changed layout.",
        #         label,
        #     )

        await page.goto(
            target["url"],
            wait_until="domcontentloaded",
            timeout=60000,
        )

        await page.wait_for_timeout(4000)

        article_count = await page.locator("article").count()

        log.info("Target URL: %s", target["url"])
        log.info("Final URL: %s", page.url)
        log.info("Page title: %s", await page.title())
        log.info("Article count: %d", article_count)

        if article_count == 0:
            await page.screenshot(
                path="x_debug.png",
                full_page=False,
            )
            log.warning("No articles detected; screenshot saved to x_debug.png")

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

            if scroll_number >= config["max_scrolls_per_target"]:
                break

            # Scroll the page to load additional posts.
            await page.evaluate("window.scrollBy(0, 700)")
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


# async def main():
#     config = load_config()
#     targets = build_targets(config)

#     if not targets:
#         raise SystemExit(
#             "No targets configured. Add keywords or profiles to config.json."
#         )

#     con = connect_db(config["database"])

#     try:
#         # async with async_playwright() as p:
#         #     context = await p.chromium.launch_persistent_context(
#         #         user_data_dir=config["browser_profile"],
#         #         headless=False,
#         #         viewport={"width": 1365, "height": 900},
#         #     )
#         async with async_playwright() as p:
#             browser = await p.chromium.launch(headless=True)

#             context = await browser.new_context()
#             page = await context.new_page()

#             # No login, cookies, or saved browser profile.
#             for target in targets:
#                 await crawl_target(page, con, target, config)

#             await context.close()
#             await browser.close()

#             try:
#                 page = (
#                     context.pages[0]
#                     if context.pages
#                     else await context.new_page()
#                 )

#                 await page.goto(
#                     "https://x.com/",
#                     wait_until="domcontentloaded",
#                 )

#                 print("\\nBrowser opened.")
#                 print("Log in manually if needed.")
#                 print("Do not share your browser profile or session files.")
#                 input(
#                     "When signed in and ready to collect, "
#                     "press Enter here..."
#                 )

#                 completed = 0
#                 failed = 0

#                 for target in targets:
#                     result = await crawl_target(
#                         page, con, target, config
#                     )
#                     if result == "completed":
#                         completed += 1
#                     else:
#                         failed += 1

#                 total = con.execute(
#                     "SELECT COUNT(*) FROM posts"
#                 ).fetchone()[0]

#                 print("\\nCrawl run finished.")
#                 print(f"Targets completed: {completed}")
#                 print(f"Targets failed: {failed}")
#                 print(f"Unique posts in database: {total}")
#                 print(f"SQLite database: {config['database']}")

#             finally:
#                 await context.close()

#     finally:
#         con.close()


# if __name__ == "__main__":
#     asyncio.run(main())


async def main():
    config = load_config()
    targets = build_targets(config)

    if not targets:
        raise SystemExit(
            "No targets configured. Add keywords or profiles to config.json."
        )

    con = connect_db(config["database"])

    try:
        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=config["browser_profile"],
                headless=False,
                viewport={"width": 1365, "height": 900},
            )

            try:
                page = (
                    context.pages[0]
                    if context.pages
                    else await context.new_page()
                )

                await page.goto(
                    "https://x.com/",
                    wait_until="domcontentloaded",
                    timeout=60000,
                )

                if await page.locator('article').count() == 0:
                    print("No article elements detected.")
                    print("Check the browser for a login page, challenge, or error.")
                    await page.screenshot(
                        path="x_debug.png",
                        full_page=False,
                    )

                print("\nX opened in the browser.")
                print("Sign in manually if prompted.")
                input(
                    "After signing in, press Enter here to start crawling..."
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

                total = con.execute(
                    "SELECT COUNT(*) FROM posts"
                ).fetchone()[0]

                print("\nCrawl run finished.")
                print(f"Targets completed: {completed}")
                print(f"Targets failed: {failed}")
                print(f"Unique posts in database: {total}")
                print(f"SQLite database: {config['database']}")

            finally:
                await context.close()

    finally:
        con.close()

if __name__ == "__main__":
    asyncio.run(main())
