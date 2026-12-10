"""Stage dyn: metrics_daily / metrics_entity_summary / metrics_outlook / top_movers for a run directory (domain, location, actor, event, story series).
Needs items_enriched, events, severity, stories, stories_events in <out>. Runs dynamics/run_stream.py with RUN_DIR=<out>."""
import os, sys, subprocess, pathlib

HERE = pathlib.Path(__file__).resolve().parent


def run(out):
    out = pathlib.Path(out)
    missing = [f for f in ("items_enriched.parquet", "events.parquet", "severity.parquet", "stories.parquet", "stories_events.parquet") if not (out / f).exists()]
    if missing:
        raise FileNotFoundError(f"dynamics needs {missing} in {out} (run the group, story and sev stages first)")
    subprocess.run([sys.executable, str(HERE / "run_stream.py")], env={**os.environ, "RUN_DIR": str(out)}, check=True)
    import pandas as pd
    md = pd.read_parquet(out / "metrics_daily.parquet")
    return f"{len(md)} daily metric rows, {md.entity_kind.nunique()} entity kinds"
