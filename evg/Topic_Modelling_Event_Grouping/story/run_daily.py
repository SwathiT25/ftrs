"""Stage story: storylines (Leiden over the event link graph, persistent ids, phases) for a run directory.
group.run_daily already builds stories with --stories; this stage builds them only when stories.parquet is missing, and optionally names them with Gemma (env STORY_NAME_N = max stories to name).
Reads <out>/events.parquet + events_emb.npy; writes <out>/stories.parquet, stories_events.parquet."""
import os, sys, pathlib
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config


def run(out):
    out = pathlib.Path(out)
    sp, sep = out / "stories.parquet", out / "stories_events.parquet"
    if sp.exists() and sep.exists():
        S = pd.read_parquet(sp)
        return f"{len(S)} stories (built by the group stage)"
    from story.build import build_stories
    ev = pd.read_parquet(out / "events.parquet"); cent = np.load(out / "events_emb.npy")
    prev = pd.read_parquet(os.environ["PREV_STORY_EVENTS"]) if os.environ.get("PREV_STORY_EVENTS") else None
    S, SE, _ = build_stories(ev, cent, window_days=min(int(os.environ.get("GROUP_WINDOW_DAYS", "90")), 90), prev_story_events=prev, log_path=config.STORE / "stories_log.jsonl")
    n = int(os.environ.get("STORY_NAME_N", "0"))
    if n and len(S):
        from story.name import name_stories
        S = name_stories(S, ev, n)
    S.to_parquet(sp, index=False); SE.to_parquet(sep, index=False)
    return f"{len(S)} stories"
