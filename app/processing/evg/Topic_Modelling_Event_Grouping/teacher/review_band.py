"""Settle the D00 review band of a run: Gemma 4-vote domain (existing DOMAIN prompt + D00 boundary rules v1, no kNN hints).
Usage: TEACHER_CONC=4 python teacher/review_band.py store/run_stream
Majority D00 -> zone 'gemma_d00' (kept, hidden by default); otherwise zone 'in_scope' with the voted primary domain/topic. Ties go to the in-scope domain (never silently drop news)."""
import os, sys, json, ast, asyncio, collections, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import pandas as pd
import _gemma as G

src = ast.parse((pathlib.Path(__file__).resolve().parent / "g1_d00.py").read_text())
D00_RULES = next(n.value.value for n in src.body if isinstance(n, ast.Assign) and n.targets[0].id == "D00_RULES")
out = pathlib.Path(sys.argv[1]); conc = int(os.environ.get("TEACHER_CONC", "4"))


async def main():
    O = pd.read_parquet(out / "items_cls.parquet"); R = O[O.zone == "review"]
    pool = await G.make_pool("review_band", conc)
    system = G.prompts.DOMAIN_SYSTEM + "\n" + D00_RULES
    vd, vt = set(G.prompts.DOMAINS), set(G.prompts.TOPICS)
    sem = asyncio.Semaphore(conc * 2)
    SAMPLES = [(0.0, 0), (0.3, 1), (0.3, 2), (0.3, 3)]

    async def vote(row, t, s):
        user = G.prompts.domain_user(row.text[:8000], None); err = None
        for _ in range(2):
            async with sem:
                obj, e = await G.ask(pool, system, user + (f"\n\nYour previous answer was invalid: {err}. Return corrected JSON only." if err else ""),
                                     G.schemas.DomainResult, temperature=t, sample=s, tag="rb", max_tokens=1200, retries=1)
            if obj is None:
                err = e; continue
            errs = G.validators.validate_domain(obj, row.text, vd, vt)
            if not errs:
                return obj
            err = "; ".join(errs)[:400]
        return None

    async def one(row):
        ok = [o for o in await asyncio.gather(*[vote(row, t, s) for t, s in SAMPLES]) if o is not None]
        if not ok:
            return {"item_uid": row.item_uid, "majority": None, "votes": "{}", "n_valid": 0}
        votes = collections.Counter(o.primary_domain for o in ok); top = max(votes.values()); c = [d for d, n in votes.items() if n == top]
        maj = c[0] if len(c) == 1 else min(c, key=lambda d: (d == "D00", d))
        return {"item_uid": row.item_uid, "majority": maj, "votes": json.dumps(dict(votes)), "n_valid": len(ok), "vote_share": round(votes[maj] / len(ok), 2),
                "topic": collections.Counter(o.topic_id for o in ok if o.primary_domain == maj).most_common(1)[0][0]}

    res = pd.DataFrame(await asyncio.gather(*[one(r) for r in R.itertuples()]))
    res.to_parquet(out / "review_votes.parquet", index=False)
    m = res.set_index("item_uid")
    for u, r in m.iterrows():
        i = O.index[O.item_uid == u][0]
        if r.majority is None or pd.isna(r.majority):
            continue
        if r.majority == "D00":
            O.at[i, "zone"] = "gemma_d00"; O.at[i, "primary_domain"] = "D00"
        else:
            O.at[i, "zone"] = "in_scope"; O.at[i, "primary_domain"] = r.majority; O.at[i, "topic_id"] = r.topic
    O.to_parquet(out / "items_cls.parquet", index=False)
    print("review band:", len(R), "->", O.zone.value_counts().to_dict(), "| unresolved:", int(res.majority.isna().sum()), flush=True)
    await pool.close()

asyncio.run(main())
