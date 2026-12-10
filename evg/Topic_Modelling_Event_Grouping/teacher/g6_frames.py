"""G6: relabel actor frames (initiators, targets, their locations; no date) with Gemma multi-vote, to train T3 on better labels than the single
pipeline frame in items.frame (Gemma vs Claude-opus on dev: target F1 0.53).
Variants:
  p1  = pipeline ACTOR_FRAME prompt, 5 samples (T 0 + 4x T 0.5), actor kept if in >= MIN_VOTES samples, role/location by majority
  p2  = enumerate-then-classify prompt (list every actor mention, then role initiator/target/other), 3 samples, same voting
  p12 = vote pool of p1 + p2 samples (8)
  p1x2_union = first 2 p1 samples (T0 + T0.5), union of actors -- chosen for the full relabel (dev: init 0.747, target 0.598 vs old 0.762 / 0.526)
python teacher/g6_frames.py qualify            # dev items only -> scores every variant vs opus (store/teacher_g6_qualify.json)
python teacher/g6_frames.py label p2 [--limit N]  # train items -> store/teacher_g6_frames.parquet (item_uid, frame JSON, votes)
Only names written verbatim in the item are kept (grounding); a location not written in the item becomes null."""
import os, sys, json, asyncio, collections, pathlib, argparse
from typing import Optional, Literal
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import pandas as pd
from pydantic import BaseModel, ConfigDict
import _gemma as G
from eval import frame_score as FS

P2_SYSTEM = """You extract WHO DID WHAT TO WHOM in ONE news item. Use only what is written in the item; never use outside knowledge.
The MAIN EVENT line at the top tells you which action matters. Work in two passes:
PASS 1 - list every actor mentioned in the item that takes part in the MAIN EVENT: people (with their title as written), organisations, governments, forces, groups, countries acting as a party, and collective actors (protesters, residents, victims, suspects). Copy each name EXACTLY as written in the item (a verbatim substring; keep titles that are written next to the name, e.g. "Foreign Minister Khalilur Rahman").
PASS 2 - give each listed actor ONE role:
- initiator: performs, orders, announces, claims or speaks about the main action. For a statement the speaker/issuer is the initiator. In passive voice ("X was arrested by police") the agent (police) is the initiator.
- target: the main action is directed at it or directly affects it: the attacked, arrested, sanctioned, sued, accused, criticised, threatened, addressed, invited, supported or helped party; the country or group a policy, deal or measure is aimed at; the victims. In a meeting, agreement or talks between two parties, the party that initiated/hosted is the initiator and the counterpart is the target. Most items have at least one target: look for it before deciding there is none.
- other: mentioned but not part of the main action (background, commentators not driving the event, earlier events).
location = where that actor is from or based, ONLY if written in the item (a country, city or region; a demonym like "Iranian" means Iran). Otherwise null.
Never give the same actor two roles. Prefer the most specific named form ("US President Donald Trump" rather than "the US") but always as written.
Output JSON: reasoning (<=40 words), actors ([{name, role, location}])."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class P2Actor(_Strict):
    name: str
    role: Literal["initiator", "target", "other"]
    location: Optional[str]


class P2Frame(_Strict):
    reasoning: str
    actors: list[P2Actor]


def user_msg(row):
    main = f"MAIN EVENT of this item (defines who is initiator and target): {row.headline} - {row.event_summary}\n\n" if (row.headline or row.event_summary) else ""
    return main + "NEWS ITEM:\n" + row.text[:8000]


def to_votes(obj, kind, text):
    """-> [(name, role, location)] grounded in the text"""
    nt = FS.norm(text); out = []
    if kind == "p1":
        acts = [(a.name, "initiator", a.location) for a in obj.initiators] + [(a.name, "target", a.location) for a in obj.targets]
    else:
        acts = [(a.name, a.role, a.location) for a in obj.actors if a.role != "other"]
    for n, r, l in acts:
        if not n.strip() or FS.norm(n) not in nt:
            continue
        loc = l if (l and not FS.empty(l) and (FS.norm(l) in nt or G.validators.location_supported(l, text)[0])) else None
        out.append((n.strip(), r, loc))
    return out


def merge(samples, min_votes):
    """samples: list of vote lists -> frame {initiators, targets} by clustering names with same_text"""
    clusters = []                                    # [{names: Counter, roles: Counter, locs: Counter, n: samples supporting}]
    for k, votes in enumerate(samples):
        for n, r, l in votes:
            c = next((c for c in clusters if any(FS.same_text(n, m) for m in c["names"])), None)
            if c is None:
                c = {"names": collections.Counter(), "roles": collections.Counter(), "locs": collections.Counter(), "samples": set()}; clusters.append(c)
            c["names"][n] += 1; c["roles"][r] += 1; c["samples"].add(k)
            if l:
                c["locs"][l] += 1
    fr = {"initiators": [], "targets": [], "date": None}
    for c in clusters:
        nv = len(c["samples"])
        if nv < min_votes:
            continue
        role = c["roles"].most_common(1)[0][0]
        loc = c["locs"].most_common(1)[0][0] if c["locs"] and c["locs"].most_common(1)[0][1] * 2 >= nv else None
        fr[role + "s"].append({"name": c["names"].most_common(1)[0][0], "location": loc, "votes": nv})
    return fr


async def collect(rows, kinds, conc, n_samples=None):
    pool = await G.make_pool("g6", conc)
    sem = asyncio.Semaphore(conc * 2)
    p1_sys = G.prompts.actor_frame_system()
    SAMP = {"p1": [(0.0, 0), (0.5, 1), (0.5, 2), (0.5, 3), (0.5, 4)], "p2": [(0.0, 0), (0.5, 1), (0.5, 2)]}
    if n_samples:
        SAMP = {k: v[:n_samples.get(k, len(v))] for k, v in SAMP.items()}

    async def call(row, kind, t, s):
        system, cls = (p1_sys, G.schemas.ActorFrame) if kind == "p1" else (P2_SYSTEM, P2Frame)
        async with sem:
            obj, e = await G.ask(pool, system, user_msg(row), cls, temperature=t, sample=s, tag=f"g6{kind}", max_tokens=1500, retries=2)
        return None if obj is None else to_votes(obj, kind, row.text)

    async def one(row):
        res = {}
        for kind in kinds:
            res[kind] = [v for v in await asyncio.gather(*[call(row, kind, t, s) for t, s in SAMP[kind]]) if v is not None]
        return row.item_uid, res

    out, done = {}, 0
    tasks = [one(r) for r in rows.itertuples()]
    for fut in asyncio.as_completed(tasks):
        u, res = await fut; out[u] = res; done += 1
        if done % 50 == 0:
            print("done", done, "/", len(tasks), flush=True)
    await pool.close()
    return out


def variants(res):
    p1, p2 = res.get("p1", []), res.get("p2", [])
    v = {}
    if p1:
        v["p1_maj3of5"] = merge(p1, 3); v["p1_2of5"] = merge(p1, 2); v["p1_T0"] = merge(p1[:1], 1); v["p1x2_union"] = merge(p1[:2], 1)
    if p2:
        v["p2_2of3"] = merge(p2, 2); v["p2_1of3"] = merge(p2, 1); v["p2_T0"] = merge(p2[:1], 1)
    if p1 and p2:
        v["p12_4of8"] = merge(p1 + p2, 4); v["p12_3of8"] = merge(p1 + p2, 3)
    return v


def qualify(conc):
    I = pd.read_parquet(G.STORE / "items.parquet")
    R = pd.read_parquet(G.STORE / "refs_dev.parquet"); R = R[R.item_uid.notna() & R.opus_frame.notna()]
    D = I[I.item_uid.isin(R.item_uid)].reset_index(drop=True)
    for c in ("headline", "event_summary"):
        D[c] = D[c].fillna("")
    raw = asyncio.run(collect(D, ["p1", "p2"], conc))
    preds = collections.defaultdict(dict)
    for u, res in raw.items():
        for name, fr in variants(res).items():
            preds[name][u] = fr
    old = {r.item_uid: {**json.loads(r.frame), "date": None} for r in D.itertuples()}
    rep = {"gemma_old_single": FS.score_dev(old)}
    for name, p in preds.items():
        rep[name] = FS.score_dev(p)
    keep = ("initiators", "targets", "initiators_location", "targets_location")
    for name, m in rep.items():
        print(f"{name:18s}", " | ".join(f"{k} {m[k].get('f1', m[k].get('recall_on_matched'))}" + (f"/P{m[k].get('precision_on_matched')}" if 'location' in k else f" (P {m[k]['precision']} R {m[k]['recall']})") for k in keep))
    (G.STORE / "teacher_g6_qualify.json").write_text(json.dumps(rep, indent=1))
    pathlib.Path(G.STORE / "teacher_g6_qualify_raw.json").write_text(json.dumps(raw))


def label(variant, conc, limit):
    kinds = {"p1": ["p1"], "p1x2": ["p1"], "p2": ["p2"], "p12": ["p1", "p2"]}[variant.split("_")[0]]
    I = pd.read_parquet(G.STORE / "items.parquet"); T = I[(I.role == "train")].reset_index(drop=True)
    for c in ("headline", "event_summary"):
        T[c] = T[c].fillna("")
    if limit:
        T = T.head(limit)
    ns = {"p1": 2} if variant == "p1x2_union" else None             # chosen on dev: 2 calls/item, ~= 8-call quality
    raw = asyncio.run(collect(T, kinds, conc, ns))
    rows = []
    for u, res in raw.items():
        v = variants(res)
        if variant in v:
            rows.append({"item_uid": u, "frame": json.dumps(v[variant]), "n_samples": sum(len(x) for x in res.values())})
    df = pd.DataFrame(rows); df.to_parquet(G.STORE / "teacher_g6_frames.parquet", index=False)
    print("G6 labelled", len(df), "of", len(T), "variant", variant, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("mode"); ap.add_argument("variant", nargs="?", default="p2_2of3")
    ap.add_argument("--limit", type=int, default=0); ap.add_argument("--conc", type=int, default=int(os.environ.get("TEACHER_CONC", "8")))
    a = ap.parse_args()
    qualify(a.conc) if a.mode == "qualify" else label(a.variant, a.conc, a.limit)
