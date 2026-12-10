"""G8: labelled item pairs for the same-event (grouping) cross-encoder. Real positives are rare (stream: 10 multi-article events), so:
  real     mine hard candidate pairs among dated items (FAISS top-k on BGE-M3 headline+summary, different articles, publish gap <= 3 d)
           and label them with the G2 'cross' prompt (strict)  -> TEST set (+ extra train pairs)
  synpos   Gemma rewrites an item as ANOTHER outlet's report of the SAME specific event (new wording/lead/order, same facts)        -> positive
  synneg   Gemma writes a report of a DIFFERENT specific event with the same actors/topic (next-day follow-up, other incident)     -> hard negative
Synthetic pairs are train-only; evaluation uses real pairs only. Gemma <=4 concurrent here (shared server; every call goes through _gemma.ask -> pauses on gemma_pressure).
python teacher/g8_pairs.py real  [--max 900]        -> store/g8_real_pairs.parquet  (id_a, id_b, text_a, text_b, same_event, cos, gap_days, src)
python teacher/g8_pairs.py syn   [--n 700]          -> store/g8_syn_pairs.parquet   (id_a, id_b, text_a, text_b, label, kind)"""
import os, sys, json, asyncio, argparse, pathlib, random
from typing import Optional
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from pydantic import BaseModel, ConfigDict
import _gemma as G
import g2_pairs as G2

STORE = G.STORE


class _S(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Rewrite(_S):
    headline: str
    summary: str


REWRITE_SAME = """You are a news editor at a DIFFERENT outlet. Given a news item, write your outlet's own report of the SAME SPECIFIC EVENT.
Keep every fact that identifies the event (actors, action, place, date, numbers) accurate. Change the wording, the angle of the lead and the order of details; you may drop minor details or add generic context, but never add new incidents or invented facts.
Output JSON: headline (<=18 words), summary (2-3 sentences)."""

REWRITE_DIFF = """You are a news editor. Given a news item, write a report about a DIFFERENT specific event that a careless reader could confuse with it:
same topic and (some of) the same actors or place, but a different incident - for example a follow-up reaction or consequence on another day, a separate attack/decision/meeting elsewhere, or the next step in the same dispute.
The new item must clearly NOT be the same event (different action or different time/place) while sounding plausible. Do not copy the original headline.
Output JSON: headline (<=18 words), summary (2-3 sentences)."""


def hs(h, s, n=520):
    return f"{h or ''}. {s or ''}".strip()[:n]


def load_dated():
    I = pd.read_parquet(STORE / "items.parquet")
    for c in ("headline", "event_summary"):
        I[c] = I[c].fillna("")
    I["row"] = np.arange(len(I))
    D = I[I.published_date.notna() & I.source_table.isin(["trusted", "satp_updates", "satp_incidents"]) & (I.headline.str.len() > 10)].copy()
    D["day"] = pd.to_datetime(D.published_date.astype(str).str[:10], errors="coerce")
    return I, D[D.day.notna()].reset_index(drop=True)


def mine_real(max_pairs):
    """pool = the dated stream items (store/run_stream/items_enriched.parquet, READ ONLY) + the stream's own G2 candidate pairs; BGE-M3 embeddings aligned by emb_row"""
    import faiss
    R = STORE / "run_stream"
    D = pd.read_parquet(R / "items_enriched.parquet")
    for c in ("headline", "event_summary"):
        D[c] = D[c].fillna("")
    E = np.load(R / "emb_items.npy").astype(np.float32); E /= np.linalg.norm(E, axis=1, keepdims=True)
    D["day"] = pd.to_datetime(D.published_date.astype(str).str[:10], errors="coerce")
    D = D[D.day.notna() & (D.headline.str.len() > 10)].reset_index(drop=True)
    X = np.ascontiguousarray(E[D.emb_row.values]); idx = faiss.IndexFlatIP(X.shape[1]); idx.add(X)
    sims, nbr = idx.search(X, 10)
    key = {}
    for i in range(len(D)):
        for sc, j in zip(sims[i], nbr[i]):
            if j <= i or sc < 0.55 or D.article_id[i] == D.article_id[j]:
                continue
            gap = abs((D.day[i] - D.day[j]).days)
            if gap <= 3:
                key[(i, j)] = (float(sc), gap)
    pos = {u: i for i, u in enumerate(D.item_uid)}
    for r in pd.read_parquet(R / "g2_candidates.parquet").itertuples():          # include every pair the grouping pipeline itself proposed
        i, j = pos.get(r.item_uid_a), pos.get(r.item_uid_b)
        if i is not None and j is not None:
            i, j = min(i, j), max(i, j)
            key.setdefault((i, j), (float(E[D.emb_row[i]] @ E[D.emb_row[j]]), abs((D.day[i] - D.day[j]).days)))
    rows = sorted(key.items(), key=lambda kv: -kv[1][0])[:max_pairs]
    return pd.DataFrame([{"id_a": D.item_uid[i], "id_b": D.item_uid[j], "text_a": hs(D.headline[i], D.event_summary[i]), "text_b": hs(D.headline[j], D.event_summary[j]),
                          "cos": c, "gap_days": g, "full_a": G2.clip(D.headline[i], D.event_summary[i], D.text[i]), "full_b": G2.clip(D.headline[j], D.event_summary[j], D.text[j])}
                         for (i, j), (c, g) in rows])


def mine_real2(max_pairs, th=0.6, gap_max=7):
    """extra candidates from the full dated item set (items.parquet + emb_items.npy), excluding every pair already labelled (g8_real_pairs, spot-check)"""
    import faiss
    I = pd.read_parquet(STORE / "items.parquet")
    for c in ("headline", "event_summary"):
        I[c] = I[c].fillna("")
    E = np.load(STORE / "emb_items.npy").astype(np.float32); E /= np.linalg.norm(E, axis=1, keepdims=True)
    I["day"] = pd.to_datetime(I.published_date.astype(str).str[:10], errors="coerce")
    seen = set()
    for f in ("g8_real_pairs.parquet", "group_g2_spotcheck.parquet"):
        if (STORE / f).exists():
            q = pd.read_parquet(STORE / f); seen |= {frozenset(x) for x in zip(q.id_a, q.id_b)}
    D = I[I.day.notna() & (I.headline.str.len() > 10)].reset_index()
    X = np.ascontiguousarray(E[D["index"].values]); idx = faiss.IndexFlatIP(X.shape[1]); idx.add(X); sims, nbr = idx.search(X, 20)
    key = {}
    for i in range(len(D)):
        for sc, j in zip(sims[i], nbr[i]):
            if j > i and sc >= th and D.article_id[i] != D.article_id[j] and abs((D.day[i] - D.day[j]).days) <= gap_max and frozenset((D.item_uid[i], D.item_uid[j])) not in seen:
                key[(i, j)] = (float(sc), abs((D.day[i] - D.day[j]).days))
    rows = sorted(key.items(), key=lambda kv: -kv[1][0])[:max_pairs]
    return pd.DataFrame([{"id_a": D.item_uid[i], "id_b": D.item_uid[j], "text_a": hs(D.headline[i], D.event_summary[i]), "text_b": hs(D.headline[j], D.event_summary[j]),
                          "cos": c, "gap_days": g, "full_a": G2.clip(D.headline[i], D.event_summary[i], D.text[i]), "full_b": G2.clip(D.headline[j], D.event_summary[j], D.text[j])}
                         for (i, j), (c, g) in rows])


async def label_real(cand, conc):
    pool = await G.make_pool("g8", conc); sem = asyncio.Semaphore(conc * 2)

    async def one(r):
        user = f"BOUNDARY EVIDENCE: none (A and B come from two separate articles)\n\nPART A:\n{r.full_a[:5000]}\n\nPART B:\n{r.full_b[:5000]}"
        async with sem:
            obj, err = await G.ask(pool, G2.CROSS_SYSTEM, user, G.schemas.SameEvent, temperature=0.0, tag="g8real", max_tokens=600)
        return None if obj is None else bool(obj.same_event)
    out, done = [], 0
    res = await asyncio.gather(*[one(r) for r in cand.itertuples()])
    await pool.close()
    return res


async def synth(items, conc):
    pool = await G.make_pool("g8", conc); sem = asyncio.Semaphore(conc * 2)

    async def gen(system, r, tag, temp):
        user = f"ORIGINAL ITEM:\nHeadline: {r.headline}\nSummary: {r.event_summary}\nText: {r.text[:1800]}"
        async with sem:
            obj, err = await G.ask(pool, system, user, Rewrite, temperature=temp, tag=tag, max_tokens=500)
        return None if obj is None else (obj.headline.strip(), obj.summary.strip())

    async def one(r):
        pos, neg = await asyncio.gather(gen(REWRITE_SAME, r, "g8pos", 0.7), gen(REWRITE_DIFF, r, "g8neg", 0.8))
        return r.item_uid, pos, neg
    res = await asyncio.gather(*[one(r) for r in items.itertuples()])
    await pool.close()
    return res


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("mode"); ap.add_argument("--max", type=int, default=900); ap.add_argument("--n", type=int, default=700)
    ap.add_argument("--conc", type=int, default=4); a = ap.parse_args()
    if a.mode in ("real", "real2"):
        cand = mine_real(a.max) if a.mode == "real" else mine_real2(a.max)
        outf = "g8_real_pairs.parquet" if a.mode == "real" else "g8_real_pairs2.parquet"
        print("mined", len(cand), "pairs; cos range", round(cand.cos.min(), 3), round(cand.cos.max(), 3), "| gap<=1d", int((cand.gap_days <= 1).sum()), flush=True)
        lab = asyncio.run(label_real(cand, a.conc))
        cand["same_event"] = lab; cand["src"] = "real"
        cand = cand.dropna(subset=["same_event"]).drop(columns=["full_a", "full_b"]); cand["same_event"] = cand.same_event.astype(bool)
        cand.to_parquet(STORE / outf, index=False)
        print("labelled", len(cand), "| positives", int(cand.same_event.sum()), flush=True)
    else:
        I, D = load_dated()
        D = D[D.text.str.len() > 300].sample(frac=1, random_state=7).head(a.n).reset_index(drop=True)
        res = asyncio.run(synth(D, a.conc)); by = D.set_index("item_uid")
        rows = []
        for uid, pos, neg in res:
            r = by.loc[uid]
            if pos:
                rows.append({"id_a": uid, "id_b": uid + "~pos", "text_a": hs(r.headline, r.event_summary), "text_b": hs(*pos), "label": 1, "kind": "synpos"})
            if neg:
                rows.append({"id_a": uid, "id_b": uid + "~neg", "text_a": hs(r.headline, r.event_summary), "text_b": hs(*neg), "label": 0, "kind": "synneg"})
        df = pd.DataFrame(rows); df.to_parquet(STORE / "g8_syn_pairs.parquet", index=False)
        print("synthetic pairs", len(df), df.kind.value_counts().to_dict(), flush=True)


if __name__ == "__main__":
    main()
