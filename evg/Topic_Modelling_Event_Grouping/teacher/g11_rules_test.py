"""G11: do the Claude-written extraction rules (scratchpad claude_rules.md, rule lines only) improve Gemma's p1x2 frames on dev?
Same prompt as the p1x2 relabel (pipeline actor_frame_system, samples T0 and T0.5) + 'ADDITIONAL RULES'. Scored only on dev items NOT used to write the rules (rules_cases.json).
python teacher/g11_rules_test.py [--conc 4]   -> store/teacher_g11_rules_dev.json; cache store/teacher_cache_g11.jsonl; no change to any labels."""
import os, sys, json, asyncio, pathlib, argparse
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent)); sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import pandas as pd
import _gemma as G
import g6_frames as G6
from eval import frame_score as FS
S = G.STORE
SCR = "/tmp/claude-1002/-home-sherya-Sharan/b0db33e0-a8c6-4c23-afb2-de08f6f34610/scratchpad/"


def rules_text():
    L = [l.strip() for l in open(SCR + "claude_rules.md") if l.strip() and not l.strip().startswith("Why:")]
    return "\n\nADDITIONAL RULES (apply them together with the rules above):\n" + "\n".join(L)


async def run(rows, conc):
    pool = await G.make_pool("g11", conc); sem = asyncio.Semaphore(conc * 2); system = G.prompts.actor_frame_system() + rules_text()
    async def call(r, t, s):
        async with sem:
            obj, e = await G.ask(pool, system, G6.user_msg(r), G.schemas.ActorFrame, temperature=t, sample=s, tag="g11", max_tokens=1500, retries=2)
        return None if obj is None else G6.to_votes(obj, "p1", r.text)
    async def one(r):
        v = await asyncio.gather(call(r, 0.0, 0), call(r, 0.5, 1))
        return r.item_uid, [x for x in v if x is not None]
    res = dict(await asyncio.gather(*[one(r) for r in rows.itertuples()])); await pool.close(); return res


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--conc", type=int, default=4); a = ap.parse_args()
    I = pd.read_parquet(S / "items.parquet").set_index("item_uid"); raw = json.load(open(S / "teacher_g6_qualify_raw.json"))
    R = pd.read_parquet(S / "refs_dev.parquet"); R = R[R.item_uid.notna() & R.opus_frame.notna() & R.item_uid.isin(raw)].reset_index(drop=True)
    X = I.loc[list(R.item_uid)].reset_index()
    for c in ("headline", "event_summary"):
        X[c] = X[c].fillna("")
    new = asyncio.run(run(X, a.conc))
    used = {c["item"] for c in json.load(open(SCR + "rules_cases.json"))}
    refs = {r.item_uid: FS._ref(r.opus_frame) for r in R.itertuples()}
    base = {u: G6.merge([[tuple(v) for v in s] for s in raw[u]["p1"][:2]], 1) for u in R.item_uid}
    rul = {u: G6.merge(v, 1) for u, v in new.items() if v}
    def score(frames, sel):
        us = [u for u in R.item_uid if sel(u)]
        ag = FS.aggregate([FS.score_pair({"date": None, **frames.get(u, {"initiators": [], "targets": []})}, refs[u]) for u in us])
        return {"n": len(us), "init_f1": ag["initiators"]["f1"], "init_P": ag["initiators"]["precision"], "init_R": ag["initiators"]["recall"], "targ_f1": ag["targets"]["f1"], "targ_P": ag["targets"]["precision"], "targ_R": ag["targets"]["recall"]}
    rep = {}
    for part, sel in (("unused_by_rules (fair test)", lambda u: u.rsplit("#", 1)[0] != "" and u not in used), ("all dev (contaminated)", lambda u: True), ("items used for the rules", lambda u: u in used)):
        rep[part] = {"baseline_p1x2": score(base, sel), "with_rules": score(rul, sel)}
        print(part, "\n  baseline:", rep[part]["baseline_p1x2"], "\n  rules   :", rep[part]["with_rules"], flush=True)
    (S / "teacher_g11_rules_dev.json").write_text(json.dumps(rep, indent=1))


if __name__ == "__main__":
    main()
