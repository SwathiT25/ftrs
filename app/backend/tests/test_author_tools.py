"""Tests for author/channel-scoped retrieval (mocked database).

Verifies:
- Author resolution: case-insensitive substring, prefix fallback for a near-miss
  spelling, and the explicit `author_not_found` payload
- The `max_per_author` lift for a single-author fetch (evidence.py's default of 3
  would otherwise truncate one author's whole feed to 3 items)
- The YouTube channel -> videos -> comments two-hop
- `list_authors` grouping/ordering and `name_contains` filtering
"""

from __future__ import annotations

from unittest.mock import MagicMock

from app.tools import author_tools


def _cursor(fetchall_sequence):
    """Cursor whose successive fetchall() calls return the given row batches."""
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    cur.fetchall = MagicMock(side_effect=list(fetchall_sequence))
    cur.execute = MagicMock()
    return cur


def _wire(monkeypatch, cur):
    conn = MagicMock()
    monkeypatch.setattr(author_tools, "get_connection", lambda: conn)
    monkeypatch.setattr(author_tools, "dict_cursor", lambda c: cur)
    return conn


def _capture_pack(monkeypatch, returns=None):
    calls = {}

    def fake_pack(hits, query, top_n, max_per_author, max_per_platform, use_reranker,
                   per_platform_quota=None):
        calls.update(hits=hits, query=query, top_n=top_n, max_per_author=max_per_author,
                      max_per_platform=max_per_platform, use_reranker=use_reranker)
        return returns if returns is not None else []

    monkeypatch.setattr(author_tools, "build_evidence_pack", fake_pack)
    monkeypatch.setattr(author_tools, "_trim", lambda evidence: evidence)
    return calls


class TestAuthorResolution:
    def test_exact_substring_match_is_used(self, monkeypatch):
        cur = _cursor([
            [{"author": "The Irrawaddy", "n": 120}],   # resolve
            [{"pk": "v1"}, {"pk": "v2"}],              # pks
        ])
        _wire(monkeypatch, cur)
        _capture_pack(monkeypatch)

        result = author_tools.get_content_by_author("youtube_videos", "Irrawaddy")

        assert result["stats"]["resolution"] == "exact_substring"
        assert result["stats"]["resolved_authors"][0]["author"] == "The Irrawaddy"
        assert "%Irrawaddy%" in cur.execute.call_args_list[0][0][1]

    def test_prefix_fallback_rescues_a_near_miss_spelling(self, monkeypatch):
        cur = _cursor([
            [],                                        # exact substring: no match
            [{"author": "The Irrawaddy", "n": 120}],   # prefix retry matches
            [{"pk": "v1"}],
        ])
        _wire(monkeypatch, cur)
        _capture_pack(monkeypatch)

        # "irrawadi" cannot substring-match "Irrawaddy"; the prefix retry can.
        result = author_tools.get_content_by_author("youtube_videos", "irrawadi news")

        assert result["stats"]["resolution"] == "prefix_heuristic"
        retry_pattern = cur.execute.call_args_list[1][0][1][0]
        assert retry_pattern.startswith("%irrawa")

    def test_unresolvable_author_returns_explicit_not_found(self, monkeypatch):
        cur = _cursor([
            [],                                        # exact
            [],                                        # prefix retry
            [{"author": "Some Channel", "n": 9}],      # nearby suggestions
        ])
        _wire(monkeypatch, cur)

        result = author_tools.get_content_by_author("youtube_videos", "nonexistent channel")

        stats = result["stats"]
        assert stats["author_not_found"] is True
        assert stats["requested_author"] == "nonexistent channel"
        assert stats["nearby_authors"] == [{"author": "Some Channel", "count": 9}]
        assert result["evidence"] == []

    def test_unknown_platform_and_empty_platform_are_rejected(self):
        assert "unknown platform" in author_tools.get_content_by_author("nope", "x")["error"]
        skipped = author_tools.get_content_by_author("whatsapp_posts", "x")
        assert skipped["stats"]["skipped"] is True


class TestEvidencePackHandoff:
    def test_single_author_fetch_lifts_the_per_author_cap(self, monkeypatch):
        cur = _cursor([
            [{"author": "The Irrawaddy", "n": 120}],
            [{"pk": f"v{i}"} for i in range(40)],
        ])
        _wire(monkeypatch, cur)
        calls = _capture_pack(monkeypatch)

        author_tools.get_content_by_author("youtube_videos", "Irrawaddy", top_n=20)

        # The whole point: every row shares one author, so the default cap of 3
        # would silently truncate the feed to 3 items.
        assert calls["max_per_author"] >= 20
        assert calls["max_per_platform"] >= 20
        assert calls["top_n"] == 20

    def test_reranker_only_runs_when_a_semantic_query_was_given(self, monkeypatch):
        cur = _cursor([[{"author": "A", "n": 1}], [{"pk": "p1"}]])
        _wire(monkeypatch, cur)
        calls = _capture_pack(monkeypatch)
        author_tools.get_content_by_author("twitter_posts", "A")
        assert calls["use_reranker"] is False

        cur = _cursor([[{"author": "A", "n": 1}], [{"pk": "p1"}]])
        _wire(monkeypatch, cur)
        calls = _capture_pack(monkeypatch)
        author_tools.get_content_by_author("twitter_posts", "A", semantic_query="floods")
        assert calls["use_reranker"] is True
        assert calls["query"] == "floods"

    def test_hits_are_recency_ranked_for_the_evidence_pipeline(self, monkeypatch):
        cur = _cursor([[{"author": "A", "n": 1}], [{"pk": "newest"}, {"pk": "older"}]])
        _wire(monkeypatch, cur)
        calls = _capture_pack(monkeypatch)

        author_tools.get_content_by_author("twitter_posts", "A")

        hits = calls["hits"]
        assert [h["pk"] for h in hits] == ["newest", "older"]
        assert hits[0]["rrf_score"] > hits[1]["rrf_score"]
        assert all(h["table"] == "twitter_posts" for h in hits)


class TestYoutubeChannelComments:
    def test_two_hop_channel_to_videos_to_comments(self, monkeypatch):
        cur = _cursor([
            [{"author": "The Irrawaddy", "n": 50}],              # resolve channel
            [{"pk": "vid1"}, {"pk": "vid2"}],                    # channel's videos
            [{"pk": "c1"}, {"pk": "c2"}, {"pk": "c3"}],          # comments on them
        ])
        _wire(monkeypatch, cur)
        calls = _capture_pack(monkeypatch)

        result = author_tools.get_youtube_comments_for_channel("irrawadi news", top_n=10)

        video_sql = cur.execute.call_args_list[1][0][0]
        comment_sql = cur.execute.call_args_list[2][0][0]
        assert "youtube_videos" in video_sql
        assert "youtube_comments" in comment_sql
        assert "video_id" in comment_sql
        assert cur.execute.call_args_list[2][0][1][0] == ["vid1", "vid2"]
        assert [h["pk"] for h in calls["hits"]] == ["c1", "c2", "c3"]
        assert result["stats"]["videos_matched"] == 2

    def test_commenter_diversity_cap_is_kept(self, monkeypatch):
        cur = _cursor([
            [{"author": "The Irrawaddy", "n": 50}],
            [{"pk": "vid1"}],
            [{"pk": f"c{i}"} for i in range(30)],
        ])
        _wire(monkeypatch, cur)
        calls = _capture_pack(monkeypatch)

        author_tools.get_youtube_comments_for_channel("Irrawaddy", top_n=20)

        # Here the "authors" are individual commenters, so the cap is wanted -
        # the opposite of the single-author fetch above.
        assert calls["max_per_author"] == author_tools.RETRIEVAL.max_per_author

    def test_channel_with_no_videos_reports_not_found(self, monkeypatch):
        cur = _cursor([[{"author": "Ghost Channel", "n": 0}], []])
        _wire(monkeypatch, cur)

        result = author_tools.get_youtube_comments_for_channel("Ghost")

        assert result["stats"]["author_not_found"] is True
        assert result["stats"]["resolution"] == "channel_has_no_videos"


class TestListAuthors:
    def test_groups_orders_and_filters(self, monkeypatch):
        cur = _cursor([[{"author": "BBC News", "n": 400}, {"author": "CNN", "n": 120}]])
        _wire(monkeypatch, cur)

        result = author_tools.list_authors("youtube_videos", name_contains="news", limit=5)

        sql, params = cur.execute.call_args[0]
        assert "GROUP BY" in sql and "ORDER BY n DESC" in sql
        assert params == ("%news%", 5)
        assert result["authors"][0] == {"author": "BBC News", "count": 400}
        assert result["stats"]["author_field"] == "channel_name"

    def test_unknown_platform_is_rejected(self):
        assert "unknown platform" in author_tools.list_authors("nope")["error"]
