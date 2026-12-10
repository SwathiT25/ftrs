"""G1: D00 hard set. Mine ~400 borderline items (train role only; dev/held-out stay untouched) and re-vote the existing DOMAIN prompt 4x with a D00 boundary-rules
paragraph appended -> store/teacher_g1_d00.parquet (item_uid, votes, majority, vote_share, d00_votes, other flags).
Neighbour hints are NOT given (kNN is unreliable for D00)."""
import os, sys, json, asyncio, collections, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import numpy as np, pandas as pd
import _gemma as G

D00_RULES = """
D00 BOUNDARY RULES v1 (apply before choosing D00):
- Space, science and technology news is in scope ONLY with a security, defence or state-capability angle (military launch, missile or ASAT test, strategic competition, cyber/hybrid threat); a commercial launch, research result, gadget or consumer-tech story is D00.
- Ceremonies, commemorations, awards and festivals are D00, UNLESS the item is a surrender, peace or security event (e.g. a militant surrender ceremony is D09).
- Local community, lifestyle, health, sports, entertainment, education, recruitment and routine notices are D00.
- Anything naming militant groups, armed forces, police operations, coast guard, border incidents, sanctions, weapons, or an attack/killing/abduction is NOT D00.
- Disasters and relief: a natural disaster with displaced people, deaths or aid delivery is D08, not D00; a purely local clean-up or volunteer story with no harm/aid angle stays D00.
- Pure commentary or opinion with no current event is still classified by its subject; use D00 only if the subject itself is out of scope."""


def mine(n_target=400):
    I = pd.read_parquet(G.STORE / "items.parquet")
    I = I[I.primary_domain.notna()].reset_index(drop=True)
    oof = np.load(G.STORE / "t2_oof.npz")
    tr = I[I.role == "train"].reset_index(drop=True)
    assert len(tr) == len(oof["gate"]), (len(tr), len(oof["gate"]))
    s = (oof["gate"] + oof["prim"][:, 0]) / 2
    is00 = (tr.primary_domain == "D00").values
    leg_dom = tr.legacy_topic.fillna("").str.split(".").str[0].values
    f = pd.DataFrame({"item_uid": tr.item_uid, "score": s,
                      "f_unc": (s > 0.1) & (s < 0.9), "f_vote": (tr.vote_share.fillna(1) < 1).values,
                      "f_dis": is00 != (s >= 0.5), "f_knn": (tr.knn_domain.fillna("") == "D00").values != is00,
                      "f_leg": ((leg_dom == "D00") != is00) & (leg_dom != "")})
    f["nflags"] = f[["f_unc", "f_vote", "f_dis", "f_knn", "f_leg"]].sum(1)
    f["plaus"] = (s > 0.03) | is00 | f.f_knn | f.f_leg
    f["pri"] = f.nflags * 10 - np.abs(s - 0.5)
    pick = f[f.plaus & (f.nflags > 0)].sort_values("pri", ascending=False).head(n_target)
    print("mined", len(pick), "flag counts:", {c: int(pick[c].sum()) for c in ["f_unc", "f_vote", "f_dis", "f_knn", "f_leg"]},
          "| Gemma primary D00 among picked:", int(is00[pick.index].sum()), flush=True)
    return pick.merge(tr[["item_uid", "headline", "text", "primary_domain", "topic_id", "vote_share"]], on="item_uid")


async def main(conc=4):
    pick = mine()
    pool = await G.make_pool("g1", conc)
    system = G.prompts.DOMAIN_SYSTEM + "\n" + D00_RULES
    valid_dom, valid_top = set(G.prompts.DOMAINS), set(G.prompts.TOPICS)
    sem = asyncio.Semaphore(conc * 2)
    SAMPLES = [(0.0, 0), (0.3, 1), (0.3, 2), (0.3, 3)]

    async def vote(row, t, s):
        text = row.text[:8000]
        user = G.prompts.domain_user(text, None)
        err = None
        for attempt in range(2):
            async with sem:
                obj, e = await G.ask(pool, system, user + (f"\n\nYour previous answer was invalid: {err}. Return corrected JSON only." if err else ""),
                                     G.schemas.DomainResult, temperature=t, sample=s, tag="g1", max_tokens=1200, retries=1)
            if obj is None:
                err = e; continue
            errs = G.validators.validate_domain(obj, row.text, valid_dom, valid_top)
            if not errs:
                return obj
            err = "; ".join(errs)[:400]
        return None

    async def one(row):
        objs = await asyncio.gather(*[vote(row, t, s) for t, s in SAMPLES])
        ok = [o for o in objs if o is not None]
        if not ok:
            return None
        votes = collections.Counter(o.primary_domain for o in ok)
        top = max(votes.values()); cands = [d for d, c in votes.items() if c == top]
        maj = cands[0] if len(cands) == 1 else min(cands, key=lambda d: (d == "D00", d))     # tie -> prefer in-scope (never silently drop news)
        others = collections.Counter(od.domain for o in ok for od in o.other_domains)
        return {"item_uid": row.item_uid, "votes": json.dumps(dict(votes)), "majority": maj, "vote_share": round(votes[maj] / len(ok), 2),
                "n_valid": len(ok), "d00_votes": votes.get("D00", 0), "other_domains": json.dumps(dict(others)),
                "topic_majority": collections.Counter(o.topic_id for o in ok if o.primary_domain == maj).most_common(1)[0][0],
                "reasoning": ok[0].reasoning, "gemma_old_primary": row.primary_domain, "gate_score": round(float(row.score), 4),
                "flags": int(row.nflags)}

    rows = [r for r in await asyncio.gather(*[one(r) for r in pick.itertuples()]) if r]
    df = pd.DataFrame(rows)
    df.to_parquet(G.STORE / "teacher_g1_d00.parquet", index=False)
    print("G1 done: items", len(df), "of", len(pick), "| majority dist", df.majority.value_counts().to_dict(), flush=True)
    print("vote share mean %.3f; unanimous %.3f; D00-majority %d; changed vs old Gemma primary %d (to D00: %d, from D00: %d)" % (
        df.vote_share.mean(), (df.vote_share == 1).mean(), (df.majority == "D00").sum(), (df.majority != df.gemma_old_primary).sum(),
        ((df.majority == "D00") & (df.gemma_old_primary != "D00")).sum(), ((df.majority != "D00") & (df.gemma_old_primary == "D00")).sum()), flush=True)
    await pool.close()

asyncio.run(main(int(os.environ.get("TEACHER_CONC", "4"))))
