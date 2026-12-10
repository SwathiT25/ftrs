"""Stage sev: event casualties from the member items (context-aware parser), then severity per (event, domain).
  <out>/events.parquet is rewritten with the recomputed casualties (original kept as events_pre_casualty.parquet); writes <out>/severity.parquet.
Runs severity/fix_casualties.py and severity/run_events.py as they are (they are env-driven scripts)."""
import os, sys, shutil, subprocess, pathlib

HERE = pathlib.Path(__file__).resolve().parent


def run(out):
    out = pathlib.Path(out)
    ev, items = out / "events.parquet", out / "items_enriched.parquet"
    fixed = out / "events_casualty_fixed.parquet"
    env = {**os.environ, "EVENTS_FILE": str(ev), "ITEMS_FILE": str(items), "EVENTS_OUT": str(fixed)}
    subprocess.run([sys.executable, str(HERE / "fix_casualties.py")], env=env, check=True)
    shutil.copy2(ev, out / "events_pre_casualty.parquet"); shutil.move(str(fixed), str(ev))
    env = {**os.environ, "EVENTS_FILE": str(ev), "ITEMS_FILE": str(items), "SEVERITY_OUT": str(out / "severity.parquet")}
    subprocess.run([sys.executable, str(HERE / "run_events.py")], env=env, check=True)
    import pandas as pd
    Z = pd.read_parquet(out / "severity.parquet")
    return f"{Z.event_id.nunique()} events scored, {len(Z)} rows"
