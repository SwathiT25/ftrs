"""aiotieba gateway: rate limit, concurrency cap, retries, stats."""
import asyncio
import logging
import random
import time

import aiotieba

logger = logging.getLogger("BaiduTiebaScraper")


class _Failed:
    """Returned when every retry failed, so callers can check .err without crashing."""
    has_more = False

    def __init__(self, err):
        self.err = err

    def __len__(self):
        return 0

    def __iter__(self):
        return iter(())


class Gateway:
    def __init__(self, rps=1.0, concurrency=2, proxy=False,
                 retries=3, backoff=2.0, timeout=30.0):
        self._interval = 1.0 / rps if rps and rps > 0 else 0.0
        self._sem = asyncio.Semaphore(max(1, int(concurrency)))
        self._lock = asyncio.Lock()
        self._next = 0.0
        self.proxy = proxy
        self.retries = retries
        self.backoff = backoff
        self.timeout = timeout
        self._client = None
        self.stats = {"calls": 0, "ok": 0, "errors": 0, "retries": 0}

    async def __aenter__(self):
        try:
            self._client = aiotieba.Client(proxy=True) if self.proxy else aiotieba.Client()
        except TypeError:  # proxy argument not supported in this form
            self._client = aiotieba.Client()
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc):
        await self._client.__aexit__(*exc)

    async def _throttle(self):
        async with self._lock:
            wait = self._next - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._next = max(time.monotonic(), self._next) + self._interval

    async def call(self, method, *args, **kwargs):
        fn = getattr(self._client, method)
        self.stats["calls"] += 1
        err = None
        for attempt in range(self.retries + 1):
            res = None
            async with self._sem:
                await self._throttle()
                try:
                    res = await asyncio.wait_for(fn(*args, **kwargs), self.timeout)
                    err = getattr(res, "err", None)
                except Exception as e:  # network error, timeout, etc.
                    err = e
            if err is None:
                self.stats["ok"] += 1
                return res
            if attempt < self.retries:
                self.stats["retries"] += 1
                delay = self.backoff * (2 ** attempt) + random.random()
                logger.warning("[GATEWAY] %s failed (%s: %s); retry %d/%d in %.1fs",
                               method, type(err).__name__, err, attempt + 1,
                               self.retries, delay)
                await asyncio.sleep(delay)
        self.stats["errors"] += 1
        logger.error("[GATEWAY] %s gave up: %s: %s", method, type(err).__name__, err)
        return res if res is not None else _Failed(err)