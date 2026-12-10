"""Multi-endpoint Gemma client (OpenAI-compatible): health check, least-in-flight balancing,
per-endpoint circuit breaker, sha1 JSONL cache, grammar (json_schema) or free-JSON mode.
Failures are raised/returned, never silently replaced by a default label."""
import asyncio, hashlib, json, re, time, pathlib
from dataclasses import dataclass, field
import httpx
import config


@dataclass
class Endpoint:
    url: str
    key: str
    sem: asyncio.Semaphore
    inflight: int = 0
    fails: int = 0
    paused_until: float = 0.0
    live: bool = False
    note: str = ""
    calls: int = 0


class GemmaPool:
    def __init__(self, cache_path: pathlib.Path, endpoints=None, keys=None, model=None):
        urls = endpoints or config.ENDPOINTS
        ks = keys or config.KEYS
        self.model = model or config.MODEL
        self.eps = [Endpoint(u.rstrip("/"), k, asyncio.Semaphore(config.PER_ENDPOINT_CONCURRENCY)) for u, k in zip(urls, ks)]
        self.cache_path = cache_path
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache = {}
        if cache_path.exists():
            for line in cache_path.read_text().splitlines():
                try:
                    r = json.loads(line); self.cache[r["key"]] = r["v"]
                except Exception:
                    pass
        self._lock = asyncio.Lock()
        self.client = httpx.AsyncClient(timeout=config.TIMEOUT_S)

    def _headers(self, ep):
        return {} if ep.key in config.PLACEHOLDER_KEYS or ep.key == "none" else {"Authorization": f"Bearer {ep.key}"}

    async def health(self):
        for ep in self.eps:
            if ep.key in config.PLACEHOLDER_KEYS:
                ep.live, ep.note = False, "no API key configured"; continue
            try:
                r = await self.client.get(ep.url + "/models", headers=self._headers(ep), timeout=10)
                if r.status_code != 200:
                    ep.live, ep.note = False, f"HTTP {r.status_code}"; continue
                ids = [m.get("id") for m in r.json().get("data", [])]
                if self.model not in ids:
                    ep.live, ep.note = False, f"model {self.model} not served (has {ids})"; continue
                ep.live, ep.note = True, "ok"
            except Exception as e:  # noqa: BLE001
                ep.live, ep.note = False, f"{type(e).__name__}: {e}"
        return [(e.url, e.live, e.note) for e in self.eps]

    def _pick(self, prefer=None, exclude=()):
        now = time.time()
        cand = [e for e in self.eps if e.live and e.paused_until <= now and e.url not in exclude]
        if not cand:
            return None
        if prefer is not None:
            live = [e for e in self.eps if e.live]
            if live:
                p = live[prefer % len(live)]
                if p in cand:
                    return p
        return min(cand, key=lambda e: e.inflight)

    async def chat(self, system, user, schema=None, schema_name="out", temperature=0.0, max_tokens=4096,
                   mode="grammar", sample=0, prefer=None, tag=""):
        ck = hashlib.sha1(json.dumps([self.model, system, user, schema, temperature, mode, sample, max_tokens], sort_keys=True).encode()).hexdigest()
        if ck in self.cache:
            return {**self.cache[ck], "cached": True}
        body = {"model": self.model, "temperature": temperature, "max_tokens": max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if schema is not None and mode == "grammar":
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": schema_name, "schema": schema, "strict": True}}
        tried, last = [], None
        for attempt in range(3 * max(1, len(self.eps))):
            ep = self._pick(prefer if attempt == 0 else None, exclude=tried[-1:] if len(self.eps) > 1 else ())
            if ep is None:
                await asyncio.sleep(2); continue
            async with ep.sem:
                ep.inflight += 1
                t0 = time.time()
                try:
                    r = await self.client.post(ep.url + "/chat/completions", json=body, headers=self._headers(ep))
                    if r.status_code in (429, 500, 502, 503, 504):
                        raise RuntimeError(f"HTTP {r.status_code}")
                    r.raise_for_status()
                    j = r.json()
                    ep.fails = 0; ep.calls += 1
                    msg = j["choices"][0]["message"]
                    res = {"raw": msg.get("content") or "", "endpoint": ep.url, "usage": j.get("usage"),
                           "latency_s": round(time.time() - t0, 2), "tag": tag, "cached": False}
                    async with self._lock:
                        self.cache[ck] = res
                        with open(self.cache_path, "a") as f:
                            f.write(json.dumps({"key": ck, "v": res}) + "\n")
                    return res
                except Exception as e:  # noqa: BLE001
                    last = e; tried.append(ep.url); ep.fails += 1
                    if ep.fails >= 6:
                        ep.paused_until = time.time() + 120
                    await asyncio.sleep(min(1.5 * (attempt + 1), 8))
                finally:
                    ep.inflight -= 1
        raise RuntimeError(f"all endpoints failed: {last!r}")

    async def close(self):
        await self.client.aclose()


_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


def parse_json(raw: str):
    m = _JSON_RE.search(raw or "")
    if not m:
        raise ValueError(f"no JSON object in response: {raw[:200]!r}")
    return json.loads(m.group(0))
