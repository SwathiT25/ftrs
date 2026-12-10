"""Reciprocal Rank Fusion (RRF) for combining vector + keyword rankings,
plus the natural-key dedup step. Article/author diversity capping happens
later in evidence.py, once we've fetched enough content to know the author.
"""

RRF_K = 60  # standard RRF constant


def _doc_key(hit: dict) -> tuple[str, str]:
    return (hit["table"], hit["pk"])


def fuse_rrf(*ranked_lists: list[dict], k: int = RRF_K) -> list[dict]:
    """Each input is a list of {"table", "pk", "score", "rank", ...} sorted by rank.
    Returns a deduplicated, RRF-fused list sorted by combined score, with
    `source_ranks` recording provenance per source list for auditability.
    """
    fused: dict[tuple[str, str], dict] = {}

    for source_idx, ranked in enumerate(ranked_lists):
        for hit in ranked:
            key = _doc_key(hit)
            contribution = 1.0 / (k + hit["rank"])
            if key not in fused:
                fused[key] = {
                    "table": hit["table"],
                    "pk": hit["pk"],
                    "rrf_score": 0.0,
                    "source_ranks": {},
                }
            fused[key]["rrf_score"] += contribution
            fused[key]["source_ranks"][source_idx] = hit["rank"]

    result = sorted(fused.values(), key=lambda h: h["rrf_score"], reverse=True)
    for i, h in enumerate(result, start=1):
        h["fused_rank"] = i
    return result
