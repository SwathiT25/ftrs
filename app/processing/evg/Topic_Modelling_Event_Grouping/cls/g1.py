"""Apply the Gemma G1 D00-boundary re-votes (4 votes, explicit D00 rules, no kNN hints) as label overrides on the training items they cover."""
import json, sys, pathlib
import pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config


def apply_g1(I):
    g = pd.read_parquet(config.STORE / "teacher_g1_d00.parquet").set_index("item_uid")
    I = I.copy(); n = 0
    for k, r in enumerate(I.itertuples()):
        if r.item_uid not in g.index or r.role != "train":
            continue
        x = g.loc[r.item_uid]; votes = json.loads(x.votes); maj = x.majority
        doms = json.loads(r.domains or "[]")
        if maj != r.primary_domain:
            doms = [{"domain": maj, "topic_id": x.topic_majority if maj != "D00" else "D00.T01", "role": "primary", "samples": int(x.n_valid)}]
        extra = json.loads(x.other_domains or "{}") if isinstance(x.other_domains, str) else {}
        have = {d["domain"] for d in doms}
        for d, c in extra.items():
            if d not in have and d != "D00":
                doms.append({"domain": d, "topic_id": None, "role": "additional", "samples": int(c)})
        I.at[I.index[k], "domain_votes"] = json.dumps(votes); I.at[I.index[k], "primary_domain"] = maj; I.at[I.index[k], "domains"] = json.dumps(doms)
        I.at[I.index[k], "tier"] = "A" if x.vote_share >= 0.75 else "B"; n += 1
    print(f"G1 overrides applied to {n} items", flush=True)
    return I
