"""G7: Gemma as a high-accuracy actor annotator / validator (initiators, targets, their locations) -> high-precision T3 training labels.
Harness (no human gold available; tuned against the Claude-opus dev frames, split tune/check to avoid overfitting):
  Stage 1  high-recall candidate pool, no Gemma calls: GLiNER v1 spans (thr 0.1) + p1x2 Gemma votes (g6 cache) + old items.frame actors
  Stage 2  role adjudication over the numbered candidates (constrained choice) with guideline + retrieved few-shot (BGE-M3 kNN), 2 samples
  Stage 3  targeted chain-of-verification for contested candidates only: per-actor yes/no 'performed' / 'affected' with quoted evidence
  Stage 4  confidence: agreement of samples / verifier / GLiNER / p1 votes -> confident actors (training positives) vs uncertain (masked)
Modes:
  python teacher/g7_annotator.py spans --set dev|train [--cpu]      # cache GLiNER candidate spans (store/teacher_g7_spans_<set>.jsonl)
  python teacher/g7_annotator.py eval --split tune|check|all --guide v2   # score vs opus; report -> store/teacher_g7_eval_<split>_<guide>.json
  python teacher/g7_annotator.py label --guide v2 [--limit N]        # train items -> store/teacher_g7_frames.parquet
Gemma: <=12 concurrent (agreed split), every call through _gemma.ask (pauses on gemma_pressure); cache store/teacher_cache_g7.jsonl."""
import os, sys, json, asyncio, collections, pathlib, argparse, hashlib, re
from typing import Literal
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from pydantic import BaseModel, ConfigDict
import _gemma as G
from eval import frame_score as FS
from ext.link_data import first_mention, sentence_bounds

STORE = G.STORE
MAX_CAND = 16

# ------------------------------------------------------------------ guideline versions (error-driven; see store/teacher_g7_versions.json)
BASE_RULES = """You decide WHO DID WHAT TO WHOM in the MAIN EVENT of ONE news item. Use only what is written in the item; never use outside knowledge.
The MAIN EVENT line at the top of the input tells you which action matters. First write the main event in one sentence and its trigger verb.
You get a numbered list of CANDIDATE actors found in the item. Give EVERY candidate exactly one role:
- initiator: performs, orders, announces, claims or speaks the MAIN EVENT.
- target: the MAIN EVENT is directed at it or directly affects it.
- other: a real actor mentioned in the item but not part of the main event (background, earlier events, bystanders, commentators about someone else's action).
- not_actor: not a party at all (an object, place used only as a place, abstract thing, number, event name, duplicate fragment of another candidate).
If an important initiator or target of the main event is missing from the list, add it under `missing` with its name copied EXACTLY as written in the item.
One actor never has two roles. Usually there is 1 initiator (at most 3) and 0-3 targets."""

HARD_CASES_V2 = """
HARD CASES (follow these rules exactly):
1. Statements, claims, warnings, reports, criticism: the speaker or issuing body is the initiator. The target is the party criticised, accused, warned, addressed, praised, threatened or demanded of. Analysts or experts quoted about someone else's action are `other` unless their statement IS the main event.
2. Meetings, calls, visits, talks: the party that visits, calls, hosts or leads the talks (the grammatical subject of the main event sentence) is the initiator; the counterpart is the target.
3. Agreements, deals, cooperation, aid, support: the giving/proposing/signing subject is the initiator; the partner or recipient is the target.
4. Policies, laws, sanctions, tariffs, bans, orders: the issuer is the initiator; the country, group, company, sector or people it is aimed at are targets.
5. Courts and legal action: petitioner, plaintiff, prosecutor or investigating agency = initiator; defendant, respondent, accused or the investigated party = target. When the main event is a ruling, the court is the initiator and the party ruled for or against is the target.
6. Arrests, raids, police or military operations: the agency/force is the initiator; the arrested, raided or attacked party is the target.
7. Attacks: the attacker is the initiator (if unknown, no initiator); the attacked party, victims or damaged party are targets.
8. Passive voice ("X was arrested by police"): the agent (police) is the initiator, X is the target.
9. Person vs organisation: when a named official acts for an organisation, choose the candidate that is the subject of the main event sentence (usually the person with title); mark the other one `other` unless it acts separately.
10. Country vs capital vs government: pick only one candidate for the same party - the form used in the main event sentence.
11. Things and abstractions ("economic cooperation", "global shipping market", "the war", "talks") are `not_actor`. A thing that stands for a party IS allowed as target when the action hits it directly (e.g. "Russian drone flights" criticised, "a vessel" attacked).
12. Fragments and duplicates: if two candidates are the same party, keep the more complete one and mark the fragment `not_actor`."""

GUIDES = {"v1": BASE_RULES, "v2": BASE_RULES + HARD_CASES_V2}

VERIFY_SYSTEM = """You check the roles of actors in the MAIN EVENT of ONE news item. Use only the item text.
For each listed actor answer two yes/no questions:
- performed: did this actor perform, order, announce, claim or speak the MAIN EVENT (in passive voice the agent performed it)?
- affected: is the MAIN EVENT directed at this actor or does it directly affect it (attacked, arrested, sanctioned, criticised, accused, addressed, met, visited, aided, ruled against, targeted by a policy)?
An actor only mentioned as background, or commenting on someone else's action, gets false for both.
Give the shortest quote from the item that supports your answer."""


class _S(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Decision(_S):
    cand_id: str
    role: Literal["initiator", "target", "other", "not_actor"]
    evidence: str


class Missing(_S):
    name: str
    role: Literal["initiator", "target"]


class RoleOut(_S):
    main_event: str
    trigger: str
    decisions: list[Decision]
    missing: list[Missing]


class Check(_S):
    cand_id: str
    performed: bool
    affected: bool
    evidence: str


class VerifyOut(_S):
    checks: list[Check]


# ------------------------------------------------------------------ data
def load():
    I = pd.read_parquet(STORE / "items.parquet")
    for c in ("headline", "event_summary"):
        I[c] = I[c].fillna("")
    I["row"] = np.arange(len(I))
    return I


def split_of(uid):
    return "tune" if int(hashlib.md5(uid.encode()).hexdigest(), 16) % 2 == 0 else "check"


def refs():
    R = pd.read_parquet(STORE / "refs_dev.parquet"); R = R[R.item_uid.notna() & R.opus_frame.notna()]
    return {r.item_uid: (FS._ref(r.opus_frame), FS._ref(r.sonnet_frame) if r.sonnet_frame else {"initiators": [], "targets": []}) for r in R.itertuples()}


def load_spans(name):
    p = STORE / f"teacher_g7_spans_{name}.jsonl"
    return {d["item_uid"]: d for d in map(json.loads, open(p))} if p.exists() else {}


def compute_spans(I, name, cpu):
    from ext.predict import FrameExtractor
    fx = FrameExtractor(device="cpu" if cpu else "cuda", use_linker=False, use_role=False)
    have = load_spans(name)
    todo = I[~I.item_uid.isin(have)]
    with open(STORE / f"teacher_g7_spans_{name}.jsonl", "a") as f:
        for i in range(0, len(todo), 32):
            b = todo.iloc[i:i + 32]
            raw = fx.raw_spans(list(b.text), list(b.headline), list(b.event_summary), batch_size=2 if cpu else 8)
            for u, r in zip(b.item_uid, raw):
                sp = [{k: s[k] for k in ("start", "end", "text", "label", "score")} for s in r["spans"] if s["label"] in ("initiator", "target") and s["start"] >= r["start"]]
                f.write(json.dumps({"item_uid": u, "start": r["start"], "spans": [{**s, "start": s["start"] - r["start"], "end": s["end"] - r["start"]} for s in sp]}) + "\n")
            print("spans", min(i + 32, len(todo)), "/", len(todo), flush=True)


# ------------------------------------------------------------------ stage 1: candidates
def p1_votes(raw_g6, uid):
    """p1x2 samples from the g6 cache (list of vote lists [(name, role, loc)])"""
    return (raw_g6.get(uid) or {}).get("p1", [])[:2]


def candidates(row, spans, p1, old_frame):
    """-> list of {id, name, sources, gl_role, gl_score, p1_role, loc, sent}"""
    body = row.text; nb = FS.norm(body)
    pool = []

    def add(name, src, role=None, score=None, loc=None):
        if not name or FS.empty(name) or FS.norm(name) not in nb:
            return
        c = next((c for c in pool if FS.same_text(c["name"], name) and (len(FS.norm(c["name"])) >= 4 or FS.norm(c["name"]) == FS.norm(name))), None)
        if c is None:
            c = {"name": name, "sources": set(), "gl": {}, "p1": collections.Counter(), "old": None, "locs": collections.Counter(), "names": collections.Counter()}
            pool.append(c)
        c["sources"].add(src); c["names"][name] += 1
        if src == "gliner":
            c["gl"][role] = max(score, c["gl"].get(role, 0))
        elif src == "p1":
            c["p1"][role] += 1
            if loc:
                c["locs"][loc] += 1
        elif src == "old":
            c["old"] = role
    for votes in p1:
        for n, r, l in votes:
            add(n, "p1", r, loc=l)
    for role in ("initiators", "targets"):
        for a in old_frame.get(role) or []:
            add(a["name"], "old", role[:-1], loc=a.get("location"))
    for s in sorted(spans, key=lambda s: -s["score"]):
        add(s["text"], "gliner", s["label"], s["score"])
    for c in pool:                                                  # representative name: Gemma form if any, else most frequent
        c["name"] = c["names"].most_common(1)[0][0]
        c["gl_role"], c["gl_score"] = (max(c["gl"].items(), key=lambda kv: kv[1]) if c["gl"] else (None, 0.0))
        c["p1_role"] = c["p1"].most_common(1)[0][0] if c["p1"] else None
        c["loc"] = c["locs"].most_common(1)[0][0] if c["locs"] else None
        m = first_mention(body, c["name"])
        c["sent"] = body[slice(*sentence_bounds(body, *m))].strip()[:300] if m else ""
        c["prio"] = len(c["sources"]) + c["gl_score"] + (1 if c["p1"] else 0)
    pool.sort(key=lambda c: -c["prio"])
    pool = pool[:MAX_CAND]
    for i, c in enumerate(pool, 1):
        c["id"] = f"C{i}"
    return pool


def cand_block(cands):
    return "\n".join(f"[{c['id']}] {c['name']}  -- \"{c['sent'][:220]}\"" for c in cands)


def user_msg(row, cands, examples=""):
    main = f"MAIN EVENT of this item: {row.headline} - {row.event_summary}\n\n" if (row.headline or row.event_summary) else ""
    return (examples + main + "NEWS ITEM:\n" + row.text[:7000] + "\n\nCANDIDATES:\n" + cand_block(cands)
            + "\n\nReturn JSON: main_event, trigger, decisions (one per candidate id, evidence = shortest quote, max 15 words), missing.")


# ------------------------------------------------------------------ retrieved few-shot (BGE-M3 kNN over the solved pool)
class FewShot:
    def __init__(self, I, pool_uids, cand_of, ref_of, k=4):
        self.I = I.set_index("item_uid"); self.k = k
        self.pool = [u for u in pool_uids if u in cand_of and u in ref_of]
        E = np.load(STORE / "emb_items.npy").astype(np.float32)
        self.E = E / np.linalg.norm(E, axis=1, keepdims=True)
        self.prow = np.array([self.I.loc[u, "row"] for u in self.pool]) if self.pool else np.array([], int)
        self.cand_of, self.ref_of = cand_of, ref_of

    def block(self, uid):
        if not len(self.prow):
            return ""
        q = self.E[self.I.loc[uid, "row"]]
        sims = self.E[self.prow] @ q
        order = [self.pool[i] for i in np.argsort(-sims) if self.pool[i] != uid][: self.k]
        out = []
        for u in order:
            r = self.I.loc[u]; ref = self.ref_of[u][0]; cands = self.cand_of[u]
            dec, used = [], set()
            for c in cands:
                role = next((rl[:-1] for rl in ("initiators", "targets") for a in ref[rl] if FS.same_text(c["name"], a["name"])), None)
                if role:
                    used.add(FS.norm(next(a["name"] for rl in ("initiators", "targets") for a in ref[rl] if FS.same_text(c["name"], a["name"]))))
                dec.append({"cand_id": c["id"], "role": role or "other"})
            miss = [{"name": a["name"], "role": rl[:-1]} for rl in ("initiators", "targets") for a in ref[rl]
                    if FS.norm(a["name"]) not in used and not any(FS.same_text(c["name"], a["name"]) for c in cands)]
            out.append(f"SOLVED EXAMPLE\nMAIN EVENT: {r.headline} - {r.event_summary}\nITEM (excerpt): {r.text[:1200]}\nCANDIDATES:\n{cand_block(cands)}\n"
                       f"CORRECT ROLES: {json.dumps({'decisions': dec, 'missing': miss})}\n")
        return "\n".join(out) + "\nNOW SOLVE THIS ITEM.\n\n"


# ------------------------------------------------------------------ stages 2-4
W = {**{"s2": 1.0, "p1": 0.75, "gl": 1.0, "old": 0.5, "ver": 1.5}, **json.loads(os.environ.get("G7_W", "{}"))}        # signal weights (tuned on the tune split only)
ACT_BIAS = float(os.environ.get("G7_BIAS", "0.5"))                                                              # recall-leaning: opus lists generously, so a tie favours the actor role


def decide(cands, s2, ver):
    """weighted vote over every signal (Gemma role samples, p1x2 Gemma votes, GLiNER role, old frame, verifier) -> confident actors / uncertain list / log.
    No single signal can drop an actor: Gemma's role step saying 'other' only wins if the other signals do not outweigh it."""
    by = {c["id"]: c for c in cands}
    s2v = collections.defaultdict(list)
    for out in s2:
        for d in out.decisions:
            if d.cand_id in by:
                s2v[d.cand_id].append("other" if d.role == "not_actor" else d.role)
    vmap = {c.cand_id: c for c in (ver.checks if ver else [])}
    frame = {"initiators": [], "targets": [], "date": None}; unc, log = [], []
    for c in cands:
        sc = collections.Counter()
        for r in s2v.get(c["id"], []):
            sc[r] += W["s2"]
        for r, n in c["p1"].items():
            sc[r] += W["p1"] * n
        if c["gl_role"] and c["gl_score"] >= 0.3:
            sc[c["gl_role"]] += W["gl"] * min(1.0, c["gl_score"] + 0.3)
        if c["old"]:
            sc[c["old"]] += W["old"]
        k = vmap.get(c["id"])
        if k:
            vr = "initiator" if k.performed and not k.affected else "target" if k.affected and not k.performed else "other" if not (k.performed or k.affected) else None
            if vr:
                sc[vr] += W["ver"]
        sc["initiator"] += 0; sc["target"] += 0
        actor_role = "initiator" if sc["initiator"] >= sc["target"] else "target"
        a_w, o_w = sc[actor_role], sc["other"]
        role = actor_role if a_w + ACT_BIAS >= o_w else "other"
        total = sum(sc.values()) or 1.0
        win = sc[role] if role != "other" else o_w
        runner = max([v for r, v in sc.items() if r != role] or [0.0])
        conf = "high" if (win - runner) / total >= 0.3 and win >= 1.5 else "uncertain"
        log.append({"id": c["id"], "name": c["name"], "votes": s2v.get(c["id"], []), "gl": c["gl_role"], "p1": c["p1_role"], "role": role, "conf": conf,
                    "score": {r: round(v, 2) for r, v in sc.items()}})
        if role in ("initiator", "target"):
            (frame[role + "s"] if conf == "high" else unc).append({"name": c["name"], "location": c["loc"], "role": role, "conf": conf})
    mv = collections.defaultdict(list)
    for out in s2:
        for m in out.missing:
            mv[FS.norm(m.name)].append((m.name, m.role))
    for k_, ms in mv.items():
        role = collections.Counter(r for _, r in ms).most_common(1)[0]
        ent = {"name": ms[0][0], "location": None, "role": role[0], "conf": "high" if role[1] >= 2 else "uncertain"}
        (frame[role[0] + "s"] if ent["conf"] == "high" else unc).append(ent)
    frame["targets"] = [a for a in frame["targets"] if not any(FS.same_text(a["name"], b["name"]) for b in frame["initiators"])]
    return frame, unc, log


def contested(cands, s2):
    """candidates whose signals disagree about actor-vs-other or initiator-vs-target (these get the verification call)"""
    by = collections.defaultdict(list)
    for out in s2:
        for d in out.decisions:
            by[d.cand_id].append("other" if d.role == "not_actor" else d.role)
    out = []
    for c in cands:
        sig = set(by.get(c["id"], []))
        if c["gl_role"] and c["gl_score"] >= 0.3:
            sig.add(c["gl_role"])
        sig |= set(c["p1"])
        if len(sig) > 1:
            out.append(c)
    return out[:8]


async def annotate(rows, cand_of, fewshot, guide, conc):
    pool = await G.make_pool("g7", conc)
    sem = asyncio.Semaphore(conc)
    system = GUIDES[guide]

    async def call(system_, user, cls, t, s, tag):
        async with sem:
            obj, e = await G.ask(pool, system_, user, cls, temperature=t, sample=s, tag=tag, max_tokens=2500, retries=2)
        return obj

    async def one(row):
        cands = cand_of[row.item_uid]
        if not cands:
            return row.item_uid, ({"initiators": [], "targets": [], "date": None}, [], [], 0)
        user = user_msg(row, cands, fewshot.block(row.item_uid) if fewshot else "")
        s2 = [o for o in await asyncio.gather(call(system, user, RoleOut, 0.0, 0, f"g7s2{guide}"), call(system, user, RoleOut, 0.5, 1, f"g7s2{guide}")) if o]
        ncalls = 2
        ver = None
        cont = contested(cands, s2)
        if cont:
            main = s2[0].main_event if s2 else f"{row.headline} - {row.event_summary}"
            vu = (f"MAIN EVENT: {main}\n\nNEWS ITEM:\n{row.text[:7000]}\n\nACTORS TO CHECK:\n" + "\n".join(f"[{c['id']}] {c['name']}" for c in cont)
                  + "\n\nReturn JSON: checks (one per actor id).")
            ver = await call(VERIFY_SYSTEM, vu, VerifyOut, 0.0, 0, "g7ver"); ncalls += 1
        fr, unc, log = decide(cands, s2, ver)
        return row.item_uid, (fr, unc, log, ncalls)

    res, done = {}, 0
    for fut in asyncio.as_completed([one(r) for r in rows.itertuples()]):
        u, v = await fut; res[u] = v; done += 1
        if done % 25 == 0:
            print("annotated", done, "/", len(rows), flush=True)
    await pool.close()
    return res


def build_cands(rows, spans, raw_g6):
    out = {}
    for r in rows.itertuples():
        old = json.loads(r.frame) if isinstance(r.frame, str) else {}
        out[r.item_uid] = candidates(r, (spans.get(r.item_uid) or {}).get("spans", []), p1_votes(raw_g6, r.item_uid), old)
    return out


def g6_raw(rows, conc):
    """p1x2 votes for these rows via the g6 cache (computed only if missing)"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("g6_frames", pathlib.Path(__file__).parent / "g6_frames.py")
    g6m = importlib.util.module_from_spec(spec); spec.loader.exec_module(g6m)          # its CLI is guarded by __main__
    g6 = {"collect": g6m.collect}
    return asyncio.run(g6["collect"](rows, ["p1"], conc, {"p1": 2}))



# ------------------------------------------------------------------ free-generation variant: p1 frame prompt + hard-case rules + retrieved solved examples (2 samples, union)
class FSGen:
    """retrieved solved examples rendered in the pipeline's own ActorFrame JSON (so the output format is unchanged)"""
    def __init__(self, I, pool_uids, ref_of, k=4):
        self.I = I.set_index("item_uid"); self.k = k; self.ref_of = ref_of
        self.pool = [u for u in pool_uids if u in ref_of]
        E = np.load(STORE / "emb_items.npy").astype(np.float32); self.E = E / np.linalg.norm(E, axis=1, keepdims=True)
        self.prow = np.array([self.I.loc[u, "row"] for u in self.pool])

    def block(self, uid):
        q = self.E[self.I.loc[uid, "row"]]; sims = self.E[self.prow] @ q
        out = []
        for u in [self.pool[i] for i in np.argsort(-sims) if self.pool[i] != uid][: self.k]:
            r = self.I.loc[u]; ref = self.ref_of[u][0]
            fr = {"initiators": [{"name": a["name"], "location": a.get("location")} for a in ref["initiators"]],
                  "targets": [{"name": a["name"], "location": a.get("location")} for a in ref["targets"]]}
            out.append(f"SOLVED EXAMPLE\nMAIN EVENT: {r.headline} - {r.event_summary}\nITEM (excerpt): {r.text[:1100]}\nCORRECT FRAME: {json.dumps(fr)}\n")
        return "\n".join(out) + "\nNOW SOLVE THIS ITEM.\n\n"


async def annotate_free(rows, fewshot, conc, hard=True, n=2):
    import importlib.util
    spec = importlib.util.spec_from_file_location("g6_frames", pathlib.Path(__file__).parent / "g6_frames.py")
    g6 = importlib.util.module_from_spec(spec); spec.loader.exec_module(g6)
    pool = await G.make_pool("g7", conc); sem = asyncio.Semaphore(conc)
    system = G.prompts.actor_frame_system() + (("\n\n" + HARD_CASES_V2) if hard else "")

    async def one(row):
        ex = fewshot.block(row.item_uid) if fewshot else ""
        user = ex + g6.user_msg(row)

        async def call(t, smp):
            async with sem:
                obj, e = await G.ask(pool, system, user, G.schemas.ActorFrame, temperature=t, sample=smp, tag="g7free", max_tokens=1500, retries=2)
            return None if obj is None else g6.to_votes(obj, "p1", row.text)
        votes = [v for v in await asyncio.gather(*[call(t, smp) for t, smp in [(0.0, 0), (0.5, 1), (0.5, 2)][:n]]) if v is not None]
        return row.item_uid, (g6.merge(votes, 1), votes)

    res = dict([await f for f in asyncio.as_completed([one(r) for r in rows.itertuples()])])
    await pool.close()
    return res

# ------------------------------------------------------------------ scoring
def score(res, ref_of, uids):
    preds = {u: res[u][0] for u in uids if u in res}
    full = {}
    for u in uids:
        if u in res:
            fr, unc, _, _ = res[u]
            f = {"initiators": list(fr["initiators"]), "targets": list(fr["targets"]), "date": None}
            for a in unc:
                f[a["role"] + "s"].append(a)
            full[u] = f
    R = pd.DataFrame({"item_uid": list(preds)})
    rows_c = [FS.score_pair(preds[u], ref_of[u][0]) for u in preds]
    rows_f = [FS.score_pair(full[u], ref_of[u][0]) for u in full]
    hp = collections.Counter()
    for u in preds:
        o, s = ref_of[u]
        for role in ("initiators", "targets"):
            for a in preds[u][role]:
                hp[(role, "n")] += 1
                hp[(role, "ok")] += any(FS.same_text(a["name"], b["name"]) for b in o[role] + s[role])
    calls = sum(res[u][3] for u in preds)
    return {"n": len(preds), "confident_only": FS.aggregate(rows_c), "confident_plus_uncertain": FS.aggregate(rows_f),
            "confident_precision_vs_opus_or_sonnet": {r: round(hp[(r, "ok")] / hp[(r, "n")], 3) if hp[(r, "n")] else None for r in ("initiators", "targets")},
            "calls_per_item": round(calls / max(1, len(preds)), 2)}


def cand_recall(cand_of, ref_of, uids):
    c = collections.Counter()
    for u in uids:
        for role in ("initiators", "targets"):
            for a in ref_of[u][0][role]:
                c[(role, "n")] += 1; c[(role, "hit")] += any(FS.same_text(x["name"], a["name"]) for x in cand_of.get(u, []))
    return {r: round(c[(r, "hit")] / c[(r, "n")], 3) for r in ("initiators", "targets")}


def error_report(res, ref_of, uids, n=12):
    ex = collections.defaultdict(list)
    for u in uids:
        if u not in res:
            continue
        fr, unc, log, _ = res[u]; o = ref_of[u][0]
        for role in ("initiators", "targets"):
            for a in o[role]:
                if not any(FS.same_text(a["name"], x["name"]) for x in fr[role]):
                    hit = next((l for l in log if FS.same_text(l["name"], a["name"])), None)
                    ex[f"FN_{role}"].append({"ref": a["name"], "got": hit and {k: hit[k] for k in ("votes", "gl", "p1", "role", "conf")}})
            for x in fr[role]:
                if not any(FS.same_text(x["name"], a["name"]) for a in o[role]):
                    ex[f"FP_{role}"].append({"pred": x["name"], "ref": [a["name"] for a in o[role]]})
    return {k: v[:n] for k, v in ex.items()} | {k + "_count": len(v) for k, v in ex.items()}


# ------------------------------------------------------------------ modes
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("mode"); ap.add_argument("--set", default="dev"); ap.add_argument("--cpu", action="store_true")
    ap.add_argument("--split", default="tune"); ap.add_argument("--guide", default="v2"); ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--conc", type=int, default=int(os.environ.get("TEACHER_CONC", "12"))); ap.add_argument("--k", type=int, default=4); ap.add_argument("--n", type=int, default=2)
    a = ap.parse_args()
    I = load()
    ref_of = refs()
    dev = I[I.item_uid.isin(ref_of)].reset_index(drop=True)
    if a.mode == "spans":
        rows = dev if a.set == "dev" else I[I.role == "train"].reset_index(drop=True)
        compute_spans(rows, a.set, a.cpu); return
    dev_spans = load_spans("dev")
    dev_cands = build_cands(dev, dev_spans, g6_raw(dev, a.conc))
    tune = [u for u in dev.item_uid if split_of(u) == "tune"]; check = [u for u in dev.item_uid if split_of(u) == "check"]
    if a.mode == "eval":
        uids = {"tune": tune, "check": check, "all": tune + check}[a.split]
        fs = FewShot(I, tune, dev_cands, ref_of, a.k) if a.k else None       # tune split is the only retrievable pool (leave-one-out inside tune)
        rows = dev[dev.item_uid.isin(uids)]
        res = asyncio.run(annotate(rows, dev_cands, fs, a.guide, a.conc))
        rep = {"guide": a.guide, "split": a.split, "k": a.k, "candidate_recall": cand_recall(dev_cands, ref_of, uids), **score(res, ref_of, uids),
               "errors": error_report(res, ref_of, uids)}
        old = {u: {**json.loads(dev.set_index("item_uid").loc[u, "frame"]), "date": None} for u in uids}
        rep["old_gemma_same_items"] = {k: FS.aggregate([FS.score_pair(old[u], ref_of[u][0]) for u in uids])[k] for k in ("initiators", "targets")}
        out = STORE / f"teacher_g7_eval_{a.split}_{a.guide}_k{a.k}.json"; out.write_text(json.dumps(rep, indent=1, default=str))
        c, f = rep["confident_only"], rep["confident_plus_uncertain"]
        print(f"[{a.split} {a.guide} k{a.k}] n={rep['n']} cand-recall {rep['candidate_recall']} calls/item {rep['calls_per_item']}")
        print(f"  confident only : init F1 {c['initiators']['f1']} (P {c['initiators']['precision']} R {c['initiators']['recall']}) | target F1 {c['targets']['f1']} (P {c['targets']['precision']} R {c['targets']['recall']})")
        print(f"  conf+uncertain : init F1 {f['initiators']['f1']} | target F1 {f['targets']['f1']}")
        print(f"  confident precision vs opus|sonnet {rep['confident_precision_vs_opus_or_sonnet']}")
        print(f"  old Gemma same items: init {rep['old_gemma_same_items']['initiators']['f1']} target {rep['old_gemma_same_items']['targets']['f1']}")
        print("  error counts", {k: v for k, v in rep["errors"].items() if k.endswith("_count")}); print("wrote", out)
        return
    if a.mode == "fsgen":                                      # python g7_annotator.py fsgen --split tune|check --k 4 [--nohard]
        uids = {"tune": tune, "check": check, "all": tune + check}[a.split]
        fs = FSGen(I, tune, ref_of, a.k) if a.k else None       # pool = tune split only; leave-one-out for tune items (block() skips self)
        res = asyncio.run(annotate_free(dev[dev.item_uid.isin(uids)], fs, a.conc, hard=a.guide != "base", n=a.n))
        for lab, mv in (("union", 1), ("2of2", 2)):
            import importlib.util
            spec = importlib.util.spec_from_file_location("g6_frames", pathlib.Path(__file__).parent / "g6_frames.py")
            g6 = importlib.util.module_from_spec(spec); spec.loader.exec_module(g6)
            preds = {u: g6.merge(v[1], mv) for u, v in res.items()}
            ag = FS.aggregate([FS.score_pair(preds[u], ref_of[u][0]) for u in preds])
            print(f"[fsgen {a.split} guide={a.guide} k={a.k} n={a.n} {lab}] items {len(preds)} init F1 {ag['initiators']['f1']} (P {ag['initiators']['precision']} R {ag['initiators']['recall']}) | target F1 {ag['targets']['f1']} (P {ag['targets']['precision']} R {ag['targets']['recall']}) | iloc {ag['initiators_location']['recall_on_matched']} tloc {ag['targets_location']['recall_on_matched']}")
        return
    if a.mode == "label":
        T = I[I.role == "train"].copy()
        T["tier_rank"] = T.tier.map({"A": 0, "B": 1, "C": 2}).fillna(3)
        T = T.sort_values("tier_rank").reset_index(drop=True)
        if a.limit:
            T = T.head(a.limit)
        spans = load_spans("train")
        T = T[T.item_uid.isin(spans)].reset_index(drop=True)
        cands = build_cands(T, spans, g6_raw(T, a.conc))
        fs = FewShot(I, tune + check, {**dev_cands}, ref_of, a.k) if a.k else None
        res = asyncio.run(annotate(T, cands, fs, a.guide, a.conc))
        rows = [{"item_uid": u, "frame": json.dumps(v[0]), "uncertain": json.dumps(v[1]), "log": json.dumps(v[2]), "calls": v[3]} for u, v in res.items()]
        df = pd.DataFrame(rows); df.to_parquet(STORE / "teacher_g7_frames.parquet", index=False)
        nu = sum(len(json.loads(x)) > 0 for x in df.uncertain)
        print("G7 labelled", len(df), "| items with uncertain actors", nu, "| confident actors", sum(len(json.loads(f)["initiators"]) + len(json.loads(f)["targets"]) for f in df.frame), flush=True)


if __name__ == "__main__":
    main()
