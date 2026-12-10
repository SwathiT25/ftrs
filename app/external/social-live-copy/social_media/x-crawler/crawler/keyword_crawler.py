"""Search-based crawler: one X search per keyword."""
import logging
from urllib.parse import quote

log = logging.getLogger(__name__)


class KeywordCrawler:
    def __init__(self, client, tab: str = "live", max_posts: int = 50,
                 known_ids: set = None):
        self.client = client
        self.known_ids = known_ids or set()
        self.tab = tab  # "live" (Latest) or "top"
        self.max_posts = max_posts

    def _url(self, keyword: str) -> str:
        f = "live" if self.tab == "live" else "top"
        return f"https://x.com/search?q={quote(keyword)}&src=typed_query&f={f}"

    async def crawl(self, keywords: list) -> list:
        results = []
        page = await self.client.new_page()
        try:
            for kw in keywords:
                log.info("Keyword search: %r", kw)
                try:
                    await page.goto(self._url(kw), wait_until="domcontentloaded")
                    raw = await self.client.collect_tweets(
                        page, self.max_posts, known_ids=self.known_ids,
                        # "Latest" is newest-first, so hitting old known posts means we're caught up
                        stop_after_known=10 if self.tab == "live" else None)
                except Exception as e:
                    log.error("Keyword %r failed: %s", kw, e)
                    continue
                if self.client.limit_reason:
                    log.warning("Stopping keyword search at %r: %s", kw, self.client.limit_reason)
                    break
                for t in raw:
                    t["source_type"] = "keyword"
                    t["source_value"] = kw
                log.info("  -> %d tweets for %r", len(raw), kw)
                results.extend(raw)
                await self.client.sleep(1.5)
        finally:
            await page.close()
        return results
