"""Event-to-event link score for storyline construction:
   link = (w_actor*actor + w_loc*loc + w_topic*topic + w_emb*emb + w_prior*prior) * exp(-dt / tau_domain)
actor = Jaccard of canonical actor ids; loc = 1 same admin1 / .6 same country; topic = 1 same topic / .5 same domain; emb = rescaled centroid cosine;
prior = the later event's text points back at an earlier one ('again', 'second', 'latest', 'in response', ...) AND actors or places overlap."""
import re, json, datetime as dt
import numpy as np, pandas as pd

W = {"actor": 0.30, "loc": 0.15, "topic": 0.15, "emb": 0.30, "prior": 0.10}
TAU = {"D01": 7, "D09": 7, "D02": 14, "D03": 30, "D06": 30}          # days; others 14
_PRIOR = re.compile(r"\b(again|second|third|latest|another|renewed|fresh|follows?|following|in response|retaliat\w*|a day after|days after|weeks after|escalat\w*|resum\w*|despite)\b", re.I)


def tau_of(dom):
    return TAU.get(dom, 14)


def _ids(js):
    return {x["id"] for x in json.loads(js)} if js else set()


def prep_events(ev):
    X = ev.copy()
    X["d"] = pd.to_datetime(X.date.fillna(X.first_seen)).dt.date
    X["actors"] = [_ids(a) | _ids(t) for a, t in zip(X.initiators, X.targets)]
    locs = [json.loads(l) if l else [] for l in X.locations]
    X["countries"] = [{x["country"] for x in l if x.get("country")} for l in locs]
    X["admins"] = [{(x.get("country"), x.get("admin1")) for x in l if x.get("admin1")} for l in locs]
    X["prior_cue"] = [bool(_PRIOR.search((h or "") + " " + (s or ""))) for h, s in zip(X.headline, X.summary)]
    return X


def link_matrix(X, C, window_days=90, link_min=0.35):
    """X prepared events, C centroid embeddings (aligned). -> DataFrame(i, j, link, parts) for pairs with link >= link_min (i < j)."""
    n = len(X); cos = C @ C.T
    d = np.array([x.toordinal() for x in X.d]); prim = X.primary_domain.values
    out = []
    for i in range(n):
        for j in range(i + 1, n):
            dtd = abs(d[i] - d[j])
            if dtd > window_days:
                continue
            tau = (tau_of(prim[i]) + tau_of(prim[j])) / 2
            decay = np.exp(-dtd / tau)
            if decay < 0.08:
                continue
            ai, aj = X.actors.iloc[i], X.actors.iloc[j]
            actor = len(ai & aj) / len(ai | aj) if (ai or aj) else 0.0
            loc = 1.0 if (X.admins.iloc[i] & X.admins.iloc[j]) else (0.6 if (X.countries.iloc[i] & X.countries.iloc[j]) else 0.0)
            topic = 1.0 if (X.topic_id.iloc[i] and X.topic_id.iloc[i] == X.topic_id.iloc[j]) else (0.5 if prim[i] == prim[j] else 0.0)
            emb = float(np.clip((cos[i, j] - 0.4) / 0.6, 0, 1))
            later = j if d[j] >= d[i] else i
            prior = 1.0 if (X.prior_cue.iloc[later] and (actor > 0 or loc > 0)) else 0.0
            raw = W["actor"] * actor + W["loc"] * loc + W["topic"] * topic + W["emb"] * emb + W["prior"] * prior
            link = raw * decay
            if link >= link_min and (actor > 0 or loc > 0):               # a story needs a shared actor or place, not just a similar topic
                out.append((i, j, link, actor, loc, topic, emb, prior, decay))
    return pd.DataFrame(out, columns=["i", "j", "link", "actor", "loc", "topic", "emb", "prior", "decay"])
