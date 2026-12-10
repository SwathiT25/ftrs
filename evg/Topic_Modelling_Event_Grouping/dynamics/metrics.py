"""Dynamics for analysts: per entity (event | story | actor | location | domain) daily series -> velocity, acceleration, bursts, spread, casualties, persistence, contestation,
spillover, lead/lag by source tier, and a 7-day outlook. Pure pandas/numpy/scipy/sklearn (statsmodels is not installed, so ETS is implemented here).

Input convention: one row per (entity, day) with columns
  date, items, [unique_sources, severity, killed, injured, claimed, factual, denied, tier_max, tier_min]            numeric
  [admin1_set, country_set, actor_set, domain_set]  python sets   OR  [new_admin1] numeric (ACLED-scale tables)
  [lat_min, lat_max, lon_min, lon_max]  daily bounding box (dispersion radius = half the diagonal of the cumulative box)
Outputs are written per SCHEMA.md: metrics_daily (entity_kind, entity_id, date, items, unique_sources, severity, velocity, acceleration, burst_z, ...)."""
import os
for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "4")
import math, itertools
import numpy as np, pandas as pd
from scipy.stats import poisson

SPAN = 3            # EWMA span (days) for the volume/severity smoothing
BASE = 28           # trailing baseline window (days) for the burst z-score
EARTH = 6371.0


def _ewm(x, span=SPAN):
    return pd.Series(x, dtype=float).ewm(span=span, adjust=False).mean().values


def _hav(lat1, lon1, lat2, lon2):
    p1, p2 = np.radians(lat1), np.radians(lat2)
    a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lon2 - lon1) / 2) ** 2
    return 2 * EARTH * np.arcsin(np.sqrt(a))


def kleinberg(counts, s=2.0, gamma=1.0, k=3):
    """Kleinberg (2002) burst states for a count series: k states with Poisson rates lam0*s^i (lam0 = series mean), cost gamma*ln(n) per upward move. -> int state per day (0 = baseline)."""
    x = np.asarray(counts, float); n = len(x)
    if n < 3 or x.sum() == 0:
        return np.zeros(n, int)
    lam = max(x.mean(), 1e-3) * (s ** np.arange(k))
    emit = -poisson.logpmf(np.round(x)[:, None], lam[None, :])                                  # [n, k]
    trans = np.array([[gamma * (j - i) * math.log(n) if j > i else 0.0 for j in range(k)] for i in range(k)])
    cost = np.full((n, k), np.inf); back = np.zeros((n, k), int)
    cost[0] = emit[0] + np.array([gamma * j * math.log(n) for j in range(k)])
    for t in range(1, n):
        tot = cost[t - 1][:, None] + trans                                                       # [from, to]
        back[t] = tot.argmin(0); cost[t] = tot.min(0) + emit[t]
    st = np.zeros(n, int); st[-1] = cost[-1].argmin()
    for t in range(n - 1, 0, -1):
        st[t - 1] = back[t, st[t]]
    return st


def burst_z(items, base=BASE, expanding=False, min_hist=7):
    """z of today's count vs the trailing `base` days (today excluded); Poisson variance floor so quiet series do not explode. NaN until 7 days of history."""
    x = pd.Series(items, dtype=float)
    if expanding:                                              # short streams: baseline = all previous days, needs >= min_hist of them
        mu = x.shift(1).expanding(min_periods=min_hist).mean(); sd = x.shift(1).expanding(min_periods=min_hist).std()
    else:
        mu = x.shift(1).rolling(base, min_periods=7).mean(); sd = x.shift(1).rolling(base, min_periods=7).std()
    floor = np.sqrt(np.maximum(mu, 0.25))
    return ((x - mu) / np.maximum(sd.fillna(0), floor)).values


def _full_index(d, start=None, end=None):
    return pd.date_range(start or d["date"].min(), end or d["date"].max(), freq="D")


def entity_metrics(d, span=SPAN, base=BASE, casualty="cummax", expanding=False, min_hist=7, start=None, end=None):
    """d: one entity's daily rows (sorted or not). -> DataFrame on a complete daily index with the metric columns (see module docstring). casualty: 'cummax' (an event's death toll is a running max) or 'cumsum'."""
    d = d.copy(); d["date"] = pd.to_datetime(d["date"])
    idx = _full_index(d, start, end)
    g = d.set_index("date").reindex(idx)
    out = pd.DataFrame(index=idx)
    out["items"] = g["items"].fillna(0).astype(float)
    out["unique_sources"] = (g["unique_sources"] if "unique_sources" in g else out["items"]).fillna(0)
    e = _ewm(out["items"].values, span)
    out["items_ewma"] = e
    out["velocity"] = np.r_[np.nan, np.diff(e)]
    out["velocity_logratio"] = np.r_[np.nan, np.log((e[1:] + 1) / (e[:-1] + 1))]
    out["acceleration"] = out["velocity"].diff()
    z = burst_z(out["items"].values, base, expanding, min_hist); out["burst_z"] = z
    out["insufficient_history"] = np.arange(len(out)) < min_hist
    ks = kleinberg(out["items"].values); out["burst_state"] = ks
    out["burst"] = ((np.nan_to_num(z, nan=0) >= 3) | ((ks >= 1) & (np.nan_to_num(z, nan=0) >= 2))).astype(int)
    if "severity" in g:                                           # severity persists between reports (forward fill), smoothed like volume
        sv = g["severity"].ffill().fillna(0).values
        out["severity"] = g["severity"].values
        es = _ewm(sv, span); out["severity_ewma"] = es
        out["severity_velocity"] = np.r_[np.nan, np.diff(es)]; out["severity_acceleration"] = out["severity_velocity"].diff()
    if "killed" in g:
        k = g["killed"].fillna(0).values
        cum = np.maximum.accumulate(k) if casualty == "cummax" else np.cumsum(k)
        out["killed_daily"] = k; out["killed_cum"] = cum
        out["casualty_velocity"] = np.r_[np.nan, np.diff(_ewm(cum, span))]; out["casualty_acceleration"] = out["casualty_velocity"].diff()
        if "injured" in g:
            ij = g["injured"].fillna(0).values
            out["injured_cum"] = np.maximum.accumulate(ij) if casualty == "cummax" else np.cumsum(ij)
    # contestation: claimed vs confirmed
    if {"claimed", "factual"} <= set(g.columns):
        c, f = g["claimed"].fillna(0), g["factual"].fillna(0)
        out["claimed_ratio"] = (c / (c + f)).where((c + f) > 0)
        if "denied" in g:
            out["denied"] = g["denied"].fillna(0)
    # spread / internationalisation / new actors / spillover
    for col, nm in (("admin1_set", "admin1"), ("country_set", "countries"), ("actor_set", "actors"), ("domain_set", "domains")):
        if col in g:
            seen, cum_n, new_n = set(), [], []
            for v in g[col]:
                s = v if isinstance(v, (set, frozenset, list, tuple)) else ()
                new = set(s) - seen; seen |= set(s); new_n.append(len(new)); cum_n.append(len(seen))
            out[f"new_{nm}"] = new_n; out[f"{nm}_cum"] = cum_n
    if "new_admin1" in g:
        out["new_admin1"] = g["new_admin1"].fillna(0).values; out["admin1_cum"] = np.cumsum(out["new_admin1"].values)
    if {"lat_min", "lat_max", "lon_min", "lon_max"} <= set(g.columns):
        la0 = g["lat_min"].expanding().min().ffill(); la1 = g["lat_max"].expanding().max().ffill(); lo0 = g["lon_min"].expanding().min().ffill(); lo1 = g["lon_max"].expanding().max().ffill()
        out["dispersion_km"] = (_hav(la0, lo0, la1, lo1) / 2).round(1)
    out.index.name = "date"
    return out.reset_index()


def entity_summary(d, m):
    """one row of persistence / lead-lag facts for an entity (d = its daily rows, m = entity_metrics output)."""
    it = m["items"].values; n = len(it)
    act = np.flatnonzero(it > 0)
    peak = int(it.argmax()) if n else 0
    e = m["items_ewma"].values
    half = np.nan
    if n:
        after = np.flatnonzero(e[peak:] <= 0.5 * e[peak])
        half = float(after[0]) if len(after) else np.nan
    react, gap = 0, 0
    for v in it[act[0]:] if len(act) else []:
        if v == 0:
            gap += 1
        else:
            if gap >= 3:
                react += 1
            gap = 0
    row = {"first_date": m["date"].iloc[0], "last_date": m["date"].iloc[-1], "span_days": n, "days_active": int(len(act)), "peak_items": float(it.max()) if n else 0.0,
           "peak_date": m["date"].iloc[peak] if n else None, "time_to_peak_days": int(peak - act[0]) if len(act) else None, "half_life_days": half, "reactivations": react,
           "total_items": float(it.sum())}
    if "burst" in m:
        row["burst_days"] = int(m["burst"].sum()); row["max_burst_z"] = float(np.nanmax(m["burst_z"].values)) if np.isfinite(m["burst_z"].values).any() else None
    if "killed_cum" in m:
        row["killed_final"] = float(m["killed_cum"].iloc[-1])
    if {"tier_max", "tier_min"} <= set(d.columns):                 # lead/lag: first report by a major (tier>=0.9) vs a local (<0.5) source
        dd = d.assign(date=pd.to_datetime(d["date"]))
        fm = dd.loc[dd.tier_max >= 0.9, "date"].min(); fl = dd.loc[dd.tier_min < 0.5, "date"].min()
        row["first_major"], row["first_local"] = fm, fl
        row["lead_days_major_vs_local"] = (fl - fm).days if pd.notna(fm) and pd.notna(fl) else np.nan
    return row


# ------------------------------------------------------------------ 7-day outlook
def holt_damped(y, h=7, grid=((0.2, 0.5, 0.8), (0.05, 0.2), (0.8, 0.95))):
    """Damped-trend Holt ETS on log1p(y), grid-searched on one-step SSE. -> (mean[h], lo[h], hi[h]) on the original scale (80% interval from residual sigma, variance growing with horizon)."""
    z = np.log1p(np.asarray(y, float)); n = len(z)
    best = None
    for a in grid[0]:
        for b in grid[1]:
            for ph in grid[2]:
                l, t = z[0], 0.0; sse = 0.0
                for i in range(1, n):
                    f = l + ph * t; sse += (z[i] - f) ** 2
                    l_new = a * z[i] + (1 - a) * f; t = b * (l_new - l) + (1 - b) * ph * t; l = l_new
                if best is None or sse < best[0]:
                    best = (sse, a, b, ph, l, t)
    sse, a, b, ph, l, t = best
    sig = math.sqrt(sse / max(n - 1, 1))
    mean, lo, hi = [], [], []
    for k in range(1, h + 1):
        f = l + sum(ph ** j for j in range(1, k + 1)) * t
        sd = sig * math.sqrt(1 + (k - 1) * a * a * (1 + b) ** 2 * 0.5)
        mean.append(max(np.expm1(f), 0)); lo.append(max(np.expm1(f - 1.2816 * sd), 0)); hi.append(np.expm1(f + 1.2816 * sd))
    return np.array(mean), np.array(lo), np.array(hi)


def poisson_glm(y, dates, h=7):
    """Poisson GLM on lag1, lag2, 7-day mean and weekday; recursive h-step forecast, 80% Poisson interval on the predicted mean. -> (mean, lo, hi)"""
    from sklearn.linear_model import PoissonRegressor
    y = np.asarray(y, float); dts = pd.DatetimeIndex(dates)
    def feats(hist, dt):
        w = np.zeros(7); w[dt.weekday()] = 1
        return np.r_[np.log1p(hist[-1]), np.log1p(hist[-2]), np.log1p(np.mean(hist[-7:])), w]
    X = np.array([feats(y[:i], dts[i]) for i in range(7, len(y))]); t = y[7:]
    m = PoissonRegressor(alpha=1e-3, max_iter=300).fit(X, t)
    hist = list(y); mean = []
    for k in range(1, h + 1):
        dt = dts[-1] + pd.Timedelta(days=k)
        mu = float(m.predict(feats(np.array(hist), dt)[None, :])[0]); mean.append(mu); hist.append(mu)
    mean = np.array(mean)
    return mean, poisson.ppf(0.1, mean), poisson.ppf(0.9, mean)


def outlook(m, h=7, min_days=14):
    """-> long DataFrame (horizon, method, yhat, lo, hi) for one entity's items series, or None when the history is too short / empty."""
    y = m["items"].values
    if len(y) < min_days or y.sum() == 0:
        return None
    rows = []
    for name, fn in (("holt_damped", lambda: holt_damped(y, h)), ("poisson_glm", lambda: poisson_glm(y, m["date"].values, h))):
        try:
            mu, lo, hi = fn()
        except Exception:
            continue
        rows += [{"horizon": k + 1, "method": name, "yhat": float(mu[k]), "lo": float(lo[k]), "hi": float(hi[k])} for k in range(h)]
    return pd.DataFrame(rows) if rows else None


# ------------------------------------------------------------------ table builders
def aggregate_obs(obs, key="entity_id"):
    """obs: one row per item mention (entity_id, date, item_uid, source, tier, severity, killed, injured, mode, lat, lon, admin1, country, actors(list), domains(list)) -> per entity-day table in the module convention."""
    o = obs.copy(); o["date"] = pd.to_datetime(o["date"]).dt.normalize()
    def flat(s):
        return set(itertools.chain.from_iterable(v for v in s if isinstance(v, (list, tuple, set))))
    agg = {"items": ("item_uid", "nunique"), "unique_sources": ("source", "nunique"), "severity": ("severity", "max"), "killed": ("killed", "max"), "injured": ("injured", "max"),
           "claimed": ("mode", lambda s: int((s == "claimed").sum())), "factual": ("mode", lambda s: int((s == "factual").sum())), "denied": ("mode", lambda s: int((s == "denied").sum())),
           "tier_max": ("tier", "max"), "tier_min": ("tier", "min"), "lat_min": ("lat", "min"), "lat_max": ("lat", "max"), "lon_min": ("lon", "min"), "lon_max": ("lon", "max")}
    agg = {k: v for k, v in agg.items() if v[0] in o.columns}
    g = o.groupby([key, "date"]).agg(**agg).reset_index()
    for col, src in (("admin1_set", "admin1"), ("country_set", "country"), ("actor_set", "actors"), ("domain_set", "domains")):
        if src in o.columns:
            vals = o.groupby([key, "date"])[src].agg(lambda s: flat(s) if isinstance(s.iloc[0], (list, tuple, set)) else set(s.dropna()))
            g[col] = vals.reindex(pd.MultiIndex.from_frame(g[[key, "date"]])).values
    return g


def metrics_for_all(daily, kind, key="entity_id", min_days=1, casualty="cummax", with_outlook=True, **kw):
    """daily: aggregate_obs output (several entities). -> (metrics_daily, entity_summary, outlook) DataFrames."""
    md, sm, ol = [], [], []
    for eid, d in daily.groupby(key):
        if d["items"].sum() < min_days:
            continue
        m = entity_metrics(d, casualty=casualty, **kw)
        m.insert(0, "entity_id", eid); m.insert(0, "entity_kind", kind); md.append(m)
        s = entity_summary(d, m); s.update({"entity_kind": kind, "entity_id": eid}); sm.append(s)
        if with_outlook:
            o = outlook(m)
            if o is not None:
                o.insert(0, "entity_id", eid); o.insert(0, "entity_kind", kind); ol.append(o)
    cat = lambda L: pd.concat(L, ignore_index=True) if L else pd.DataFrame()
    return cat(md), pd.DataFrame(sm), cat(ol)
