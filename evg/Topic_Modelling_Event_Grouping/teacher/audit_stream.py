"""G5 audit on the stream: independent single Gemma vote (existing DOMAIN prompt + D00 rules, no kNN hints) on a random sample.
200 in_scope items -> primary-domain agreement with T2; 100 auto_d00 items -> estimated false-D00 rate (Gemma says in scope)."""
import os, sys, json, ast, asyncio, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import pandas as pd
import _gemma as G
src = ast.parse((pathlib.Path(__file__).resolve().parent / "g1_d00.py").read_text())
D00_RULES = next(n.value.value for n in src.body if isinstance(n, ast.Assign) and n.targets[0].id == "D00_RULES")
out = pathlib.Path(sys.argv[1]); conc = int(os.environ.get("TEACHER_CONC", "4"))


async def main():
    X = pd.read_parquet(out / "items_enriched.parquet")
    S = pd.concat([X[X.zone == "in_scope"].sample(200, random_state=5), X[X.zone == "auto_d00"].sample(100, random_state=5)])
    pool = await G.make_pool("audit_stream", conc); system = G.prompts.DOMAIN_SYSTEM + "\n" + D00_RULES
    vd, vt = set(G.prompts.DOMAINS), set(G.prompts.TOPICS); sem = asyncio.Semaphore(conc * 2)

    async def one(r):
        user = G.prompts.domain_user(r.text[:8000], None); err = None
        for _ in range(2):
            async with sem:
                obj, e = await G.ask(pool, system, user + (f"\n\nYour previous answer was invalid: {err}. Return corrected JSON only." if err else ""), G.schemas.DomainResult,
                                     temperature=0.0, sample=0, tag="audit", max_tokens=1200, retries=1)
            if obj is None:
                err = e; continue
            errs = G.validators.validate_domain(obj, r.text, vd, vt)
            if not errs:
                return {"item_uid": r.item_uid, "zone": r.zone, "t2_primary": r.primary_domain, "gemma_primary": obj.primary_domain, "gemma_topic": obj.topic_id, "t2_topic": r.topic_id,
                        "t2_other": json.dumps([d["domain"] for d in json.loads(r.domains) if d["role"] != "primary"]), "gemma_other": json.dumps([o.domain for o in obj.other_domains])}
            err = "; ".join(errs)[:400]
        return {"item_uid": r.item_uid, "zone": r.zone, "t2_primary": r.primary_domain, "gemma_primary": None}
    R = pd.DataFrame(await asyncio.gather(*[one(r) for r in S.itertuples()]))
    R.to_parquet(out / "audit_g5.parquet", index=False)
    ok = R[R.gemma_primary.notna()]; a = ok[ok.zone == "in_scope"]; d = ok[ok.zone == "auto_d00"]
    print(f"in_scope n={len(a)}: primary agreement {(a.t2_primary == a.gemma_primary).mean():.3f}; topic agreement when domain agrees {((a.t2_topic == a.gemma_topic)[a.t2_primary == a.gemma_primary]).mean():.3f}")
    print(f"auto_d00 n={len(d)}: Gemma also D00 {(d.gemma_primary == 'D00').mean():.3f} -> estimated false-D00 rate {(d.gemma_primary != 'D00').mean():.3f}; unresolved {int(R.gemma_primary.isna().sum())}")
    await pool.close()
asyncio.run(main())
