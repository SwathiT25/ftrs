"""Test dynamics on real daily series: ACLED events per country-day (2018-2024). Checks that burst/velocity/acceleration respond at known spikes, estimates the false-alarm rate,
and back-tests the 7-day outlook (Holt-damped ETS vs Poisson GLM vs naive). Reads only the needed ACLED columns in batches (RAM budget)."""
import os
for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "4")
import sys, json, pathlib, time
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from dynamics import metrics as DM

SPIKES = [("Ukraine", "2022-02-24", "invasion"), ("Israel", "2023-10-07", "Hamas attack"), ("Palestine", "2023-10-07", "Gaza war start"), ("Sudan", "2023-04-15", "RSF-SAF war"),
          ("Myanmar", "2021-02-01", "coup / protests"), ("Sri Lanka", "2022-07-09", "presidential palace stormed"), ("Bangladesh", "2024-07-18", "quota-protest violence"),
          ("Kenya", "2024-06-25", "Finance Bill protests"), ("Niger", "2023-07-26", "coup"), ("Burkina Faso", "2022-09-30", "coup")]
QUIET = ["Japan", "Canada", "Switzerland", "Gabon"]
COUNTRIES = sorted({c for c, _, _ in SPIKES} | set(QUIET) | {"Pakistan", "India", "Nigeria", "Syria"})


def load():
    import pyarrow.parquet as pq
    pf = pq.ParquetFile(config.STORE / "acled.parquet"); parts = []
    for b in pf.iter_batches(batch_size=200000, columns=["event_date", "country", "admin1", "fatalities", "latitude", "longitude"]):
        d = b.to_pandas(); d = d[d.country.isin(COUNTRIES) & (d.event_date >= "2018-01-01")]
        if len(d):
            parts.append(d)
    A = pd.concat(parts, ignore_index=True)
    A["lat"] = pd.to_numeric(A.latitude, errors="coerce"); A["lon"] = pd.to_numeric(A.longitude, errors="coerce"); A["date"] = pd.to_datetime(A.event_date)
    return A


def daily_table(A):
    first = A.groupby(["country", "admin1"]).date.min().reset_index().rename(columns={"date": "first"})
    newc = first.groupby(["country", "first"]).size().rename("new_admin1").reset_index().rename(columns={"first": "date"})
    g = A.groupby(["country", "date"]).agg(items=("fatalities", "size"), killed=("fatalities", "sum"), lat_min=("lat", "min"), lat_max=("lat", "max"), lon_min=("lon", "min"), lon_max=("lon", "max")).reset_index()
    g = g.merge(newc, on=["country", "date"], how="left")
    g["severity"] = np.minimum(100.0, 12 * np.log1p(g.killed))
    return g


def run():
    t = time.time(); A = load(); print("loaded", len(A), "rows", round(time.time() - t), "s", flush=True)
    D = daily_table(A); del A
    res = {"spikes": [], "countries": {}}
    mets = {}
    for c, d in D.groupby("country"):
        m = DM.entity_metrics(d.drop(columns="country"), casualty="cumsum"); m.insert(0, "entity_id", c); m.insert(0, "entity_kind", "location"); mets[c] = m
    allm = pd.concat(mets.values(), ignore_index=True)
    allm.to_parquet(config.STORE / "metrics_daily_acled_test.parquet", index=False)
    # --- known spikes
    for c, dt, what in SPIKES:
        m = mets[c].set_index("date"); d0 = pd.Timestamp(dt)
        win = m.loc[d0 - pd.Timedelta(days=3): d0 + pd.Timedelta(days=3)]
        det = win[win.burst == 1]
        # onset: first burst day inside the window; peak: day with max items within +-3 days
        pk = win["items"].idxmax(); post = m.loc[pk + pd.Timedelta(days=1): pk + pd.Timedelta(days=10)]
        pre = m.loc[pk - pd.Timedelta(days=3): pk]
        res["spikes"].append({"country": c, "date": dt, "event": what, "items_on_day": float(m["items"].get(d0, np.nan)), "baseline_28d_mean": float(m["items"].shift(1).rolling(28).mean().get(d0, np.nan)),
                              "burst_z_on_day": round(float(m.burst_z.get(d0, np.nan)), 1), "max_burst_z_pm3d": round(float(win.burst_z.max()), 1), "burst_flag_pm3d": bool(len(det) > 0),
                              "first_flag": str(det.index.min().date()) if len(det) else None, "kleinberg_state_max": int(win.burst_state.max()),
                              "velocity_logratio_max_pm3d": round(float(win.velocity_logratio.max()), 2), "acceleration_positive_before_peak": bool((pre.acceleration > 0).any()),
                              "acceleration_negative_after_peak_10d": bool((post.acceleration < 0).any()), "peak_day": str(pk.date()), "peak_items": float(win["items"].max())})
    sp = pd.DataFrame(res["spikes"])
    res["spike_detection_rate"] = float(sp.burst_flag_pm3d.mean()); res["acc_pos_before_peak_rate"] = float(sp.acceleration_positive_before_peak.mean()); res["acc_neg_after_peak_rate"] = float(sp.acceleration_negative_after_peak_10d.mean())
    # --- false alarms: burst flag rate outside +-14 days of any listed spike; quiet countries separately
    fa = {}
    for c, m in mets.items():
        mm = m.set_index("date"); mask = pd.Series(True, index=mm.index)
        for cc, dt, _ in SPIKES:
            if cc == c:
                d0 = pd.Timestamp(dt); mask &= ~((mm.index >= d0 - pd.Timedelta(days=14)) & (mm.index <= d0 + pd.Timedelta(days=14)))
        mm = mm[mask & mm.burst_z.notna()]
        fa[c] = round(float(mm.burst.mean()), 4)
    res["burst_flag_rate_outside_spikes"] = fa
    res["burst_flag_rate_mean_all"] = round(float(np.mean(list(fa.values()))), 4); res["burst_flag_rate_mean_quiet"] = round(float(np.mean([fa[c] for c in QUIET])), 4)
    # --- outlook backtest on non-spike origins
    rng = np.random.default_rng(0); rows = []
    for c, m in mets.items():
        y = m["items"].values; dts = m.date.values
        for o in rng.integers(150, len(y) - 8, 12):
            hist, fut = y[o - 120:o], y[o:o + 7]
            try:
                h_m, h_lo, h_hi = DM.holt_damped(hist, 7); g_m, g_lo, g_hi = DM.poisson_glm(hist, dts[o - 120:o], 7)
            except Exception:
                continue
            naive = np.full(7, hist[-7:].mean())
            rows.append({"country": c, "mae_naive": np.abs(fut - naive).mean(), "mae_holt": np.abs(fut - h_m).mean(), "mae_glm": np.abs(fut - g_m).mean(),
                         "cov_holt": float(((fut >= h_lo) & (fut <= h_hi)).mean()), "cov_glm": float(((fut >= g_lo) & (fut <= g_hi)).mean()), "scale": hist[-7:].mean() + 1})
    B = pd.DataFrame(rows)
    res["outlook_backtest"] = {"n_forecasts": len(B), "mae_naive_vs_holt_vs_glm_scaled": [round(float((B[k] / B.scale).mean()), 3) for k in ("mae_naive", "mae_holt", "mae_glm")],
                               "interval80_coverage_holt": round(float(B.cov_holt.mean()), 3), "interval80_coverage_glm": round(float(B.cov_glm.mean()), 3)}
    res["secs"] = round(time.time() - t)
    (config.LOGS / "dyn_acled_test.json").write_text(json.dumps(res, indent=1, default=str))
    return res, sp


if __name__ == "__main__":
    res, sp = run()
    pd.set_option("display.width", 250); pd.set_option("display.max_columns", 30)
    print(sp[["country", "date", "items_on_day", "baseline_28d_mean", "burst_z_on_day", "max_burst_z_pm3d", "burst_flag_pm3d", "first_flag", "kleinberg_state_max", "acceleration_positive_before_peak", "acceleration_negative_after_peak_10d"]].to_string(index=False))
    print({k: v for k, v in res.items() if k not in ("spikes",)})
