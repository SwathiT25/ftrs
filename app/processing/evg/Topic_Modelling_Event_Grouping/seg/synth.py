"""Synthetic roundup articles for T1: join 2-4 real single-item TRAIN articles with real-looking separators / headings / datelines / 'Meanwhile' openers,
insert real boilerplate units (taken from non_news_ranges of train articles), duplicated paragraphs, and boilerplate inside an item (multi-range same item).
Gold labels are exact by construction. Train-split and val-split source articles are disjoint (split by article hash). Output: store/seg_synth_{train,val}.jsonl"""
import json, random, sys, pathlib, hashlib
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from seg import common as C

N_TRAIN, N_VAL = 3000, 300
CITIES = ["WASHINGTON", "NEW DELHI", "LONDON", "DHAKA", "ISLAMABAD", "BEIJING", "MOSCOW", "BRUSSELS", "TOKYO", "CANBERRA", "KABUL", "COLOMBO", "SINGAPORE",
          "PARIS", "BERLIN", "GENEVA", "NAIROBI", "CAIRO", "TEHRAN", "ANKARA", "SEOUL", "MANILA", "KATHMANDU", "JAKARTA", "KYIV"]
AGENCIES = ["Reuters", "AP", "PTI", "AFP", "IANS", "Xinhua", "ANI", "UNB", "Anadolu"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
OPENERS = ["Meanwhile, ", "Separately, ", "Also on Monday, ", "In other news, ", "Elsewhere, ", "In a separate development, ", "Also today, ", "In another incident, "]
SEPS = ["* * *", "***", "---", "----------", "• • •", "* * * * *", "___", "=== === ==="]
FALLBACK_BOILER = ["Read more: Top stories this week", "Subscribe to our newsletter for the latest updates.", "Follow us on Twitter and Facebook.",
                   "Copyright 2026. All rights reserved.", "Click here to read live coverage.", "Sign up for our daily newsletter.", "Advertisement",
                   "Download the app for breaking news alerts."]


def lower_first(t):
    return t[:1].lower() + t[1:] if t and not t[:2].isupper() else t


def main():
    rng = random.Random(11)
    A = pd.read_parquet(config.STORE / "articles.parquet"); I = pd.read_parquet(config.STORE / "items.parquet")
    A = A[A.role == "train"]
    items = {}
    for r in I[I.role == "train"].itertuples():
        items.setdefault(r.article_id, []).append(json.loads(r.ranges))
    pool = {"train": [], "val": []}
    boiler = {"train": [], "val": []}
    for r in A.itertuples():
        split = "val" if int(hashlib.md5(r.article_id.encode()).hexdigest(), 16) % 10 == 0 else "train"
        units = json.loads(r.units)
        nn = json.loads(r.non_news_ranges)
        for s, e in nn:                                      # real non-news units as a boilerplate source
            for j in range(s, e + 1):
                u = units[j - 1]
                if 0 < len(u["text"] or "") <= 260:
                    boiler[split].append({k: u[k] for k in ("text", "is_separator", "boilerplate_hint", "duplicate_hint", "headline_list_hint")})
        if r.n_news_items == 1 and r.status == "OK" and r.article_id in items and len(items[r.article_id]) == 1:
            news, item, link = C.gold_from_ranges(len(units), items[r.article_id])
            if news.sum() >= 3 and len(r.title or "") > 8:
                pool[split].append((r.article_id, r.title, units, news))
    print({k: len(v) for k, v in pool.items()}, {k: len(v) for k, v in boiler.items()})

    def boiler_unit(split):
        b = boiler[split]
        if b and rng.random() < 0.8:
            return dict(rng.choice(b))
        return C.mk_unit(rng.choice(FALLBACK_BOILER))

    def build(split):
        k = rng.choices([2, 3, 4], [0.5, 0.3, 0.2])[0]
        arts = rng.sample(pool[split], k)
        U, news, item = [], [], []                              # unit dicts, gold news flag, gold item idx (-1 non-news)
        def add(u, n, it):
            U.append({kk: u[kk] for kk in ("text", "is_separator", "boilerplate_hint", "duplicate_hint", "headline_list_hint")}); news.append(n); item.append(it)
        for idx, (aid, title, units, nws) in enumerate(arts):
            join = "head" if idx == 0 and rng.random() < 0.3 else None
            if idx > 0:
                join = rng.choices(["sep", "head", "meanwhile", "dateline", "sep+head", "bare", "head+dateline"], [0.25, 0.25, 0.15, 0.15, 0.12, 0.05, 0.03])[0]
                if rng.random() < 0.3:                             # footer/boilerplate between stories
                    for _ in range(rng.choice([1, 1, 2])):
                        bu = boiler_unit(split); add(bu, 0, -1)
                if "sep" in join:
                    add(C.mk_unit(rng.choice(SEPS)), 0, -1)
            if join and "head" in join:
                add(C.mk_unit(title.strip()), 1, idx)
            body = [dict(u) for u in units]
            first_news = next(i for i in range(len(body)) if nws[i])
            if join == "meanwhile":
                body[first_news]["text"] = rng.choice(OPENERS) + lower_first(body[first_news]["text"])
            if join and "dateline" in join:
                body[first_news]["text"] = f'{rng.choice(CITIES)}, {rng.choice(MONTHS)} {rng.randint(1, 28)} ({rng.choice(AGENCIES)}) - ' + body[first_news]["text"]
            mid_ins = rng.random() < 0.25 and nws.sum() >= 5      # boilerplate inside the item: same item continues after the gap (multi-range)
            ins_at = rng.randint(first_news + 2, len(body) - 2) if mid_ins and len(body) - 2 >= first_news + 2 else None
            for i, u in enumerate(body):
                if ins_at is not None and i == ins_at:
                    add(boiler_unit(split), 0, -1)
                add(u, int(nws[i]), idx if nws[i] else -1)
            if rng.random() < 0.10 and nws.sum() >= 4:            # duplicated paragraph at the end = non-news
                for j in rng.sample([i for i in range(len(body)) if nws[i]], rng.choice([1, 2])):
                    d = dict(body[j]); d["duplicate_hint"] = True; add(d, 0, -1)
        if rng.random() < 0.5:                                     # trailing footer / headline list
            for _ in range(rng.choice([1, 2, 3])):
                bu = boiler_unit(split); add(bu, 0, -1)
        # gold link from (news, item)
        link, prev = [], -1
        for i in range(len(U)):
            l = 0
            if news[i]:
                if prev >= 0 and item[i] == item[prev]:
                    l = 1
                prev = i
            link.append(l)
        return {"aid": "synth:" + "+".join(a[0].split(":")[-1] for a in arts), "synthetic": True, "units": U, "news": news, "link": link, "n_items": k}

    for split, n in (("train", N_TRAIN), ("val", N_VAL)):
        with open(config.STORE / f"seg_synth_{split}.jsonl", "w") as f:
            for _ in range(n):
                f.write(json.dumps(build(split)) + "\n")
    ex = json.loads(open(config.STORE / "seg_synth_train.jsonl").readline())
    for u, n, l in list(zip(ex["units"], ex["news"], ex["link"]))[:14]:
        print(n, l, repr(u["text"][:70]))


if __name__ == "__main__":
    main()
