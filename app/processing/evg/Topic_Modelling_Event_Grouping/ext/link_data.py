"""Pair examples for the actor -> location linker (DeBERTa-v3-base cross-encoder): (actor mention, candidate location mention, marked context) -> located_at 0/1.
Positives come from the latest frame silver (actor['location']); negatives are the other candidate locations found in the same item."""
import re, json, sys, random, pathlib
import pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from ext import geo
from eval.frame_score import norm

rng = random.Random(3)


def first_mention(text, name):
    m = re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.I)
    return (m.start(), m.end()) if m else None


def same_loc(a, b):
    a, b = norm(a), norm(b)
    return bool(a and b) and (a == b or (len(a) >= 4 and len(b) >= 4 and (a in b or b in a)))


def sentence_bounds(text, s, e):
    lo = max(text.rfind(". ", 0, s), text.rfind("\n", 0, s)); lo = 0 if lo < 0 else lo + 1
    hi_c = [x for x in (text.find(". ", e), text.find("\n", e)) if x >= 0]
    hi = min(hi_c) if hi_c else len(text)
    return lo, min(hi + 1, len(text))


def make_input(text, a_span, l_span, max_chars=520):
    """marked context: <a>actor</a> and <l>location</l> inside the text window covering both (or both sentences when far apart)"""
    (as_, ae), (ls, le) = a_span, l_span
    lo, hi = min(as_, ls), max(ae, le)
    if hi - lo > 420:                                              # far apart: actor sentence ... location sentence
        s1 = sentence_bounds(text, as_, ae); s2 = sentence_bounds(text, ls, le)
        parts = sorted([(s1, "a"), (s2, "l")], key=lambda x: x[0][0])
        segs = [(s, e) for (s, e), _ in parts]
        ctx, shift = "", {}
        for (s, e) in segs:
            shift[(s, e)] = len(ctx); ctx += text[s:e].strip() + " ... "
        def pos(x, seg):
            return shift[seg] + (x - seg[0]) if True else 0
        # rebuild marks by sentence: easier to mark inside each sentence text
        out = []
        for (s, e), kind in parts:
            t = text[s:e]
            if kind == "a":
                t = t[: as_ - s] + "<a>" + t[as_ - s: ae - s] + "</a>" + t[ae - s:]
            else:
                t = t[: ls - s] + "<l>" + t[ls - s: le - s] + "</l>" + t[le - s:]
            out.append(t.strip())
        return " ... ".join(out)[:max_chars * 2]
    lo = max(0, lo - 120); hi = min(len(text), hi + 120)
    seg = text[lo:hi]
    marks = sorted([(as_ - lo, "<a>"), (ae - lo, "</a>"), (ls - lo, "<l>"), (le - lo, "</l>")], key=lambda x: (x[0], x[1] not in ("</a>", "</l>")), reverse=True)
    for p, m in marks:
        seg = seg[:p] + m + seg[p:]
    return seg


def candidates(text, extra=()):
    """location mentions: gazetteer matches + extra strings (e.g. GLiNER location spans or the frame's own locations) -> [(s, e, surface)]"""
    out = {(s, e): sf for s, e, sf, _ in geo.find_locations(text)}
    for sf in extra:
        for m in re.finditer(r"(?<!\w)" + re.escape(sf) + r"(?!\w)", text):
            out.setdefault((m.start(), m.end()), m.group())
    return [(s, e, sf) for (s, e), sf in sorted(out.items())]


def build(role, max_neg=5):
    I = pd.read_parquet(config.STORE / "items.parquet"); I = I[I.frame.notna() & (I.role == role)]
    rows = []
    for r in I.itertuples():
        f = json.loads(r.frame); text = r.text
        locs = [a.get("location") for k in ("initiators", "targets") for a in (f.get(k) or []) if a.get("location")]
        cands = candidates(text, locs)
        if not cands:
            continue
        for k in ("initiators", "targets"):
            for a in f.get(k) or []:
                am = first_mention(text, a["name"])
                if not am:
                    continue
                pos_ids = [i for i, (s, e, sf) in enumerate(cands) if a.get("location") and same_loc(sf, a["location"])]
                for i, (s, e, sf) in enumerate(cands):
                    if (s, e) == am or (s >= am[0] and e <= am[1] and False):
                        continue
                    lab = int(i in pos_ids)
                    rows.append({"item_uid": r.item_uid, "role": k, "actor": a["name"], "loc": sf, "label": lab, "x": make_input(text, am, (s, e)), "inside": int(s >= am[0] and e <= am[1])})
        # keep every positive, subsample negatives per actor
    df = pd.DataFrame(rows)
    if len(df):
        pos = df[df.label == 1]
        neg = df[df.label == 0].sample(frac=1, random_state=2).groupby(["item_uid", "actor"]).head(max_neg)
        df = pd.concat([pos, neg]).sample(frac=1, random_state=4).reset_index(drop=True)
    return df


if __name__ == "__main__":
    for role in ("train", "dev", "heldout"):
        df = build(role)
        df.to_parquet(config.STORE / f"ext_link_{role}.parquet", index=False)
        print(role, len(df), "pos", int(df.label.sum()), "inside-name share of pos", round(df[df.label == 1].inside.mean(), 3))
    print(df.iloc[0].x); print(df[df.label == 1].iloc[1].x)
