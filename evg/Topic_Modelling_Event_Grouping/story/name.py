"""OPTIONAL light-production hook: Gemma writes a story title + summary from its events. Max 2 concurrent requests (coordinator budget). Falls back to the headline of the largest event."""
import sys, json, asyncio, pathlib
import pandas as pd
from pydantic import BaseModel
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "teacher"))


class StoryName(BaseModel):
    title: str
    summary: str


SYSTEM = ("You name a news storyline from its events (chronological headlines and one-line summaries). Output JSON: title (<= 12 words, neutral, names the main actors and the development) "
          "and summary (<= 60 words, what happened and how it evolved). Use only facts present in the input.")


async def _run(stories, events, limit, conc=2):
    import _gemma as G
    pool = await G.make_pool("story_name", conc)
    sem = asyncio.Semaphore(conc)
    ev = events.set_index("event_id")

    async def one(r):
        eids = json.loads(r.event_ids)[:10]
        lines = [f"{ev.loc[e].date}: {ev.loc[e].headline} - {ev.loc[e].summary}" for e in sorted(eids, key=lambda e: ev.loc[e].date or "")]
        async with sem:
            obj, err = await G.ask(pool, SYSTEM, "EVENTS:\n" + "\n".join(lines), StoryName, tag="story", max_tokens=400)
        return r.story_id, (obj.title, obj.summary) if obj else (None, None)
    res = await asyncio.gather(*[one(r) for r in stories.head(limit).itertuples()])
    await pool.close()
    return dict(res)


def name_stories(stories, events, limit=20):
    names = asyncio.run(_run(stories, events, limit))
    s = stories.copy()
    for sid, (t, sm) in names.items():
        if t:
            s.loc[s.story_id == sid, ["title", "summary", "title_source"]] = [t, sm, "gemma"]
    return s
