"""Dev harness: dated items of store/items.parquet -> candidates -> features(+rerank) -> Gemma spot-check labels -> scorer -> events -> stories."""
import sys, time, json, numpy as np, pandas as pd
sys.path.insert(0, '/home/sherya/Sharan/Topic_Modelling_Event_Grouping')
import group; group.cap_threads()
import config
from group.prep import Prep, load_dev_items
from group.emb import embed_hs, hs_text
from group.blocking import candidate_pairs
from group.score import Scorer
from group.pipeline import score_candidates


def load():
    cols = ['item_uid', 'article_id', 'published_date', 'source_table', 'source', 'headline', 'event_summary', 'text', 'primary_domain', 'topic_id', 'domains', 'frame', 'emb_row', 'set']
    I = load_dev_items()[cols]; I = I[I.published_date.notna()].reset_index(drop=True)
    P = Prep().run(I, I.emb_row.values)
    E = embed_hs(P.item_uid.tolist(), [hs_text(h, s) for h, s in zip(P.headline, P.summary)])
    Etxt = np.load(config.STORE / "emb_items.npy").astype(np.float32)[P.emb_row.values]
    return P, E, Etxt


if __name__ == "__main__":
    P, E, Etxt = load()
    C = candidate_pairs(P, E)
    t = time.time(); F = score_candidates(P, E, Etxt, C, Scorer("rule")); print('features+rerank', len(F), round(time.time() - t, 1), 's')
    F.to_parquet(config.STORE / "group_dev_features.parquet")
    print(F[['cos_hs', 'rerank', 'score']].describe().round(3).T)
