#!/usr/bin/env python3
"""Step 6: validate nighttime-light growth against population and GDP (state / province or country level).

Needs a CSV that YOU supply (nothing is invented or downloaded). Required columns:
    iso3            3-letter country code (as in outputs/economic_boom/region_ranking.csv)
    name            state / province name (leave empty or use --level adm0 for country rows)
  plus at least one of:
    pop_2019, pop_2025          population (any consistent unit)
    gdp_2019, gdp_2025          GDP (any consistent currency/unit)
    gdp                         a single GDP level (used if the 2019/2025 pair is missing)
Light growth = absolute change in sum of light 2019 -> 2025 (region_ranking.csv, column abs_change). Rows are matched on iso3 + name
(case / accent insensitive). Unmatched rows are listed, never silently dropped.

Usage:  python 06_validate.py --data my_data.csv [--level adm1|adm0] [--eligible-only]
Outputs (WEB_DIR): validation_results.json, validation_<variable>.png, validation_matched.csv"""
import argparse, json, sys, unicodedata
import numpy as np, pandas as pd
import config as C

def norm(x):
    x = unicodedata.normalize("NFKD", str(x)).encode("ascii", "ignore").decode().lower()
    return "".join(ch for ch in x if ch.isalnum())

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--data"); ap.add_argument("--level", default="adm1", choices=["adm1", "adm0"])
    ap.add_argument("--eligible-only", action="store_true", help="use only regions that pass the ranking filters"); args = ap.parse_args()
    if not args.data:
        print(__doc__); print("\nNO DATA FILE GIVEN -> nothing was computed. Please supply a CSV with population and/or GDP per state/province "
                             "(columns above) and re-run with --data <file>."); sys.exit(2)
    from scipy.stats import spearmanr
    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
    rr = pd.read_csv(C.WEB_DIR / "region_ranking.csv"); rr = rr[rr.level == args.level].copy()
    if args.eligible_only: rr = rr[rr.eligible]
    ext = pd.read_csv(args.data); need = {"iso3", "name"}
    if not need <= set(ext.columns): sys.exit(f"data file must have columns {sorted(need)}; found {list(ext.columns)}")
    for d in (rr, ext): d["_k"] = d["iso3"].astype(str).str.upper() + "|" + d["name"].map(norm)
    m = rr.merge(ext.drop(columns=["iso3", "name"]), on="_k", how="inner")
    un = sorted(set(ext["_k"]) - set(rr["_k"])); print(f"matched {len(m)} of {len(ext)} rows in your file; {len(un)} unmatched" + (f" (e.g. {un[:5]})" if un else ""))
    tests = {}
    if {"pop_2019", "pop_2025"} <= set(m.columns): m["pop_growth_abs"] = m.pop_2025 - m.pop_2019; m["pop_growth_pct"] = (m.pop_2025 / m.pop_2019 - 1) * 100; tests["population growth (absolute)"] = "pop_growth_abs"; tests["population growth (%)"] = "pop_growth_pct"
    if {"gdp_2019", "gdp_2025"} <= set(m.columns): m["gdp_growth_abs"] = m.gdp_2025 - m.gdp_2019; m["gdp_growth_pct"] = (m.gdp_2025 / m.gdp_2019 - 1) * 100; tests["GDP growth (absolute)"] = "gdp_growth_abs"; tests["GDP growth (%)"] = "gdp_growth_pct"
    elif "gdp" in m.columns: tests["GDP (level)"] = "gdp"
    if not tests: sys.exit("no usable columns: need pop_2019+pop_2025 and/or gdp_2019+gdp_2025 (or gdp)")
    res = {}
    for label, col in tests.items():
        d = m[["name", "iso3", "abs_change", col]].replace([np.inf, -np.inf], np.nan).dropna()
        if len(d) < 5: res[label] = dict(n=len(d), note="fewer than 5 matched regions, not computed"); print(f"{label}: n={len(d)} too few"); continue
        rho, p = spearmanr(d["abs_change"], d[col]); res[label] = dict(n=int(len(d)), spearman_rho=float(rho), p_value=float(p)); print(f"{label}: n={len(d)}  Spearman rho={rho:.3f}  p={p:.4g}")
        fig, ax = plt.subplots(figsize=(6.4, 5)); ax.scatter(d[col], d["abs_change"], s=14, alpha=.7)
        ax.set_xlabel(label); ax.set_ylabel(f"Absolute change in sum of light {C.YEARS[0]}-{C.YEARS[-1]}"); ax.set_title(f"Nighttime-light growth vs {label}\nSpearman rho={rho:.2f}, p={p:.3g}, n={len(d)}", fontsize=10)
        ax.set_xscale("symlog") if (d[col] > 0).all() and d[col].max() / max(d[col].min(), 1e-9) > 100 else None
        fig.tight_layout(); fig.savefig(C.WEB_DIR / f"validation_{col}.png", dpi=130); plt.close(fig)
    (C.WEB_DIR / "validation_results.json").write_text(json.dumps(dict(level=args.level, data_file=str(args.data), matched=int(len(m)), unmatched_in_your_file=un, results=res), indent=1))
    m.drop(columns=["_k"]).to_csv(C.WEB_DIR / "validation_matched.csv", index=False); print("wrote validation_results.json, validation_*.png, validation_matched.csv")

if __name__ == "__main__":
    main()
