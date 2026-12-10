"""G3: typical action intensity (1-5) for each of the 297 taxonomy subtopics -> store/teacher_g3_intensity.json (feeds severity factor 'action intensity')."""
import os, sys, json, asyncio, statistics, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _gemma as G
from pydantic import BaseModel, ConfigDict, Field


class Intensity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rubric_note: str
    intensity: int = Field(ge=1, le=5)


SYSTEM = """You rate how intense the TYPICAL news event of a taxonomy subtopic is, for a security / geopolitics / economic-security monitoring system.
Scale (rate the typical case of the subtopic, not the worst imaginable one):
1 = routine, administrative or symbolic (statement, scheduled meeting, routine notice, commemoration, minor announcement)
2 = minor or limited (small protest, minor dispute, procurement or policy announcement, routine drill, low-level warning)
3 = notable (a real escalation or measurable impact: sanctions or tariffs, major exercise, arrests, localised violence with few casualties, significant disruption)
4 = serious (deaths or major harm, major attack, blockade, large displacement, major cyber disruption, rupture of relations)
5 = extreme (mass casualties, interstate war, invasion, use of WMD, nationwide collapse or crisis)
Out-of-scope / 'no relevant event' subtopics are 1. Catch-all subtopics ('other', 'unspecified') get the intensity of a typical item in their parent category.
Output JSON: rubric_note (<=25 words: what typical events look like and why that level), intensity (1-5)."""


async def main(conc=4):
    nodes = json.loads(G.TAXONOMY.read_text())["nodes"]
    subs = [k for k, v in nodes.items() if v["tier"] == "subtopic"]
    pool = await G.make_pool("g3", conc)
    sem = asyncio.Semaphore(conc * 2)

    async def one(sid):
        n = nodes[sid]; cat = nodes[n["parent"]]; top = nodes[cat["parent"]]; dom = nodes[top["parent"]]
        user = (f"Domain: {dom['name']}\nTopic: {top['name']}\nCategory: {cat['name']}\nSubtopic: {n['name']}" + ("  (catch-all)" if n.get("catch_all") else ""))
        out = []
        for s, t in ((0, 0.0), (1, 0.3), (2, 0.3)):
            async with sem:
                obj, err = await G.ask(pool, SYSTEM, user, Intensity, temperature=t, sample=s, tag="g3", max_tokens=400)
            if obj:
                out.append(obj)
        if not out:
            return sid, None
        vals = [o.intensity for o in out]
        return sid, {"name": n["name"], "category": cat["name"], "topic": top["name"], "domain": dom["name"], "catch_all": bool(n.get("catch_all")),
                     "intensity": int(statistics.median(vals)), "samples": vals, "spread": max(vals) - min(vals), "rubric_note": out[0].rubric_note}

    res = dict(await asyncio.gather(*[one(s) for s in subs]))
    missing = [k for k, v in res.items() if v is None]
    (G.STORE / "teacher_g3_intensity.json").write_text(json.dumps({k: v for k, v in res.items() if v}, indent=1))
    ints = [v["intensity"] for v in res.values() if v]
    import collections
    print("subtopics", len(subs), "rated", len(ints), "missing", missing, "dist", sorted(collections.Counter(ints).items()),
          "spread>1:", sum(1 for v in res.values() if v and v["spread"] > 1), flush=True)
    await pool.close()

asyncio.run(main(int(os.environ.get("TEACHER_CONC", "4"))))
