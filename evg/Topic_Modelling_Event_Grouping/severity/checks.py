"""Severity sanity checks -> logs/sev_checks.json: (1) monotonicity on synthetic variants, (2) rank stability under +-20% weight perturbation, (3) ACLED proxy correlation (notes -> S vs fatalities)."""
import os
for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "4")
import sys, json, pathlib, time, copy
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from severity import score as SC, factors as FA
from scipy.stats import spearmanr

REPORT = {}


def S_of(headline, text, dom, **kw):
    x = {"headline": headline, "text": text, "primary_domain": dom, "domains": [{"domain": dom, "role": "primary"}], "topic_id": kw.pop("topic_id", None), **kw}
    return SC.score_event(x)[0]["S"]


def monotonicity():
    out = {}
    def series(name, mk, vals, dom):
        s = [S_of(*mk(v), dom) for v in vals]
        out[name] = {"values": list(vals), "S": s, "monotone_non_decreasing": all(b >= a - 1e-9 for a, b in zip(s, s[1:]))}
    series("D09 deaths", lambda n: ("Militants attack checkpoint", f"Militants attacked a security checkpoint with a bomb in the city on Monday; {n} people were killed."), [0, 1, 3, 10, 30, 100, 1000], "D09")
    series("D01 deaths", lambda n: ("Clashes erupt in the town", f"Armed clashes erupted in the town on Tuesday; {n} civilians were killed, officials said."), [0, 1, 3, 10, 30, 100, 1000], "D01")
    series("D08 displaced", lambda n: ("Floods hit the region", f"Severe floods displaced {n} people in the region, the UN said."), [10, 1000, 10000, 100000, 1000000], "D08")
    series("D03 value", lambda n: ("Firm signs deal", f"The two countries signed an energy deal worth ${n} million."), [1, 100, 10000, 1000000], "D03")
    series("D03 tariff", lambda n: ("US raises tariffs", f"The United States imposed a {n}% tariff on steel imports from China."), [5, 25, 50, 100], "D03")
    series("D07 records", lambda n: ("Data breach at firm", f"Hackers stole {n} records in a ransomware attack on the company."), [1000, 100000, 10000000, 1000000000], "D07")
    series("D05 force", lambda n: ("Military exercise begins", f"The army began a military exercise involving {n} troops near the border."), [100, 1000, 10000, 100000], "D05")
    # categorical ladders
    lad = {}
    for nm, h, t in [("D04 routine", "Navy ship makes port call", "A navy ship made a routine port call at the harbour."),
                     ("D04 boarding", "Pirates board vessel", "Pirates boarded a cargo ship in the Gulf of Aden and robbed the crew."),
                     ("D04 chokepoint attack", "Tanker struck in Strait of Hormuz", "A tanker was struck by a missile in the Strait of Hormuz, causing a fire on board."),
                     ("D05 procurement", "Army orders rifles", "The army placed a contract order for rifles."),
                     ("D05 missile test", "Country tests missile", "The country conducted a ballistic missile test with a nuclear-capable missile."),
                     ("D01 peaceful protest", "Rally held", "Hundreds of people held a peaceful rally."),
                     ("D01 battle", "Troops battle rebels", "Government troops and rebels fought a fierce gun battle with artillery shelling in the area.")]:
        lad[nm] = S_of(h, t, nm.split()[0])
    out["ladders"] = lad
    out["ladder_checks"] = {"D04 routine<boarding<chokepoint": lad["D04 routine"] < lad["D04 boarding"] < lad["D04 chokepoint attack"], "D05 procurement<missile test": lad["D05 procurement"] < lad["D05 missile test"],
                            "D01 protest<battle": lad["D01 peaceful protest"] < lad["D01 battle"]}
    # certainty ordering: same text, headline variants
    base = "Gunmen killed 12 people in a market attack on Monday."
    out["certainty"] = {"factual": S_of("Gunmen kill 12 in market attack", base, "D09"), "claimed": S_of("Group claims gunmen killed 12 in market attack", base, "D09"),
                        "planned": S_of("Group threatens to attack market", base, "D09")}
    out["certainty_ordered"] = out["certainty"]["factual"] >= out["certainty"]["claimed"] >= out["certainty"]["planned"]
    return out


def stability(n_trials=15, sub=1200):
    I = pd.read_parquet(config.STORE / "items.parquet")
    I = I[I.primary_domain.notna() & (I.primary_domain != "D00")].sample(sub, random_state=1).reset_index(drop=True)
    infos = {}
    base = SC.score_items(I, infos=infos)
    b = base[base.is_primary].set_index("event_id").S
    rng = np.random.default_rng(0); res = []
    for t in range(n_trials):
        W = {d: {k: v * rng.uniform(0.8, 1.2) for k, v in w.items()} for d, w in SC.load_weights().items()}
        Z = SC.score_items(I, weights=W, infos=infos)
        z = Z[Z.is_primary].set_index("event_id").S.reindex(b.index)
        top = int(len(b) * 0.1)
        res.append({"spearman": float(spearmanr(b, z).correlation), "top10_overlap": len(set(b.nlargest(top).index) & set(z.nlargest(top).index)) / top,
                    "level_same": float(np.mean([SC.level_of(x) == SC.level_of(y) for x, y in zip(b, z)]))})
    df = pd.DataFrame(res)
    return {"n_items": len(b), "n_trials": n_trials, "spearman_mean": round(df.spearman.mean(), 4), "spearman_min": round(df.spearman.min(), 4), "top10_overlap_mean": round(df.top10_overlap.mean(), 3),
            "level_unchanged_mean": round(df.level_same.mean(), 3)}


def acled_proxy(n_target=20000, seed=0):
    import pyarrow.parquet as pq
    pf = pq.ParquetFile(config.STORE / "acled.parquet")
    cols = ["event_date", "event_type", "interaction", "country", "fatalities", "notes"]
    rng = np.random.default_rng(seed); parts = []
    for b in pf.iter_batches(batch_size=100000, columns=cols):
        d = b.to_pandas()
        d = d[d.event_type.isin(["Battles", "Explosions/Remote violence", "Violence against civilians", "Riots", "Strategic developments", "Protests"]) & (d.event_date >= "2018-01-01")]
        w = np.where(d.fatalities > 0, 0.08, 0.012)                       # oversample events with deaths so the correlation has support
        parts.append(d[rng.random(len(d)) < w]); del d
    A = pd.concat(parts).reset_index(drop=True); del parts
    A = A.sample(min(len(A), n_target), random_state=seed).reset_index(drop=True)
    rows = []
    for r in A.itertuples():
        insurg = ("Rebel" in r.interaction) or ("militia" in r.interaction.lower())
        x = {"headline": (r.notes or "")[:120], "text": r.notes or "", "primary_domain": "D09" if insurg else "D01", "domains": [], "published_date": r.event_date}
        d1 = SC.score_event(x)[0]["S"]
        x2 = dict(x, primary_domain="D01" if insurg else "D09")
        rows.append((SC.score_event(x)[0]["S"], SC.score_event(x2)[0]["S"], x["primary_domain"]))
    A["S_own"] = [r[0] for r in rows]; A["S_other"] = [r[1] for r in rows]; A["dom"] = [r[2] for r in rows]
    A["lf"] = np.log1p(A.fatalities)
    out = {"n_events": len(A), "share_with_deaths": round(float((A.fatalities > 0).mean()), 3)}
    for nm, g in (("all", A), ("D01-scored (non-insurgent)", A[A.dom == "D01"]), ("D09-scored (rebel/militia)", A[A.dom == "D09"]), ("deaths>0 only", A[A.fatalities > 0])):
        out[f"spearman S vs log1p(fatalities) | {nm}"] = {"n": len(g), "rho": round(float(spearmanr(g.S_own, g.lf).correlation), 4)}
    from sklearn.metrics import roc_auc_score
    for k in (1, 5, 10, 25):
        out[f"AUC S -> fatalities>={k}"] = round(float(roc_auc_score(A.fatalities >= k, A.S_own)), 4)
    out["mean S by event_type"] = A.groupby("event_type").S_own.mean().round(1).to_dict()
    out["mean S by fatality bucket"] = A.groupby(pd.cut(A.fatalities, [-1, 0, 2, 9, 49, 1e6], labels=["0", "1-2", "3-9", "10-49", "50+"])).S_own.mean().round(1).to_dict()
    # parse quality: parsed 'killed' vs ACLED fatalities where the notes state a count
    from severity import casualty as _C
    k = np.array([_C.item_counts((n or "")[:120], "", n or "", d)["all"]["killed"] for n, d in zip(A.notes[:5000], A.event_date[:5000])])
    f = A.fatalities.values[:5000]; m = k > 0
    out["parsed-killed vs ACLED fatalities (notes with a count)"] = {"n": int(m.sum()), "spearman": round(float(spearmanr(k[m], f[m]).correlation), 4), "exact_match": round(float(np.mean(k[m] == f[m])), 3)}
    return out


if __name__ == "__main__":
    which = sys.argv[1:] or ["mono", "stab", "acled"]
    if "mono" in which:
        REPORT["monotonicity"] = monotonicity(); print(json.dumps({k: v for k, v in REPORT["monotonicity"].items() if k not in ("ladders",)}, indent=1, default=str)[:2500], flush=True)
    if "stab" in which:
        t = time.time(); REPORT["rank_stability_pm20pct_weights"] = stability(); print(REPORT["rank_stability_pm20pct_weights"], round(time.time() - t), "s", flush=True)
    if "acled" in which:
        t = time.time(); REPORT["acled_proxy"] = acled_proxy(); print(json.dumps(REPORT["acled_proxy"], indent=1), round(time.time() - t), "s", flush=True)
    p = config.LOGS / f"sev_checks_{SC.weights_mode()}.json"
    old = json.loads(p.read_text()) if p.exists() else {}
    old.update(REPORT); p.write_text(json.dumps(old, indent=1, default=str))
