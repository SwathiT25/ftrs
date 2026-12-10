"""G2: same-event judgements for candidate item pairs (cross-article event grouping teacher).
Usage: g2_pairs.py <candidates.parquet> <out.parquet> [--prompt existing|cross] [--conc 4]
candidates: columns item_uid_a, item_uid_b (looked up in store/items.parquet) OR text_a, text_b (+ optional id_a, id_b).
--prompt existing : the pipeline's SAME_EVENT_SYSTEM unchanged (designed for ADJACENT PARTS OF ONE ARTICLE: 'default to true when in doubt' -> liberal for cross-article use)
--prompt cross    : tightened variant for two different articles: same specific event = same actors doing the same action in the same time/place frame (guideline rule 2)
Output: same_event bool, shared_elements, reasoning (+ both ids)."""
import sys, json, asyncio, argparse, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import pandas as pd
import _gemma as G

CROSS_SYSTEM = """You compare two news items (A and B) taken from TWO DIFFERENT articles. Decide whether they report the SAME SPECIFIC EVENT.
Same event = the same actors performing the same action (or the same announcement/decision) in the same time and place frame - e.g. two outlets covering one attack, one meeting, one court ruling, one sanctions package.
Not the same event: the same ongoing war, dispute or topic but a different incident, a different day, different actors, a follow-up or reaction that is itself a new development, or background that merely mentions the other event.
Step 1 - shared_elements: the actors, places, action and time that both items share (empty list if none).
Step 2 - decide same_event. Be strict: if the specific incident, action or date differs, answer false. If unsure, answer false.
Output JSON: shared_elements, boundary_marker (always false), reasoning (<=40 words), same_event."""


def clip(r_head, r_sum, r_text, n=6000):
    return (f"{r_head}\n{r_sum}\n{r_text}".strip())[:n]


async def run(cand, out_path, prompt="existing", conc=4):
    system = G.prompts.SAME_EVENT_SYSTEM if prompt == "existing" else CROSS_SYSTEM
    if "text_a" in cand.columns:
        A = cand.text_a.tolist(); B = cand.text_b.tolist()
        ida = cand["id_a"].tolist() if "id_a" in cand else list(range(len(cand))); idb = cand["id_b"].tolist() if "id_b" in cand else list(range(len(cand)))
    else:
        I = pd.read_parquet(G.STORE / "items.parquet").set_index("item_uid")
        A = [clip(I.loc[u].headline, I.loc[u].event_summary, I.loc[u].text) for u in cand.item_uid_a]
        B = [clip(I.loc[u].headline, I.loc[u].event_summary, I.loc[u].text) for u in cand.item_uid_b]
        ida, idb = cand.item_uid_a.tolist(), cand.item_uid_b.tolist()
    pool = await G.make_pool("g2", conc)
    sem = asyncio.Semaphore(conc * 2)

    async def one(i):
        user = f"BOUNDARY EVIDENCE: none (A and B come from two separate articles)\n\nPART A:\n{A[i][:6000]}\n\nPART B:\n{B[i][:6000]}"
        async with sem:
            obj, err = await G.ask(pool, system, user, G.schemas.SameEvent, temperature=0.0, tag="g2", max_tokens=600)
        return {"id_a": ida[i], "id_b": idb[i], "prompt": prompt, "same_event": None if obj is None else bool(obj.same_event),
                "shared_elements": None if obj is None else json.dumps(obj.shared_elements), "reasoning": None if obj is None else obj.reasoning, "error": err}

    rows = await asyncio.gather(*[one(i) for i in range(len(cand))])
    df = pd.DataFrame(rows); df.to_parquet(out_path, index=False)
    await pool.close()
    return df


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cand"); ap.add_argument("out"); ap.add_argument("--prompt", default="existing", choices=["existing", "cross"]); ap.add_argument("--conc", type=int, default=4)
    a = ap.parse_args()
    df = asyncio.run(run(pd.read_parquet(a.cand), a.out, a.prompt, a.conc))
    print(df[["same_event"]].value_counts(dropna=False).to_dict())
