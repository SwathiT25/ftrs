"""Photo service: caching, merged requests, budgets, circuit breaker, privacy, licence filter (offline: mock HTTP)."""
import asyncio
import os
import sys

import httpx
import pytest

os.environ["PHOTO_CONTACT_EMAIL"] = "ops@example.org"      # Planespotters needs a real contact in the User-Agent

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "adsb_backend"))
import aircraft_photos as ap  # noqa: E402

PS_OK = {"photos": [{"id": "1", "thumbnail": {"src": "https://t.plnspttrs.net/a_280.jpg"}, "thumbnail_large": {"src": "https://t.plnspttrs.net/a_420.jpg"},
                     "link": "https://www.planespotters.net/photo/1", "photographer": "Ali Utkilbaev"}]}
COMMONS_OK = {"query": {"pages": {
    "1": {"index": 2, "imageinfo": [{"mime": "image/jpeg", "thumburl": "https://upload.wikimedia.org/free.jpg", "descriptionurl": "https://commons.wikimedia.org/wiki/File:Free.jpg",
                                     "extmetadata": {"LicenseShortName": {"value": "CC BY-SA 4.0"}, "Artist": {"value": "<a href='x'>Jane Doe</a>"}}}]},
    "2": {"index": 1, "imageinfo": [{"mime": "image/jpeg", "thumburl": "https://upload.wikimedia.org/nonfree.jpg", "descriptionurl": "u",
                                     "extmetadata": {"LicenseShortName": {"value": "All rights reserved"}, "Artist": {"value": "X"}}}]}}}}


class Conn:
    def __init__(self, store): self.s = store
    async def fetchrow(self, sql, kt, k): return self.s.get((kt, k))
    async def execute(self, sql, kt, k, status, source, thumb, link, credit, lic, ttl):
        self.s[(kt, k)] = {"key_type": kt, "key": k, "status": status, "source": source, "thumb_url": thumb, "link": link, "credit": credit, "license": lic}


class Pool:
    def __init__(self): self.store = {}
    def acquire(self):
        pool = self
        class Ctx:
            async def __aenter__(self): return Conn(pool.store)
            async def __aexit__(self, *a): return False
        return Ctx()


def make(handler):
    calls = []
    def wrapped(request):
        calls.append(request)
        return handler(request)
    svc = ap.PhotoService(client=httpx.AsyncClient(transport=httpx.MockTransport(wrapped), headers={"User-Agent": ap.USER_AGENT}))
    return svc, calls


def ok_handler(request):
    if "planespotters" in request.url.host:
        return httpx.Response(200, json=PS_OK if "8960EF" in str(request.url).upper() else {"photos": []})
    return httpx.Response(200, json=COMMONS_OK)


def run(coro): return asyncio.run(coro)


def test_airframe_photo_is_found_then_served_from_cache():
    svc, calls = make(ok_handler); pool = Pool()
    r = run(svc.lookup(pool, "8960ef", registration="A6-EDN", type_code="A388"))
    assert r["status"] == "found" and r["level"] == "airframe" and r["credit"] == "Ali Utkilbaev" and r["link"].endswith("/photo/1")
    n = len(calls)
    r2 = run(svc.lookup(pool, "8960EF", registration="A6-EDN", type_code="A388"))
    assert r2["status"] == "found" and len(calls) == n and svc.stats["cache_hit"] >= 1          # no second external call


def test_no_photo_falls_back_to_the_type_photo_and_both_negatives_are_cached():
    svc, calls = make(ok_handler); pool = Pool()
    r = run(svc.lookup(pool, "AAAAAA", type_code="C17"))
    assert r["level"] == "type" and r["source"] == "wikimedia" and r["license"].startswith("CC BY-SA") and r["credit"] == "Jane Doe"
    assert "nonfree" not in r["thumb_url"]                                                       # not freely licensed -> skipped
    n = len(calls)
    run(svc.lookup(pool, "AAAAAA", type_code="C17"))
    assert len(calls) == n                                                                       # airframe 'none' + type 'found' cached


def test_identical_simultaneous_requests_make_one_external_call():
    svc, calls = make(ok_handler); pool = Pool()
    async def many(): return await asyncio.gather(*[svc.lookup(pool, "8960EF", type_code="A388") for _ in range(25)])
    results = run(many())
    assert all(r["status"] == "found" for r in results)
    assert len([c for c in calls if "planespotters" in c.url.host]) == 1


def test_budget_exhaustion_returns_none_instantly_and_caches_nothing():
    svc, calls = make(ok_handler); pool = Pool()
    svc.ps_bucket = ap.TokenBucket(1.0, 1, 1)                      # one request per hour
    run(svc.lookup(pool, "111111"))
    r = run(svc.lookup(pool, "222222"))                            # over budget
    assert r["status"] == "none" and svc.stats["skipped_budget"] >= 1
    assert ("hex", "222222") not in pool.store                      # an unanswered question is not cached as 'no photo'


def test_rate_limit_response_opens_the_breaker_and_stops_calling():
    def handler(request):
        return httpx.Response(429, headers={"Retry-After": "120"}) if "planespotters" in request.url.host else httpx.Response(200, json=COMMONS_OK)
    svc, calls = make(handler); pool = Pool()
    r = run(svc.lookup(pool, "333333", type_code="C17"))
    assert r["level"] == "type"                                    # still answered, from the type photo
    ps_calls = len([c for c in calls if "planespotters" in c.url.host])
    for h in ("444444", "555555", "666666"):
        run(svc.lookup(pool, h, type_code="C17"))
    assert len([c for c in calls if "planespotters" in c.url.host]) == ps_calls == 1             # breaker open: no more calls
    assert not svc.ps_breaker.available()


def test_server_errors_back_off_after_three_failures():
    svc, calls = make(lambda req: httpx.Response(503) if "planespotters" in req.url.host else httpx.Response(200, json=COMMONS_OK)); pool = Pool()
    for h in ("111111", "222222", "333333", "444444", "555555"):
        run(svc.lookup(pool, h))
    assert len([c for c in calls if "planespotters" in c.url.host]) == 3


def test_military_and_watchlist_aircraft_are_never_looked_up_by_hex():
    svc, calls = make(ok_handler); pool = Pool()
    r = run(svc.lookup(pool, "8960EF", type_code="C17", sensitive=True))
    assert not [c for c in calls if "planespotters" in c.url.host] and r["level"] == "type" and svc.stats["skipped_sensitive"] == 1


def test_user_agent_names_the_app_and_a_contact():
    seen = {}
    def handler(request):
        seen["ua"] = request.headers.get("user-agent"); return httpx.Response(200, json={"photos": []})
    svc, _ = make(handler)
    run(svc.lookup(Pool(), "8960EF"))
    assert "FortressADSB" in seen["ua"] and "contact" in seen["ua"].lower()


def test_token_bucket_and_breaker_arithmetic():
    t = [0.0]
    b = ap.TokenBucket(1.0, 2, 100, clock=lambda: t[0])
    assert b.allow() and b.allow() and not b.allow()
    t[0] = 1.1
    assert b.allow() and not b.allow()
    br = ap.Breaker(clock=lambda: t[0])
    br.failure(retry_after=30, hard=True)
    assert not br.available(); t[0] += 31; assert br.available()


def test_without_a_contact_the_exact_lookup_is_not_attempted(monkeypatch):
    monkeypatch.setattr(ap, "PLANESPOTTERS_READY", False)
    svc, calls = make(ok_handler)
    r = run(svc.lookup(Pool(), "8960EF", type_code="A388"))
    assert not [c for c in calls if "planespotters" in c.url.host] and r["level"] == "type"


# --- V.2: provider calls go through the control channel when ADSB_CONTROL_DSN is set (05/12) ---
def test_control_mode_queues_then_serves_the_relay_answer(monkeypatch):
    svc, calls = make(ok_handler); pool = Pool()
    monkeypatch.setattr(ap, "CONTROL_DSN", "postgresql://x")
    answers = {}
    asked = []

    async def via(payload):
        asked.append(payload)
        return answers.get(payload["what"], ("unavailable", None))
    svc._via_control = via
    first = run(svc.lookup(pool, "8960ef", registration="A6-EDN", type_code="A388"))
    assert first["status"] == "none" and not calls                      # no internet call from the app
    assert [p["what"] for p in asked] == ["airframe", "type"] and pool.store == {}   # nothing cached while pending
    answers["airframe"] = ("found", {"source": "planespotters", "thumb_url": "https://t.plnspttrs.net/a_420.jpg",
                                     "link": "https://www.planespotters.net/photo/1", "credit": "A", "license": "c"})
    second = run(svc.lookup(pool, "8960ef", registration="A6-EDN", type_code="A388"))
    assert second["status"] == "found" and second["level"] == "airframe" and ("hex", "8960EF") in pool.store
    assert not calls
