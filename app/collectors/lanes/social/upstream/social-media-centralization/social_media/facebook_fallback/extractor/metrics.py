"""Timing / frequency statistics for the run log (per URL, per keyword, and averages)."""
from __future__ import annotations

from statistics import mean


def _avg(values: list[float], nd: int = 2) -> float | None:
    return round(mean(values), nd) if values else None


class KeywordStats:
    """Per keyword: how often it matched and how much scrape time those posts took.

    A post's time (its share of the profile scan + opening the post + downloading media) is split
    equally among the keywords that matched it, so keyword seconds add up to the real total.
    """

    def __init__(self):
        self.rows: dict[int | str, dict] = {}

    def add_post(self, keywords: list[str], ids: list, categories_by_kw: dict[str, str], seconds: float) -> None:
        if not keywords:
            return
        share = seconds / len(keywords)
        for kw, kid in zip(keywords, ids):
            row = self.rows.setdefault(kid, {"id": kid, "keyword": kw, "category": categories_by_kw.get(kw),
                                             "matched_posts": 0, "seconds_attributed": 0.0})
            row["matched_posts"] += 1
            row["seconds_attributed"] += share

    def as_list(self) -> list[dict]:
        out = []
        for r in sorted(self.rows.values(), key=lambda r: (-r["matched_posts"], str(r["keyword"]))):
            out.append({**r, "seconds_attributed": round(r["seconds_attributed"], 2),
                        "avg_seconds_per_match": round(r["seconds_attributed"] / r["matched_posts"], 2)})
        return out


def summarize(sources: list[dict], keywords: list[dict], enabled_keywords: int, run_seconds: float) -> dict:
    """The 'average frequency of both' block written at the END of each run log entry."""
    n_src = len(sources)
    scanned = [s["scanned"] for s in sources]
    matched = [s["matched"] for s in sources]
    secs = [s["duration_sec"] for s in sources]
    total_scanned, total_matched = sum(scanned), sum(matched)
    kw_matches = [k["matched_posts"] for k in keywords]
    kw_secs = [k["seconds_attributed"] for k in keywords]
    return {
        "run_seconds": round(run_seconds, 2),
        "urls": {
            "count": n_src,
            "total_seconds": round(sum(secs), 2),
            "avg_seconds_per_url": _avg(secs),
            "avg_posts_scanned_per_url": _avg(scanned),
            "avg_matching_posts_per_url": _avg(matched),                 # frequency
            "avg_matches_per_100_scanned_posts": round(100 * total_matched / total_scanned, 2) if total_scanned else None,
            "avg_seconds_per_scanned_post": round(sum(secs) / total_scanned, 2) if total_scanned else None,
        },
        "keywords": {
            "enabled": enabled_keywords,
            "matched": len(keywords),
            "never_matched": max(enabled_keywords - len(keywords), 0),
            "avg_matching_posts_per_matched_keyword": _avg(kw_matches),  # frequency
            "avg_matching_posts_per_enabled_keyword": round(sum(kw_matches) / enabled_keywords, 3) if enabled_keywords else None,
            "avg_seconds_per_matched_keyword": _avg(kw_secs),
            "avg_seconds_per_match": round(sum(kw_secs) / sum(kw_matches), 2) if sum(kw_matches) else None,
        },
        "definitions": {
            "duration_sec": "wall-clock seconds spent on the URL, including polite delays",
            "seconds_attributed": "scrape time of the posts that matched the keyword (scan share + post page + media download), split equally between the keywords of each post; delays excluded",
            "frequency": "number of matching posts (per URL, or per keyword)",
        },
    }


def format_report(sources: list[dict], keywords: list[dict], summary: dict) -> list[str]:
    lines = ["", "=" * 78, "TIME PER URL"]
    for s in sources:
        lines.append(f"  [{s['id']}] {s['name'][:34]:<34} {s['duration_sec']:>8.1f}s  scanned={s['scanned']:<3} "
                     f"matched={s['matched']:<3} comments={s['comments']:<4} files={s['media_downloaded']}")
    lines.append("TIME PER KEYWORD (matched keywords only)")
    for k in keywords[:40]:
        lines.append(f"  {str(k['keyword'])[:44]:<44} matches={k['matched_posts']:<3} {k['seconds_attributed']:>8.1f}s "
                     f"({k['avg_seconds_per_match']}s/match)")
    if len(keywords) > 40:
        lines.append(f"  ... {len(keywords) - 40} more in extraction_log.json")
    u, k = summary["urls"], summary["keywords"]

    def f(v, unit=""):
        return "-" if v is None else f"{v}{unit}"

    lines += ["AVERAGES",
              f"  URLs     : {f(u['avg_seconds_per_url'], 's')} per URL | {f(u['avg_matching_posts_per_url'])} matching posts "
              f"per URL | {f(u['avg_matches_per_100_scanned_posts'])} matches per 100 scanned posts",
              f"  Keywords : {f(k['avg_seconds_per_matched_keyword'], 's')} per matched keyword | "
              f"{f(k['avg_matching_posts_per_matched_keyword'])} matching posts per matched keyword | "
              f"{k['matched']}/{k['enabled']} keywords matched",
              "=" * 78]
    return lines
