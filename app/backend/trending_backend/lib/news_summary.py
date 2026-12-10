"""Short story summaries from the hosted Gemma model - with the load on that model strictly controlled.

What it does
    A summary is made from the story's own lead articles (title + the article's summary text, read from OpenSearch) and the model is told to use
    only that text. A finished summary is cached (a small JSON file in the state directory - no database table), so each story costs one model
    call, and another only when the story has grown a lot.

How the model is protected (all limits are settings, see Limits)
    * at most `max_concurrency` calls in flight (default 2), a worker pool of that size - requests never call the model themselves;
    * at most `max_per_min` calls per minute (default 30);
    * a bounded queue (default 40 waiting stories; more are simply not queued - the bell shows the fallback and asks again later);
    * a circuit breaker: after `breaker_fails` failures in a row the model is left alone for `breaker_cooldown` seconds;
    * short output (`max_tokens`), low temperature, a hard timeout;
    * nothing is queued twice and nothing already cached is asked again.
    If the model is slow, down or disabled, the caller gets the fallback (the lead article's own summary text) and the page keeps working.
"""
from __future__ import annotations

import collections
import json
import os
import queue
import re
import threading
import time
from pathlib import Path
from typing import Callable, Optional

PROMPT_VERSION = "v2"   # v2: the article text (summary or the opening of the body) is given, not only the headline
SYSTEM = ("You write short news briefs. Use ONLY facts that appear in the articles you are given. Do not add background, opinions, "
          "predictions or numbers that are not in the text.")
USER = ("Articles about one developing news story (most important first):\n\n{articles}\n\n"
        "Write the brief: 2 or 3 plain sentences, at most 60 words, saying what happened and the latest development. "
        "If the articles disagree, state only what they agree on. No bullet points, no headline, no preamble. English.")


class GemmaClient:
    """OpenAI-compatible chat endpoint (SGLang / vLLM)."""

    def __init__(self, url: Optional[str] = None, model: Optional[str] = None, timeout: float = 40.0, max_tokens: int = 160):
        self.url = (url or os.environ.get("GEMMA_URL") or "").rstrip("/")
        self.model = model or os.environ.get("GEMMA_MODEL") or ""
        self.timeout, self.max_tokens = timeout, max_tokens

    @property
    def configured(self) -> bool:
        return bool(self.url and self.model)

    def complete(self, system: str, user: str) -> str:
        import requests
        r = requests.post(self.url + "/chat/completions", timeout=self.timeout, json={
            "model": self.model, "temperature": 0.2, "max_tokens": self.max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        r.raise_for_status()
        return (r.json()["choices"][0]["message"].get("content") or "").strip()


def clean(text: str) -> Optional[str]:
    t = re.sub(r"[*_`#>]+", "", text or "")
    t = re.sub(r"^\s*(here(?:'s| is)[^\n:]*:|sure[^\n:]*:|brief:)\s*", "", t, flags=re.I)
    t = re.sub(r"^\s*[-•]\s*", "", t, flags=re.M)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) < 40:
        return None
    if len(t) > 600:
        cut = t[:600]
        t = cut[:cut.rfind(". ") + 1] if ". " in cut else cut
    return t or None


def extract(summary: str, limit: int = 320) -> str:
    """Fallback: the first sentences of the lead article's own summary (never invented)."""
    s = re.sub(r"\s+", " ", summary or "").strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    return (cut[:cut.rfind(". ") + 1] if ". " in cut else cut.rsplit(" ", 1)[0] + "…")


class SummaryService:
    def __init__(self, client: GemmaClient, texts_fn: Callable[[list], dict], cache_path: Optional[Path] = None, *, enabled: bool = True,
                 max_concurrency: int = 2, max_per_min: int = 30, queue_max: int = 40, breaker_fails: int = 3, breaker_cooldown: float = 120.0,
                 clock: Callable[[], float] = time.time, log: Callable[[str], None] = lambda m: None):
        self.client, self.texts_fn, self.path = client, texts_fn, Path(cache_path) if cache_path else None
        self.enabled = enabled and client.configured
        self.max_concurrency, self.max_per_min = max(1, int(max_concurrency)), max(1, int(max_per_min))
        self.breaker_fails, self.breaker_cooldown = int(breaker_fails), float(breaker_cooldown)
        self.clock, self.log = clock, log
        self.q: "queue.Queue" = queue.Queue(maxsize=int(queue_max))
        self.lock = threading.Lock()
        self.cache: dict = {}
        self.queued: set = set()
        self.calls: collections.deque = collections.deque()      # times of recent model calls
        self.fails, self.open_until = 0, 0.0
        self.stats = {"made": 0, "failed": 0, "skipped_busy": 0, "skipped_breaker": 0}
        self.workers: list = []
        self._load()

    # ---- cache -------------------------------------------------------------------------------------------------------------
    def _load(self) -> None:
        try:
            if self.path and self.path.is_file():
                d = json.loads(self.path.read_text())
                self.cache = d if isinstance(d, dict) else {}
        except Exception:
            self.cache = {}

    def _save(self) -> None:
        if not self.path:
            return
        try:
            if len(self.cache) > 5000:                                  # keep the newest
                keep = sorted(self.cache.items(), key=lambda kv: kv[1].get("at", 0), reverse=True)[:4000]
                self.cache = dict(keep)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.cache))
            os.replace(tmp, self.path)
        except Exception as e:  # noqa: BLE001  - a cache that cannot be written must not break the page
            self.log(f"summary cache not saved: {type(e).__name__}")

    def fresh(self, key: str, n_articles: int) -> Optional[str]:
        e = self.cache.get(key)
        if not e or e.get("v") != PROMPT_VERSION:
            return None
        grown = n_articles >= max(e["n"] + 10, 1.3 * e["n"])
        if grown and self.clock() - e["at"] > 3600:
            return None
        return e["text"]

    # ---- requests (never call the model) -----------------------------------------------------------------------------------
    def get(self, key: str, n_articles: int, pairs: list) -> tuple:
        """-> (summary | None, pending). `pairs` = the story's lead articles [(source_table, article_id), ...]."""
        t = self.fresh(key, n_articles)
        if t:
            return t, False
        stale = (self.cache.get(key) or {}).get("text")             # an older summary still beats none while a new one is made
        if not self.enabled or not pairs:
            return stale, False
        if self.clock() < self.open_until:
            self.stats["skipped_breaker"] += 1
            return stale, False
        with self.lock:
            if key in self.queued:
                return stale, True
            try:
                self.q.put_nowait((key, n_articles, list(pairs)))
            except queue.Full:
                self.stats["skipped_busy"] += 1
                return stale, False
            self.queued.add(key)
        self._start_workers()
        return stale, True

    def _start_workers(self) -> None:
        with self.lock:
            self.workers = [w for w in self.workers if w.is_alive()]
            while len(self.workers) < self.max_concurrency:
                w = threading.Thread(target=self._work, name="summary-worker", daemon=True)
                w.start()
                self.workers.append(w)

    def _slot(self) -> None:
        """Wait until another model call is allowed (sliding one-minute budget)."""
        while True:
            with self.lock:
                now = self.clock()
                while self.calls and now - self.calls[0] > 60:
                    self.calls.popleft()
                if len(self.calls) < self.max_per_min:
                    self.calls.append(now)
                    return
                wait = 60 - (now - self.calls[0])
            time.sleep(min(max(wait, 0.05), 5))

    def _work(self) -> None:
        while True:
            try:
                key, n, pairs = self.q.get(timeout=30)
            except queue.Empty:
                return                                              # idle workers end; the next request starts new ones
            try:
                if self.clock() < self.open_until:
                    self.stats["skipped_breaker"] += 1
                    continue
                self._make(key, n, pairs)
            except Exception as e:  # noqa: BLE001
                self._failed(e)
            finally:
                with self.lock:
                    self.queued.discard(key)
                self.q.task_done()

    def _make(self, key: str, n: int, pairs: list) -> None:
        texts = self.texts_fn(pairs)
        blocks = []
        for i, p in enumerate(pairs, 1):
            t = texts.get((p[0], str(p[1])))
            if t and (t.get("title") or t.get("summary")):
                blocks.append(f"[{i}] {t.get('title', '').strip()}\n{extract(t.get('summary', ''), 700)}".strip())
        if not blocks:
            return                                                  # nothing to summarise from: the caller keeps its fallback
        self._slot()
        out = clean(self.client.complete(SYSTEM, USER.format(articles="\n\n".join(blocks))))
        if not out:
            raise ValueError("empty or too short summary")
        with self.lock:
            self.cache[key] = {"text": out, "n": n, "at": self.clock(), "v": PROMPT_VERSION}
            self.fails = 0
            self.stats["made"] += 1
            self._save()

    def _failed(self, e: Exception) -> None:
        with self.lock:
            self.fails += 1
            self.stats["failed"] += 1
            if self.fails >= self.breaker_fails:
                self.open_until = self.clock() + self.breaker_cooldown
                self.fails = 0
        self.log(f"summary model call failed: {type(e).__name__}: {str(e)[:120]}")

    # ---- housekeeping ------------------------------------------------------------------------------------------------------
    def drain(self, timeout: float = 30.0) -> bool:
        """Wait until the queue is empty and idle (tests, shutdown)."""
        end = time.time() + timeout
        while time.time() < end:
            if self.q.unfinished_tasks == 0:
                return True
            time.sleep(0.02)
        return False

    def status(self) -> dict:
        return {"enabled": self.enabled, "cached": len(self.cache), "waiting": self.q.qsize(), "breaker_open": self.clock() < self.open_until,
                **self.stats}


def from_env(texts_fn: Callable[[list], dict], state_dir: Path, log: Callable[[str], None] = lambda m: None) -> SummaryService:
    g = lambda k, d: type(d)(os.environ.get(k, d))
    return SummaryService(GemmaClient(timeout=g("GEMMA_TIMEOUT_S", 40.0), max_tokens=g("GEMMA_MAX_TOKENS", 160)), texts_fn,
                          Path(os.environ.get("NEWS_SUMMARY_CACHE") or (state_dir / "bell_summaries.json")),
                          enabled=os.environ.get("GEMMA_ENABLED", "1") not in ("0", "false", "no"),
                          max_concurrency=g("GEMMA_MAX_CONCURRENCY", 2), max_per_min=g("GEMMA_MAX_PER_MIN", 30), queue_max=g("GEMMA_QUEUE_MAX", 40),
                          breaker_fails=g("GEMMA_BREAKER_FAILS", 3), breaker_cooldown=g("GEMMA_BREAKER_COOLDOWN_S", 120.0), log=log)
