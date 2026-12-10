"""Gemma 'cross' same-event labels for candidate pairs (our own cache file; max 2 concurrent requests). Output store/group_g2_spotcheck.parquet (id_a, id_b, same_event, reasoning)."""
import sys, json, asyncio, pathlib
import pandas as pd
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "teacher"))
import config


async def _run(texts_a, texts_b, ids_a, ids_b, conc=2):
    import _gemma as G
    import g2_pairs
    pool = await G.make_pool("group_g2", conc)
    sem = asyncio.Semaphore(conc)

    async def one(i):
        user = f"BOUNDARY EVIDENCE: none (A and B come from two separate articles)\n\nPART A:\n{texts_a[i][:6000]}\n\nPART B:\n{texts_b[i][:6000]}"
        async with sem:
            obj, err = await G.ask(pool, g2_pairs.CROSS_SYSTEM, user, G.schemas.SameEvent, temperature=0.0, tag="g2c", max_tokens=600)
        return {"id_a": ids_a[i], "id_b": ids_b[i], "same_event": None if obj is None else bool(obj.same_event), "reasoning": None if obj is None else obj.reasoning, "error": err}
    rows = await asyncio.gather(*[one(i) for i in range(len(ids_a))])
    await pool.close()
    return pd.DataFrame(rows)


def label_pairs(P, C, out=None, conc=2):
    clip = lambda i: f"{P.headline.iloc[i]}\n{P.summary.iloc[i]}\n{P.text.iloc[i]}"[:6000]
    df = asyncio.run(_run([clip(a) for a in C.a], [clip(b) for b in C.b], [P.item_uid.iloc[a] for a in C.a], [P.item_uid.iloc[b] for b in C.b], conc))
    if out:
        df.to_parquet(out, index=False)
    return df
