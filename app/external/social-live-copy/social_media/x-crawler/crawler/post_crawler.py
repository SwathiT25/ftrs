"""Post crawler: open post URLs and scrape the post, optionally with its replies."""
import logging

from crawler.browser_client import tweet_id_from_href

log = logging.getLogger(__name__)

# buttons X shows inside a conversation that hide more replies
EXPAND_JS = """
() => {
  let n = 0;
  for (const b of document.querySelectorAll('button, [role="button"]')) {
    const t = (b.innerText || '').trim().toLowerCase();
    if (t.startsWith('show more replies') || t.startsWith('show additional replies')
        || t === 'show' || t.startsWith('show probable spam')) { b.click(); n++; }
  }
  return n;
}
"""


class PostCrawler:
    def __init__(self, client, with_replies: bool = False, max_replies: int = 200,
                 known_ids: set = None):
        self.client = client
        self.with_replies = with_replies
        self.max_replies = max_replies
        self.known_ids = known_ids or set()
        # Per-target scan state is used to avoid interpreting a failed/partial page as deletion.
        self.scan_results = {}

    async def _expand(self, page):
        try:
            if await page.evaluate(EXPAND_JS):
                await self.client.sleep(0.5)
        except Exception:
            pass

    async def verify_availability(self, tweet_id: str, url: str) -> str:
        """Return available/deleted/unavailable; deletion requires explicit page evidence."""
        page = await self.client.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=25_000)
            await self.client.sleep(1.0)
            body = (await page.locator("body").inner_text(timeout=8_000)).lower()
            # An explicit deleted notice is stronger evidence than generic unavailability.
            explicit_deleted = any(phrase in body for phrase in (
                "this post was deleted by the post author",
                "this tweet was deleted by the author",
                "this post has been deleted",
            ))
            if explicit_deleted:
                return "deleted"
            try:
                found = await page.locator(
                    f'article[data-testid="tweet"] a[href$="/status/{tweet_id}"]'
                ).count()
                if found:
                    return "available"
            except Exception:
                pass
            return "unavailable"
        except Exception as exc:
            log.info("Could not verify tweet %s (%s)", tweet_id, type(exc).__name__)
            return "unavailable"
        finally:
            await page.close()

    async def crawl(self, targets: list) -> list:
        """targets: [{"id": "123", "url": "https://x.com/u/status/123"}, ...]"""
        results = []
        page = await self.client.new_page()
        try:
            for t in targets:
                tid, url = t["id"], t["url"]
                log.info("Post crawl: %s%s", url, " (+replies)" if self.with_replies else "")
                self.scan_results[tid] = {"success": False, "observed_ids": set()}
                try:
                    await page.goto(url, wait_until="domcontentloaded")
                    # wait for the focal tweet itself (parent/reply tweets may render first)
                    await page.wait_for_selector(
                        f'article[data-testid="tweet"] a[href$="/status/{tid}"]',
                        timeout=20_000,
                    )
                    if self.with_replies:
                        # Include known replies on every monitoring pass; the database upsert
                        # refreshes their metrics and last_seen_at.
                        batch = await self.client.collect_tweets(
                            page, self.max_replies + 1, max_idle_scrolls=8,
                            known_ids=set(), on_scroll=self._expand)
                        if not any(tweet_id_from_href(b.get("href")) == tid for b in batch):
                            # focal post scrolled out of view / was filtered: grab it directly
                            await page.evaluate("window.scrollTo(0, 0)")
                            batch += await self.client.extract_tweets(page)
                    else:
                        batch = await self.client.extract_tweets(page)
                except Exception as e:
                    log.warning("Post %s not available (%s)", url, type(e).__name__)
                    if await self.client.note_limit(page):
                        log.warning("Stopping post crawl at %s: %s", url, self.client.limit_reason)
                        break
                    continue

                found_focal, n_replies, seen = False, 0, set()
                for b in batch:
                    bid = tweet_id_from_href(b.get("href"))
                    if bid in seen:
                        continue
                    seen.add(bid)
                    self.scan_results[tid]["observed_ids"].add(bid)
                    if bid == tid:
                        b["source_type"], b["source_value"] = "post_url", url
                        found_focal = True
                    elif self.with_replies:
                        b["source_type"], b["source_value"] = "reply", url
                        n_replies += 1
                    else:
                        continue
                    results.append(b)
                if not found_focal:
                    log.warning("Post %s: tweet not found on page", url)
                else:
                    # Only a scan that found its focal post is eligible for missing-reply checks.
                    self.scan_results[tid]["success"] = True
                if found_focal and self.with_replies:
                    log.info("  -> %d replies/conversation tweets collected", n_replies)
                await self.client.sleep(1.0)
        finally:
            await page.close()
        return results
