"""G9: targeted verification of UNCERTAIN actors (seen in only 1 of the 2 p1x2 samples) with binary evidence questions (chain-of-verification).
Per uncertain actor one Gemma call: quote the sentence, then answer performed? / affected?  Role is kept only if its question is answered yes; a role contradicted
by the verifier is dropped. Confident actors (both samples) are never touched.
python teacher/g9_verify.py dev            -> scores on the 81 dev items: union vs strict(2of2) vs verified, tune/check split (store/teacher_g9_dev.json)
python teacher/g9_verify.py label [--limit N] -> train items; reads store/teacher_g6_frames.parquet, writes store/teacher_g9_frames.parquet (same format, votes: 2 = confident or verified, 1 = unverified)
Gemma <=4 concurrent here; every call goes through _gemma.ask (pauses on gemma_pressure); cache store/teacher_cache_g9.jsonl."""
import os, sys, json, asyncio, hashlib, pathlib, argparse, collections
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent)); sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import pandas as pd
from pydantic import BaseModel, ConfigDict
import _gemma as G
import g6_frames as G6
from eval import frame_score as FS

STORE = G.STORE


class V(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence: str
    performed: bool
    affected: bool


SYS = """You verify ONE actor's role in the MAIN EVENT of a news item. Use only what is written in the item.
First quote (<=30 words) the sentence of the item that mentions the actor in relation to the main event. Then answer two yes/no questions:
- performed: did this actor perform, order, announce, claim, speak or decide the main event (for a statement: is it the speaker/issuer)?
- affected: is the main event directed AT this actor, or does it directly affect this actor (attacked, arrested, sanctioned, criticised, threatened, addressed, supported, helped, a victim, the counterpart of a meeting or deal)?
An actor that is merely mentioned (background, earlier event, commentator on someone else's action) is neither: answer false to both.
Output JSON: evidence, performed, affected."""


def user(row, name):
    return f"MAIN EVENT: {row.headline} - {row.event_summary}\n\nACTOR TO CHECK: {name}\n\nNEWS ITEM:\n{row.text[:6000]}"


def uncertain(fr):
    return [(role, a) for role in ("initiators", "targets") for a in fr.get(role, []) if int(a.get("votes", 2)) < 2]


async def verify_all(rows, frames, conc):
    pool = await G.make_pool("g9", conc); sem = asyncio.Semaphore(conc * 2); by = {r.item_uid: r for r in rows.itertuples()}
    jobs = [(u, role, a["name"]) for u, fr in frames.items() for role, a in uncertain(fr)]

    async def one(j):
        u, role, name = j
        async with sem:
            obj, e = await G.ask(pool, SYS, user(by[u], name), V, temperature=0.0, tag="g9", max_tokens=400)
        return j, (None if obj is None else (bool(obj.performed), bool(obj.affected)))
    res = dict(await asyncio.gather(*[one(j) for j in jobs])); await pool.close()
    return res


def apply(frames, res, mode="verified"):
    """mode: verified = keep a 1-vote actor if its proposed role is confirmed, else drop;  strict = drop every 1-vote actor;  union = keep all"""
    out = {}
    for u, fr in frames.items():
        n = {"initiators": [], "targets": [], "date": fr.get("date")}
        for role in ("initiators", "targets"):
            for a in fr.get(role, []):
                if int(a.get("votes", 2)) >= 2 or mode == "union":
                    n[role].append(a); continue
                if mode == "strict":
                    continue
                v = res.get((u, role, a["name"]))
                ok = v is not None and ((v[0] and role == "initiators") or (v[1] and role == "targets"))
                if ok:
                    n[role].append({**a, "votes": 2, "verified": True})
        out[u] = n
    return out


def split_of(uid):
    return "tune" if int(hashlib.md5(uid.encode()).hexdigest(), 16) % 2 == 0 else "check"


def dev(conc):
    I = pd.read_parquet(STORE / "items.parquet"); raw = json.load(open(STORE / "teacher_g6_qualify_raw.json"))
    D = I[I.item_uid.isin(raw)].reset_index(drop=True)
    for c in ("headline", "event_summary"):
        D[c] = D[c].fillna("")
    frames = {u: G6.merge([[tuple(v) for v in s] for s in r["p1"][:2]], 1) for u, r in raw.items()}
    res = asyncio.run(verify_all(D, frames, conc))
    n_unc = sum(len(uncertain(f)) for f in frames.values()); print("uncertain actors", n_unc, "of", sum(len(f["initiators"]) + len(f["targets"]) for f in frames.values()), flush=True)
    rep = {}
    for name, mode in (("union", "union"), ("strict_2of2", "strict"), ("verified", "verified")):
        p = apply(frames, res, mode)
        for part, sel in (("all", lambda u: True), ("tune", lambda u: split_of(u) == "tune"), ("check", lambda u: split_of(u) == "check")):
            m = FS.score_dev({u: f for u, f in p.items() if sel(u)}); rep[f"{name}/{part}"] = m
            print(f"{name:12s} {part:5s} init F1 {m['initiators']['f1']} (P {m['initiators']['precision']} R {m['initiators']['recall']}) | target F1 {m['targets']['f1']} (P {m['targets']['precision']} R {m['targets']['recall']})", flush=True)
    (STORE / "teacher_g9_dev.json").write_text(json.dumps(rep, indent=1))


def label(conc, limit):
    I = pd.read_parquet(STORE / "items.parquet"); G6f = pd.read_parquet(STORE / "teacher_g6_frames.parquet")
    T = I[I.item_uid.isin(G6f.item_uid)].reset_index(drop=True)
    for c in ("headline", "event_summary"):
        T[c] = T[c].fillna("")
    if limit:
        T = T.head(limit)
    frames = {r.item_uid: json.loads(r.frame) for r in G6f.itertuples() if r.item_uid in set(T.item_uid)}
    res = asyncio.run(verify_all(T, frames, conc)); p = apply(frames, res, "verified")
    pd.DataFrame([{"item_uid": u, "frame": json.dumps(f)} for u, f in p.items()]).to_parquet(STORE / "teacher_g9_frames.parquet", index=False)
    print("G9 labelled", len(p), "| verified calls", len(res), "| confirmed", sum(1 for v in res.values() if v and (v[0] or v[1])), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("mode"); ap.add_argument("--limit", type=int, default=0); ap.add_argument("--conc", type=int, default=4); a = ap.parse_args()
    dev(a.conc) if a.mode == "dev" else label(a.conc, a.limit)
