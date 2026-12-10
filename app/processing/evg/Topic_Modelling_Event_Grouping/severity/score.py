"""Per-domain explainable severity.  S = 100 * certainty * sum_k w_dk f_dk(x) / sum_k w_dk  (+ spillover bonus), level 1..5 from fixed cutpoints, hard floors for catastrophic facts.
A (attention) = percentile within domain/day of log1p(unique_sources)+log1p(mentions)+source tier;  P (priority) = 0.7*S + 0.3*A + escalation boost (secondary domains x0.8).
Weights: rubric defaults (factors.DEFAULT_WEIGHTS), refit by Bradley-Terry on Gemma pairwise judgements via fit_bt() when store/teacher_g4_pairs.parquet exists."""
import os
for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "4")                          # resource budget: <=4 CPU threads
import json, math, sys, pathlib, re
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from severity import factors as FA

LEVELS_FILE = pathlib.Path(__file__).with_name("levels.json")
WEIGHTS_BT = config.STORE / "severity_weights_bt.json"
DEFAULT_CUTS = [15.0, 30.0, 45.0, 62.0]                        # S < c0 -> level 1 ... S >= c3 -> level 5 (recalibrated by calibrate_levels(); frozen in levels.json)
CERT = {"factual": 1.0, "claimed": 0.85, "planned": 0.7, "denied": 0.6}
SPILL_BONUS = 6.0                                              # points per extra domain share (max 1 share = 2 extra domains)
TIER = {"reuters.com": 1.0, "apnews.com": 1.0, "bbc.com": 1.0, "bbc.co.uk": 1.0, "theguardian.com": 1.0, "nytimes.com": 1.0, "aljazeera.com": 1.0, "cgtn.com": 0.8, "wionews.com": 0.7,
        "thedailystar.net": 0.8, "dawn.com": 0.8, "thehindu.com": 0.8, "taipeitimes.com": 0.7, "eurasiareview.com": 0.5, "brecorder.com": 0.6, "nagalandpost.com": 0.4, "theshillongtimes.com": 0.4}


def weights_mode():
    """'bt' = weights fitted on G4 pairs (store/severity_weights_bt.json), 'default' = rubric; SEVERITY_WEIGHTS env forces one"""
    return os.environ.get("SEVERITY_WEIGHTS") or ("bt" if WEIGHTS_BT.exists() else "default")


def levels_path():
    return LEVELS_FILE if weights_mode() == "bt" else LEVELS_FILE.with_name("levels_default.json")


def cuts():
    if levels_path().exists():
        return json.loads(levels_path().read_text())["cuts"]
    return DEFAULT_CUTS


def level_of(S, cut=None):
    cut = cut or cuts()
    return 1 + sum(S >= c for c in cut)


_WCACHE = {}


def load_weights(mode=None):
    mode = mode or weights_mode()
    if mode in _WCACHE:
        return _WCACHE[mode]
    w = {d: dict(v) for d, v in FA.DEFAULT_WEIGHTS.items()}
    if mode == "bt" and WEIGHTS_BT.exists():
        for d, v in json.loads(WEIGHTS_BT.read_text()).items():
            if d in w:
                w[d] = {k: float(x) for k, x in v.items() if k in FA.F}
    _WCACHE[mode] = w
    return w


def _floor_level(info, domain, mode):
    """hard floors: (level, reason) for catastrophic facts; planned/denied events never get floors"""
    if mode in ("planned", "denied"):
        return 1, None
    c = info["counts_lead"]; fl = (1, None)

    def up(l, r):
        nonlocal fl
        if l > fl[0]:
            fl = (l, r)
    if c["killed"] >= 100:
        up(5, f"killed>={int(c['killed'])}")
    elif c["killed"] >= 10:
        up(4, f"killed>={int(c['killed'])}")
    if domain == "D03" and info["usd"] >= 1e11:
        up(4, "value>=100B USD")
    if domain == "D05" and info["weapon"] >= 5.0 and re.search(r"\b(test|tested|launch\w*|strike|detonat\w+)\b", info["text"], re.I):
        up(5, "nuclear test/use")
    if domain == "D07" and (info["records"] >= 1e8 or (info["outage_hours"] >= 24 and info["critical"] >= 0.75)):
        up(4, "mass breach or critical-infrastructure outage")
    if domain == "D08" and (c["displaced"] >= 1e6 or c["killed"] >= 100 or FA._ipc(info) >= 1.0):
        up(5, "mass displacement / famine")
    if domain == "D04" and info["chokepoint"] and FA._best(FA._INCIDENT[:2], info["lead"]) >= 0.8 and not re.search(r"\b(calls? for|urges?|threat\w*|warns?)\b", info["head"], re.I):
        up(4, "attack/seizure at a chokepoint")
    if domain == "D06" and c["killed"] >= 1 and re.search(r"\b(border|loc|line of control|frontier)\b", info["text"], re.I):
        up(3, "deaths at a disputed border")
    if domain == "D09" and c["killed"] >= 25:
        up(5, "mass-casualty attack")
    return fl


def score_domain(info, domain, weights=None, cut=None):
    """-> dict(domain, S, level, certainty, mode, factors{name:{raw,scaled,weight,contribution}}, floor, spill)"""
    W = (weights or load_weights())[domain]
    tot = sum(W.values()) or 1.0
    fv = FA.factor_vector(info, domain, list(W))
    fac, s = {}, 0.0
    for k, (sc, raw) in fv.items():
        c = W[k] / tot * sc
        s += c
        fac[k] = {"raw": raw if isinstance(raw, (int, float, str, bool)) else str(raw), "scaled": round(float(sc), 4), "weight": round(W[k] / tot, 4), "contribution": round(100 * c, 2)}
    cert = info["certainty"]
    spill = SPILL_BONUS * min(1.0, (info["n_domains"] - 1) / 2.0)
    S = min(100.0, 100.0 * s * cert + spill)
    cut = cut or cuts()
    lvl = level_of(S, cut)
    fl, why = _floor_level(info, domain, info["mode"])
    if fl > lvl:
        lvl, S = fl, max(S, cut[fl - 2])                         # S lifted to the floor level's lower cut so S and level stay consistent
    return {"domain": domain, "S": round(float(S), 2), "level": int(lvl), "certainty": cert, "mode": info["mode"], "factors": fac, "floor": why, "spill": round(spill, 2)}


def score_event(x, info=None, weights=None, cut=None):
    """x: dict-like (see factors.build_info). One row per assigned domain (D01..D09), primary first. D00 is not scored."""
    info = info or FA.build_info(x)
    doms = x.get("domains")
    if isinstance(doms, str):
        try:
            doms = json.loads(doms)
        except Exception:
            doms = None
    order = []
    prim = x.get("primary_domain")
    for d in ([{"domain": prim, "role": "primary"}] + list(doms or [])):
        dm = d.get("domain")
        if dm and dm != "D00" and dm in FA.DEFAULT_WEIGHTS and dm not in [o[0] for o in order]:
            order.append((dm, d.get("role", "secondary")))
    rows = []
    for dm, role in order:
        r = score_domain(info, dm, weights, cut)
        r["is_primary"] = (dm == prim) or (not rows and role == "primary")
        rows.append(r)
    return rows


# ------------------------------------------------------------------ attention / priority
def source_tier(src):
    if not src:
        return 0.5
    s = str(src).lower().replace("www.", "")
    return TIER.get(s, 0.5)


def attention(df):
    """df columns: domain, date (ISO or None), n_items, n_unique_sources, tier (0..1). Percentile 0..100 within (domain, day); groups with <5 rows fall back to the domain within +-3 days, then the domain."""
    raw = np.log1p(df["n_unique_sources"].fillna(1)) + np.log1p(df["n_items"].fillna(1)) + df["tier"].fillna(0.5)
    out = pd.Series(50.0, index=df.index)
    d = pd.to_datetime(df["date"], errors="coerce")
    for dom, g in df.groupby("domain"):
        idx = g.index
        for i in idx:
            same = idx[(d.loc[idx] == d.loc[i])] if pd.notna(d.loc[i]) else idx[:0]
            if len(same) < 5 and pd.notna(d.loc[i]):
                same = idx[((d.loc[idx] - d.loc[i]).abs() <= pd.Timedelta(days=3)).values]
            if len(same) < 5:
                same = idx
            v = raw.loc[same]
            out.loc[i] = 100.0 * ((v < raw.loc[i]).sum() + 0.5 * (v == raw.loc[i]).sum()) / len(v)
    return out.round(2)


def priority(S, A, is_primary, escalation=0.0):
    """P = 0.7*S + 0.3*A + 10*escalation; secondary-domain rows discounted x0.8 (event priority = max over its rows)."""
    p = 0.7 * np.asarray(S, float) + 0.3 * np.asarray(A, float) + 10.0 * np.asarray(escalation, float)
    return np.minimum(100.0, np.where(np.asarray(is_primary), p, 0.8 * p)).round(2)


def calibrate_levels(S_values, target=(0.35, 0.30, 0.20, 0.10, 0.05)):
    """pooled quantile cutpoints so the pooled level distribution is ~target (a relative scale); frozen afterwards in levels.json"""
    q = np.cumsum(target)[:-1]
    c = [round(float(np.quantile(S_values, x)), 1) for x in q]
    levels_path().write_text(json.dumps({"cuts": c, "target": list(target), "n": int(len(S_values)), "weights": weights_mode()}, indent=1))
    return c


# ------------------------------------------------------------------ Bradley-Terry weight fit
def load_pairs(df):
    """normalise a G4 pairs table to columns domain, a, b, y (1: a more severe, 0: b, 0.5: tie). Accepts winner in {A,B,tie}, both-order columns, or item_uid winners."""
    cols = {c.lower(): c for c in df.columns}
    a = cols.get("item_uid_a") or cols.get("a_uid") or cols.get("a")
    b = cols.get("item_uid_b") or cols.get("b_uid") or cols.get("b")
    rows = []
    for r in df.itertuples(index=False):
        rd = r._asdict()
        va, vb = rd[a], rd[b]
        w = None
        for k in ("winner", "more_severe", "choice", "winner_ab", "verdict"):
            if k in rd and rd[k] is not None:
                w = rd[k]; break
        ws = [w]
        if "winner_ba" in rd and rd["winner_ba"] is not None:                 # second order: A/B refer to swapped positions
            ws.append({"A": "B", "B": "A"}.get(str(rd["winner_ba"]).upper(), rd["winner_ba"]))
        ys = []
        for w_ in ws:
            s = str(w_).strip()
            ys.append(1.0 if s in ("A", "a", str(va)) else 0.0 if s in ("B", "b", str(vb)) else 0.5)
        rows.append({"domain": rd.get("domain"), "a": va, "b": vb, "y": float(np.mean(ys))})
    return pd.DataFrame(rows)


def fit_bt(pairs, feat, l2=0.5, n0=200):
    """pairs: DataFrame(domain, a, b, y); feat(uid, domain) -> {factor: scaled}. Non-negative logistic BT on factor differences, shrunk toward the rubric weights.
    -> {domain: {factor: weight}} normalised to sum 1 (also returns diagnostics)."""
    from scipy.optimize import minimize
    out, diag = {}, {}
    for dom, g in pairs.groupby("domain"):
        if dom not in FA.DEFAULT_WEIGHTS:
            continue
        names = list(FA.DEFAULT_WEIGHTS[dom])
        D, y = [], []
        for r in g.itertuples():
            fa, fb = feat(r.a, dom), feat(r.b, dom)
            D.append([fa[k] - fb[k] for k in names]); y.append(r.y)
        D, y = np.array(D), np.array(y)
        w0 = np.array([FA.DEFAULT_WEIGHTS[dom][k] for k in names])

        def nll(w):
            z = D @ w
            return float(np.sum(np.logaddexp(0, -z) * y + np.logaddexp(0, z) * (1 - y)) + l2 * np.sum((w - w0 * 8) ** 2))
        res = minimize(nll, x0=w0 * 8, bounds=[(0, None)] * len(names), method="L-BFGS-B")
        w = res.x / max(res.x.sum(), 1e-9)
        alpha = len(g) / (len(g) + n0)
        wf = (1 - alpha) * w0 + alpha * w
        out[dom] = {k: round(float(v), 5) for k, v in zip(names, wf / wf.sum())}
        z = D @ res.x
        diag[dom] = {"n_pairs": len(g), "alpha": round(alpha, 3), "train_acc": float(np.mean((z > 0) == (y > 0.5))) if len(y) else None}
    return out, diag


# ------------------------------------------------------------------ batch over the item store (items treated as events)
def score_items(I, weights=None, cut=None, with_entities=None, infos=None):
    """infos: optional dict item_uid -> evidence (filled when empty) so a second pass with new cutpoints/weights does not re-parse the text"""
    rows = []
    infos = infos if infos is not None else {}
    ents = {} if with_entities is None else dict(zip(with_entities.item_uid, with_entities.entities))
    for r in I.to_dict("records"):
        if ents.get(r["item_uid"]) is not None:
            r["entities"] = ents[r["item_uid"]]
        info = infos.get(r["item_uid"])
        if info is None:
            info = infos[r["item_uid"]] = FA.build_info(r)
        for s in score_event(r, info, weights, cut):
            rows.append({"event_id": r["item_uid"], "domain": s["domain"], "is_primary": s["is_primary"], "S": s["S"], "level": s["level"], "certainty": s["certainty"], "mode": s["mode"],
                         "floor": s["floor"], "factors": json.dumps(s["factors"]), "date": (str(r.get("published_date"))[:10] if r.get("published_date") else None),
                         "n_items": r.get("n_items", 1), "n_unique_sources": r.get("n_unique_sources", 1), "tier": r.get("src_tier", source_tier(r.get("source"))),
                         "killed": info["counts_lead"]["killed"], "injured": info["counts_lead"]["injured"], "killed_any": max(info["counts_lead"]["killed"], info["counts"]["killed"] / 0.6 if info["counts"]["killed"] else 0.0), "usd": info["usd"]})
    return pd.DataFrame(rows)


if __name__ == "__main__":
    I = pd.read_parquet(config.STORE / "items.parquet")
    I = I[I.primary_domain.notna() & (I.primary_domain != "D00")].reset_index(drop=True)
    if len(sys.argv) > 1:
        I = I.sample(int(sys.argv[1]), random_state=0)
    import time
    t = time.time(); infos = {}
    Z = score_items(I, cut=DEFAULT_CUTS, infos=infos)                  # pass 1: default cutpoints, collects evidence
    print("pass 1:", len(I), "items ->", len(Z), "rows in", round(time.time() - t, 1), "s")
    if not levels_path().exists() and len(I) >= 1000:
        print("calibrated cuts", calibrate_levels(Z[Z.is_primary].S.values))
    Z = score_items(I, cut=cuts(), infos=infos)                        # pass 2: frozen cutpoints (floors re-applied)
    out = config.STORE / ("severity_items_prelim.parquet" if len(sys.argv) == 1 else "severity_items_sample.parquet")
    Z.to_parquet(out, index=False)
    P = Z[Z.is_primary]
    print(P.groupby("domain").S.describe().round(1)[["count", "mean", "50%", "max"]])
    print(pd.crosstab(P.domain, P.level))
