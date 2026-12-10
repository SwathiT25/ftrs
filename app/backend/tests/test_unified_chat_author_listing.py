"""Author listing: "latest N posts from @handle on X" lists that account's newest posts (2026-10-14 regression:
the planner left author/platforms empty and Social answered "no usable evidence" for an account with 1,637 posts)."""
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from unified_chat.adapters import social as S
from unified_chat.contracts import (BranchStatus, ChatMode, RequestContext, RetrievalQuery, SourcePlan, TimeScope,
                                    UnifiedPlan)
from unified_chat.orchestrator import UnifiedOrchestrator

AS_OF = datetime(2026, 10, 14, 12, tzinfo=timezone.utc)


def _ctx(q, strict=False):
    scope = TimeScope(as_of=AS_OF, start_utc=AS_OF - timedelta(days=7), end_utc=None, strict=strict,
                      mode="recent" if strict else "default_recent")
    return RequestContext(owner_id="t", submitted_query=q, mode=ChatMode.SOCIAL, request_id=uuid4(), as_of=AS_OF,
                          scope=scope, deadline=time.monotonic() + 40)


def test_listing_size():
    assert S._listing_size(_ctx("latest 5 posts from @Rational314159 on X")) == 5
    assert S._listing_size(_ctx("latest 5 X post from @Rational314159")) == 5
    assert S._listing_size(_ctx("recent tweets by @abc")) == S.DEFAULT_LISTING_SIZE
    assert S._listing_size(_ctx("what is @abc saying about Kashmir")) is None
    assert S._listing_size(_ctx("last 99 posts from @abc")) == S.MAX_EVIDENCE


def _uplan(**sub):
    q = RetrievalQuery(id="s1", semantic_query="posts", keyword_query="@Rational314159", **sub)
    return UnifiedPlan(standalone_query="q", india_relevance="none", route="listing",
                       social=SourcePlan(source="social", subqueries=(q,)))


def test_handle_hint_sets_author_and_platform():
    out = UnifiedOrchestrator._apply_handle_hints(_uplan(), "latest 5 posts from @Rational314159 on X")
    q = out.social.subqueries[0]
    assert q.author == "Rational314159" and q.platforms == ("twitter",)


def test_handle_hint_keeps_planner_values_and_ignores_two_handles():
    out = UnifiedOrchestrator._apply_handle_hints(_uplan(author="someone", platforms=("reddit",)), "posts from @abc on X")
    assert out.social.subqueries[0].author == "someone" and out.social.subqueries[0].platforms == ("reddit",)
    out2 = UnifiedOrchestrator._apply_handle_hints(_uplan(), "compare @abc and @def on X")
    assert out2.social.subqueries[0].author is None


def test_handle_hint_ignores_email_and_news_only():
    assert UnifiedOrchestrator._apply_handle_hints(_uplan(), "mail me at a@b.com").social.subqueries[0].author is None
    news_only = UnifiedPlan(standalone_query="q", india_relevance="none", route="analysis",
                            news=SourcePlan(source="news", subqueries=(RetrievalQuery(id="n1", semantic_query="x", keyword_query="x"),)))
    assert UnifiedOrchestrator._apply_handle_hints(news_only, "@abc") is news_only


class _FakeRuntime:
    def __init__(self, posts):
        self.posts = posts          # pk -> (author, ts, text)
        self.listed_with = None

    def list_author_pks(self, table, author, context, limit):
        self.listed_with = context
        rows = [(pk, ts) for pk, (a, ts, _) in self.posts.items() if a.lower() == author.lower()]
        return [pk for pk, _ in sorted(rows, key=lambda r: r[1], reverse=True)][:limit]

    def fetch_content(self, hits, context, authors):
        return {(h["table"], h["pk"]): {"text": self.posts[h["pk"]][2], "url": f"https://x.com/i/{h['pk']}",
                                        "author": self.posts[h["pk"]][0], "timestamp": self.posts[h["pk"]][1],
                                        "platform": "twitter", "timestamp_precision": "exact"} for h in hits}


def test_author_listing_newest_first_case_insensitive_and_ignores_recent_window():
    posts = {str(i): ("rational314159" if i % 2 else "Rational314159", AS_OF - timedelta(days=10 + i), f"post {i}")
             for i in range(1, 9)}
    rt = _FakeRuntime(posts)
    plan = SourcePlan(source="social", subqueries=(RetrievalQuery(id="s1", semantic_query="p", keyword_query="p",
                                                                  author="Rational314159", platforms=("twitter",)),))
    adapter = S.SocialAdapter(runtime_factory=lambda: rt)
    ctx = _ctx("latest 5 posts from @Rational314159 on X")
    res = adapter._author_listing(plan, ctx, rt, {"s1": ("twitter_posts",)}, [], 5)
    assert res.status == BranchStatus.COMPLETE and len(res.evidence) == 5
    times = [e.published_at for e in res.evidence]
    assert times == sorted(times, reverse=True)                 # newest first
    assert all(p < AS_OF - timedelta(days=7) for p in times)    # older than the 7-day default window: not filtered
    assert rt.listed_with.scope.start_utc is None               # non-strict: no window applied to the listing


def test_author_listing_no_posts_reports_it():
    rt = _FakeRuntime({})
    plan = SourcePlan(source="social", subqueries=(RetrievalQuery(id="s1", semantic_query="p", keyword_query="p", author="nobody"),))
    res = S.SocialAdapter(runtime_factory=lambda: rt)._author_listing(plan, _ctx("latest posts @nobody"), rt, {"s1": ("twitter_posts",)}, [], 5)
    assert res.status == BranchStatus.NO_HITS and any("nobody" in l for l in res.limitations)


class _FuzzyRuntime(_FakeRuntime):
    def closest_author(self, table, author):
        import difflib
        names = {a.lower(): a for a, _, _ in self.posts.values()}
        m = difflib.get_close_matches(author.lstrip("@").lower(), list(names), n=1, cutoff=S.AUTHOR_MATCH_CUTOFF)
        return names[m[0]] if m else None


def _posts():
    return {str(i): ("Rational314159", AS_OF - timedelta(days=i), f"post {i}") for i in range(1, 7)}


def test_typo_handle_uses_closest_account_and_says_so():
    rt = _FuzzyRuntime(_posts())
    plan = SourcePlan(source="social", subqueries=(RetrievalQuery(id="s1", semantic_query="p", keyword_query="p", author="Rationl314159"),))
    res = S.SocialAdapter(runtime_factory=lambda: rt)._author_listing(plan, _ctx("latest 3 posts from @Rationl314159"), rt, {"s1": ("twitter_posts",)}, [], 3)
    assert res.status == BranchStatus.COMPLETE and len(res.evidence) == 3
    assert any("closest matching" in l and "@Rational314159" in l for l in res.limitations)


def test_unrelated_handle_is_not_substituted():
    rt = _FuzzyRuntime(_posts())
    plan = SourcePlan(source="social", subqueries=(RetrievalQuery(id="s1", semantic_query="p", keyword_query="p", author="someoneelse"),))
    res = S.SocialAdapter(runtime_factory=lambda: rt)._author_listing(plan, _ctx("latest posts from @someoneelse"), rt, {"s1": ("twitter_posts",)}, [], 3)
    assert res.status == BranchStatus.NO_HITS


def test_planner_platform_x_resolves_to_twitter():
    """Social-only mode: the planner wrote platforms=["X"]; it must resolve to twitter, not 'unsupported'."""
    rt = _FuzzyRuntime(_posts())
    plan = SourcePlan(source="social", subqueries=(RetrievalQuery(id="s1", semantic_query="p", keyword_query="p",
                                                                  author="Rational314159", platforms=("X",)),))
    adapter = S.SocialAdapter(runtime_factory=lambda: rt)
    res = adapter._retrieve_sync(plan, _ctx("latest 5 posts from @Rational314159 on X"))
    assert res.status == BranchStatus.COMPLETE and len(res.evidence) == 5
    assert not any("unsupported" in l for l in res.limitations)


def test_author_name_cache_uses_a_real_clock():
    """Regression: `from datetime import time` shadowed `import time`, so the name cache raised AttributeError."""
    assert callable(S._monotonic) and isinstance(S._monotonic(), float)


class _OneSlowTableRuntime(_FakeRuntime):
    def list_author_pks(self, table, author, context, limit):
        if table == "telegram_posts":
            raise RuntimeError("canceling statement due to statement timeout")
        return super().list_author_pks(table, author, context, limit)


def test_one_slow_table_does_not_discard_the_other_tables_posts():
    # Live 22/10/2026: "posts of @ArianaNews_" (no platform named) listed every table; telegram_posts timed out and the
    # whole branch failed although twitter_posts had 11 posts.
    posts = {str(i): ("ArianaNews_", AS_OF - timedelta(hours=i), f"post {i}") for i in range(1, 4)}
    rt = _OneSlowTableRuntime(posts)
    plan = SourcePlan(source="social", subqueries=(RetrievalQuery(id="s1", semantic_query="p", keyword_query="p",
                                                                  author="ArianaNews_"),))
    res = S.SocialAdapter(runtime_factory=lambda: rt)._author_listing(
        plan, _ctx("latest posts of @ArianaNews_"), rt, {"s1": ("twitter_posts", "telegram_posts")}, [], 10)
    assert res.status == BranchStatus.COMPLETE and len(res.evidence) == 3
    assert any("Telegram could not be searched in time" in l for l in res.limitations)


def test_listing_fails_only_when_every_table_failed():
    rt = _OneSlowTableRuntime({})
    plan = SourcePlan(source="social", subqueries=(RetrievalQuery(id="s1", semantic_query="p", keyword_query="p",
                                                                  author="x"),))
    import pytest
    with pytest.raises(RuntimeError):
        S.SocialAdapter(runtime_factory=lambda: rt)._author_listing(
            plan, _ctx("latest posts of @x"), rt, {"s1": ("telegram_posts",)}, [], 10)


def test_social_db_timeout_default_and_override(monkeypatch):
    monkeypatch.delenv("UNIFIED_CHAT_SOCIAL_DB_TIMEOUT_MS", raising=False)
    assert S._db_timeout_ms() == 10000
    for raw, want in (("20000", 20000), ("100", 500), ("999999", 60000), ("abc", 10000)):
        monkeypatch.setenv("UNIFIED_CHAT_SOCIAL_DB_TIMEOUT_MS", raw)
        assert S._db_timeout_ms() == want
