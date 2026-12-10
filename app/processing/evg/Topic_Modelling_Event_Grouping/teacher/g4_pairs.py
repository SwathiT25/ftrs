"""G4: blind pairwise severity judgements per domain -> store/teacher_g4_pairs.parquet (feeds the Bradley-Terry fit of per-domain severity weights).
~150 same-domain item pairs per domain D01-D09 from tier-A train items; each pair asked in both A/B orders (consistency check); temperature 0."""
import os, sys, json, asyncio, random, collections, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import numpy as np, pandas as pd
import _gemma as G
from pydantic import BaseModel, ConfigDict
from typing import Literal

RUBRIC = {
    "D01": "Conflict, coercion and security: number of deaths and injuries; position on the ladder protest < riot < repression/violence against civilians < armed clash/battle < explosion or air/missile strike < interstate war; weapon class (small arms < artillery < air/missile < WMD threat); state-vs-state vs sub-state; targeting of civilians; crowd size; explicit threats of force.",
    "D02": "Political, diplomatic and governance: significance of the action (routine statement < protest note < summoning ambassador < sanctions/expulsion < severing ties/treaty withdrawal); rank of the actors (head of state > minister > official); rupture or constitutional crisis; number of states involved; binding vs symbolic outcome.",
    "D03": "Economic, trade and infrastructure: monetary value (relative to the economies involved); breadth of sanctions (single entity < sector < whole economy); size of tariffs; criticality of the commodity or sector (energy, food, semiconductors, critical minerals); duration and scope of disruption.",
    "D04": "Maritime security: type of incident (routine patrol/drill < harassment/boarding < seizure/hijack < attack on a vessel < sinking/casualties); chokepoint or strategic sea lane involved (Hormuz, Bab-el-Mandeb, Malacca, Taiwan Strait, South China Sea); vessel type and tonnage; navy vs coast guard vs militia; impact on shipping and insurance.",
    "D05": "Military and defence: strategic weight (nuclear or long-range missile test, major deployment or exercise > procurement or budget > routine cooperation); force size; value of contracts; proximity to contested areas; first-of-its-kind capability; signalling to a named adversary.",
    "D06": "Borders, territory and transboundary resources: shots fired, incursion or clash > build-up or fencing > diplomatic dispute; casualties; area or population affected; militarisation; suspension or violation of boundary or water treaties; third-party involvement.",
    "D07": "Technology, cyber and hybrid security: functional impact and disruption; critical-infrastructure sector hit; scale (records, users, systems); duration; state attribution; ransomware or destructive attack > data theft > scam or minor intrusion; disinformation reach.",
    "D08": "Humanitarian and civilian security: number of people affected, displaced or killed; access constraints for aid; hazard category (conflict, famine, epidemic, disaster); speed of deterioration; vulnerable groups; scale of the response needed.",
    "D09": "Terrorism, insurgency and internal security: deaths and injuries; attack type (suicide/vehicle bomb, mass-casualty attack > IED/ambush > assassination > arrests, surrender); target (civilians or security forces, crowded or symbolic place); major or new group; simultaneous attacks; peace-process impact.",
}


class Pair(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reasoning: str
    more_severe: Literal["A", "B", "tie"]


def system(dom):
    return (f"You judge which of two news items describes the MORE SEVERE event, for the domain: {RUBRIC[dom]}\n"
            "Judge only the main event of each item and only on this rubric (impact, magnitude and consequence), not on how well it is written or how much coverage it has. "
            "If the two are about equally severe, answer tie.\nOutput JSON: reasoning (<=40 words), more_severe (A, B or tie).")


def render(r):
    return f"HEADLINE: {r.headline}\nSUMMARY: {r.event_summary}\nTEXT: {r.text[:2500]}"


def build(n_per_domain=150, pool_size=100, seed=11):
    rng = random.Random(seed)
    I = pd.read_parquet(G.STORE / "items.parquet")
    I = I[(I.role == "train") & (I.tier == "A") & I.primary_domain.isin([f"D0{i}" for i in range(1, 10)]) & (I.text.str.len().between(300, 20000))]
    rows = []
    for d, g in I.groupby("primary_domain"):
        g = g.drop_duplicates("article_id")
        ids = list(g.item_uid); rng.shuffle(ids); ids = ids[:pool_size]
        seen, pairs = set(), []
        for _ in range(8):
            if len(pairs) >= n_per_domain:
                break
            p = ids[:]; rng.shuffle(p)
            for a, b in zip(p[::2], p[1::2]):
                key = frozenset((a, b))
                if key not in seen and len(pairs) < n_per_domain:
                    seen.add(key); pairs.append((a, b))
        rows += [(d, a, b) for a, b in pairs]
        print(d, "pool", len(ids), "pairs", len(pairs))
    return pd.DataFrame(rows, columns=["domain", "item_uid_a", "item_uid_b"]), I.set_index("item_uid")


async def main(conc=4):
    P, I = build()
    pool = await G.make_pool("g4", conc)
    sem = asyncio.Semaphore(conc * 2)

    async def ask(dom, x, y):
        user = f"ITEM A:\n{render(I.loc[x].pipe(lambda r: type('R', (), r.to_dict())))}\n\nITEM B:\n{render(I.loc[y].pipe(lambda r: type('R', (), r.to_dict())))}"
        async with sem:
            obj, err = await G.ask(pool, system(dom), user, Pair, temperature=0.0, tag="g4", max_tokens=500)
        return obj

    async def one(r):
        o1, o2 = await asyncio.gather(ask(r.domain, r.item_uid_a, r.item_uid_b), ask(r.domain, r.item_uid_b, r.item_uid_a))
        def norm(o, swapped):
            if o is None:
                return None
            if o.more_severe == "tie":
                return "tie"
            return ("b" if o.more_severe == "A" else "a") if swapped else ("a" if o.more_severe == "A" else "b")
        a1, a2 = norm(o1, False), norm(o2, True)
        consistent = a1 is not None and a1 == a2
        win = a1 if consistent else ("inconsistent" if a1 and a2 else None)
        return {"domain": r.domain, "item_uid_a": r.item_uid_a, "item_uid_b": r.item_uid_b, "ans_ab": a1, "ans_ba": a2, "winner": win,
                "consistent": bool(consistent), "reasoning_ab": o1.reasoning if o1 else None, "reasoning_ba": o2.reasoning if o2 else None}

    out = await asyncio.gather(*[one(r) for r in P.itertuples()])
    df = pd.DataFrame(out)
    df.to_parquet(G.STORE / "teacher_g4_pairs.parquet", index=False)
    print("G4 done: pairs", len(df), "| consistent", round(df.consistent.mean(), 3), "| winner dist", df.winner.value_counts(dropna=False).to_dict(), flush=True)
    print(df.groupby("domain").consistent.mean().round(2).to_dict(), flush=True)
    await pool.close()

if __name__ == "__main__":
    asyncio.run(main(int(os.environ.get("TEACHER_CONC", "4"))))
