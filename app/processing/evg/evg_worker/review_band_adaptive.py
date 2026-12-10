"""Review band with adaptive voting: a drop-in for TME's teacher/review_band.py (same input, same output files, same prompts and validation).

    python review_band_adaptive.py <out_dir>

TME's script asks Gemma four times per borderline item (one sample at temperature 0, three at 0.3) and takes the majority. Here two votes are asked first; when both name the same
primary domain the item is settled (2 calls), and only when they differ (or one is invalid) are the other two asked, giving the same four-vote majority as before. The decision rule
itself (majority, ties go to the in-scope domain, topic = most common topic of the winning domain) is TME's, unchanged.

Env: TEACHER_CONC (like TME's; the semaphore is 2 x this), EVG_REVIEW_MIN_VOTES (default 2; set 4 for the old behaviour). Writes <out>/review_stats.json with the calls made.
"""
import ast
import asyncio
import collections
import json
import os
import pathlib
import sys

from evg_paths import TME  # noqa: E402  (EVG_TME_DIR)
sys.path.insert(0, str(TME / "teacher"))
sys.path.insert(0, str(TME))
SAMPLES = [(0.0, 0), (0.3, 1), (0.3, 2), (0.3, 3)]               # TME's votes, in the same order


def decide(valid_votes):
    """valid_votes: list of (primary_domain, topic) of the valid votes -> (majority, topic, vote_share, n_valid) or None. TME's rule."""
    if not valid_votes:
        return None
    votes = collections.Counter(d for d, _ in valid_votes)
    top = max(votes.values())
    c = [d for d, n in votes.items() if n == top]
    maj = c[0] if len(c) == 1 else min(c, key=lambda d: (d == "D00", d))
    topic = collections.Counter(t for d, t in valid_votes if d == maj).most_common(1)[0][0]
    return maj, topic, round(votes[maj] / len(valid_votes), 2), len(valid_votes)


def settled_after(first_votes, min_votes):
    """True when the first `min_votes` votes are all valid and name the same primary domain: no further votes are needed."""
    if min_votes >= len(SAMPLES) or len(first_votes) < min_votes:
        return False
    return len({d for d, _ in first_votes}) == 1


def main():
    import pandas as pd
    import _gemma as G

    src = ast.parse((TME / "teacher" / "g1_d00.py").read_text())
    D00_RULES = next(n.value.value for n in src.body if isinstance(n, ast.Assign) and n.targets[0].id == "D00_RULES")
    out = pathlib.Path(sys.argv[1])
    conc = int(os.environ.get("TEACHER_CONC", "4"))
    min_votes = max(1, min(len(SAMPLES), int(os.environ.get("EVG_REVIEW_MIN_VOTES", "2"))))
    calls = [0]

    async def run():
        O = pd.read_parquet(out / "items_cls.parquet")
        R = O[O.zone == "review"]
        pool = await G.make_pool("review_band", conc)
        system = G.prompts.DOMAIN_SYSTEM + "\n" + D00_RULES
        vd, vt = set(G.prompts.DOMAINS), set(G.prompts.TOPICS)
        sem = asyncio.Semaphore(conc * 2)

        async def vote(row, t, s):
            user = G.prompts.domain_user(row.text[:8000], None)
            err = None
            for _ in range(2):
                async with sem:
                    calls[0] += 1
                    obj, e = await G.ask(pool, system, user + (f"\n\nYour previous answer was invalid: {err}. Return corrected JSON only." if err else ""),
                                         G.schemas.DomainResult, temperature=t, sample=s, tag="rb", max_tokens=1200, retries=1)
                if obj is None:
                    err = e
                    continue
                errs = G.validators.validate_domain(obj, row.text, vd, vt)
                if not errs:
                    return obj
                err = "; ".join(errs)[:400]
            return None

        async def one(row):
            first = [o for o in await asyncio.gather(*[vote(row, t, s) for t, s in SAMPLES[:min_votes]]) if o is not None]
            got = [(o.primary_domain, o.topic_id) for o in first]
            if not settled_after(got, min_votes):                  # disagreement (or an invalid vote): ask the remaining votes, as TME's script always does
                rest = [o for o in await asyncio.gather(*[vote(row, t, s) for t, s in SAMPLES[min_votes:]]) if o is not None]
                got += [(o.primary_domain, o.topic_id) for o in rest]
            d = decide(got)
            if d is None:
                return {"item_uid": row.item_uid, "majority": None, "votes": "{}", "n_valid": 0}
            maj, topic, share, n = d
            return {"item_uid": row.item_uid, "majority": maj, "votes": json.dumps(dict(collections.Counter(x for x, _ in got))), "n_valid": n, "vote_share": share, "topic": topic}

        res = pd.DataFrame(await asyncio.gather(*[one(r) for r in R.itertuples()]))
        res.to_parquet(out / "review_votes.parquet", index=False)
        m = res.set_index("item_uid")
        for u, r in m.iterrows():
            i = O.index[O.item_uid == u][0]
            if r.majority is None or pd.isna(r.majority):
                continue
            if r.majority == "D00":
                O.at[i, "zone"] = "gemma_d00"
                O.at[i, "primary_domain"] = "D00"
            else:
                O.at[i, "zone"] = "in_scope"
                O.at[i, "primary_domain"] = r.majority
                O.at[i, "topic_id"] = r.topic
        O.to_parquet(out / "items_cls.parquet", index=False)
        (out / "review_stats.json").write_text(json.dumps({"items": len(R), "gemma_calls": calls[0], "min_votes": min_votes}))
        print("review band:", len(R), "->", O.zone.value_counts().to_dict(), "| unresolved:", int(res.majority.isna().sum()), "| calls:", calls[0], flush=True)
        await pool.close()

    asyncio.run(run())


if __name__ == "__main__":
    main()
