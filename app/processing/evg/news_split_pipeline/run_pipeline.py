"""Stage 1 (segmentation, self-consistency) -> 1b (merge check) -> 2 (domain) -> 3 (events+entities).
Usage: run_pipeline.py <articles.json> <run_dir> [--mode grammar|free]
articles.json: list of {article_id, title, text, [meta...]}"""
import argparse, asyncio, json, pathlib, collections, re
import config, prompts
from validators import norm
from gemma_client import GemmaPool, parse_json
from preprocess import prepare, span_text
from schemas import Segmentation, SameEvent, DomainResult, DomainTag, Extraction, ActorFrame, json_schema_for, extraction_schema
from validators import validate_segmentation, validate_domain, validate_extraction, filter_extraction, best_sentence, validate_actor_frame, ground_actor_frame, vote_frames

SAMPLES = [(0.0, 0), (0.3, 1), (0.3, 2), (0.3, 3)]  # (temperature, sample idx) -> idx also steers endpoint


async def call_model(pool, model_cls, system, user, mode, temperature=0.0, sample=0, prefer=None, tag="", validate=None, repair=True,
                     schema=None, max_tokens=4096):
    schema = schema or json_schema_for(model_cls)
    err_note = ""
    last_raw, last_errs, ep, last_obj = "", [], "", None
    for attempt in range(2 if repair else 1):
        u = user + (f"\n\nYour previous answer was invalid: {err_note}\nReturn corrected JSON only." if err_note else "")
        res = await pool.chat(system + ("\nReturn ONLY a JSON object, no prose, no markdown fences." if mode == "free" else ""),
                              u, schema, model_cls.__name__, temperature, mode=mode, sample=sample, prefer=prefer, tag=tag, max_tokens=max_tokens)
        last_raw, ep = res["raw"], res["endpoint"]
        try:
            obj = model_cls.model_validate(parse_json(res["raw"]))
        except Exception as e:  # noqa: BLE001
            last_errs = [f"schema/JSON error: {str(e)[:300]}"]; err_note = "; ".join(last_errs); continue
        last_errs = validate(obj) if validate else []
        last_obj = obj
        if not last_errs:
            return {"ok": True, "obj": obj, "endpoint": ep, "raw": last_raw, "errors": []}
        err_note = "; ".join(last_errs)[:600]
    return {"ok": False, "obj": None, "unvalidated": last_obj, "endpoint": ep, "raw": last_raw, "errors": last_errs}


MARKER_RE = re.compile(r"^\W*(separately|also|meanwhile|in other news|elsewhere|in related news|another|on another note)\b", re.I)
DATELINE_RE = re.compile(r"^[A-Z][A-Za-z .'-]{2,30},?\s+(?:[A-Z][a-z]{2,8}\.?\s+\d{1,2}\s*)?(?:\(\w+\)\s*)?[-\u2013\u2014]{1,2}\s")


def boundary_evidence(units, b_start):
    first = units[b_start - 1]
    prev = units[b_start - 2] if b_start >= 2 else None
    sep = bool(prev and (prev["is_separator"] or (b_start >= 3 and units[b_start - 3]["is_separator"])))
    marker = bool(MARKER_RE.match(first["text"]))
    dateline = bool(DATELINE_RE.match(first["text"]))
    heading = len(first["text"].split()) <= 12 and not re.search(r"[.!?\"\u201d]$", first["text"].strip())
    return f"separator_before_B={sep}; opener_marker={marker}; dateline_start={dateline}; heading_like_first_line={heading}"


STAGE3 = "frame"   # 'frame' (plan v3: date/initiators/targets) or 'entities' (old broad extraction)
RETR = None
DOM_SAMPLES = [(0.0, 0), (0.3, 1), (0.3, 2), (0.3, 3)]


async def classify_domain(pool, item_text, title, mode, sentences=None):
    """Stage 2: kNN-retrieved neighbours as hints + 4 samples + majority vote on domain then topic."""
    nb = RETR.topk(title, item_text, k=6, max_sim=0.85) if RETR else []
    user = prompts.domain_user(item_text, nb)
    validate = lambda o: validate_domain(o, item_text, set(prompts.DOMAINS), set(prompts.TOPICS))

    async def one(t, sidx):
        d = await call_model(pool, DomainResult, prompts.DOMAIN_SYSTEM, user, mode, t, sidx, prefer=sidx, tag=f"dom{sidx}", validate=validate)
        if not d["ok"] and d.get("unvalidated") is not None and any("does not belong" in e for e in d["errors"]):
            pd_ = d["unvalidated"].primary_domain
            topics = {k: v for k, v in prompts.TOPICS.items() if k.startswith(pd_ + ".")}
            sc = json_schema_for(DomainResult); sc["properties"]["topic_id"] = {"type": "string", "enum": sorted(topics), "title": "Topic Id"}
            d2 = await call_model(pool, DomainResult, prompts.DOMAIN_SYSTEM + f"\nprimary_domain is {pd_}; topic_id MUST be one of {sorted(topics)}.",
                                  user, mode, tag="dom2", schema=sc, validate=validate)
            if d2["ok"]:
                return d2
        # salvage: the only problem is a paraphrased evidence quote -> re-anchor it to the closest verbatim unit
        if (not d["ok"] and d.get("unvalidated") is not None and sentences and d["errors"]
                and all("evidence_quote" in e for e in d["errors"])):
            bs = best_sentence(d["unvalidated"].evidence_quote, sentences)
            if bs:
                fixed = d["unvalidated"].model_copy(update={"evidence_quote": bs})
                if not validate(fixed):
                    return {"ok": True, "obj": fixed, "endpoint": d["endpoint"], "raw": d["raw"], "errors": [], "evidence_reanchored": True}
        return d
    res = await asyncio.gather(*[one(t, s_) for t, s_ in DOM_SAMPLES])
    ok = [r for r in res if r["ok"]]
    if not ok:
        return {"ok": False, "obj": None, "errors": res[0]["errors"], "endpoint": res[0]["endpoint"], "votes": {}, "neighbours": nb}
    votes = collections.Counter(r["obj"].primary_domain for r in ok)
    top = max(votes.values())
    cands = [d for d, c in votes.items() if c == top]
    t0 = next((r for r in ok if r is res[0]), None)
    if len(cands) > 1:
        dom = t0["obj"].primary_domain if t0 and t0["obj"].primary_domain in cands else max(
            cands, key=lambda d: sum(r["obj"].confidence for r in ok if r["obj"].primary_domain == d))
    else:
        dom = cands[0]
    in_dom = [r for r in ok if r["obj"].primary_domain == dom]
    tv = collections.Counter(r["obj"].topic_id for r in in_dom)
    topic = tv.most_common(1)[0][0]
    chosen = next((r for r in in_dom if r["obj"].topic_id == topic and r is t0), None) or next(r for r in in_dom if r["obj"].topic_id == topic)
    # MULTI-DOMAIN: a domain is kept as an additional tag when it appears (as primary or other) in at least half of the valid samples
    present = collections.Counter()
    for r in ok:
        for dm in {r["obj"].primary_domain} | {o.domain for o in r["obj"].other_domains}:
            present[dm] += 1
    need = max(2, (len(ok) + 1) // 2)
    others = [dm for dm, c in present.most_common() if dm != dom and dm != "D00" and c >= need][:2]
    other_tags = []
    for dm in others:
        tvs = collections.Counter([r["obj"].topic_id for r in ok if r["obj"].primary_domain == dm] +
                                  [o.topic_id for r in ok for o in r["obj"].other_domains if o.domain == dm])
        other_tags.append(DomainTag(domain=dm, topic_id=tvs.most_common(1)[0][0]))
    final_obj = chosen["obj"].model_copy(update={"other_domains": other_tags}) if dom != "D00" else chosen["obj"].model_copy(update={"other_domains": []})
    domains = [{"domain": dom, "topic_id": topic, "role": "primary", "samples": present[dom]}] + \
              [{"domain": t.domain, "topic_id": t.topic_id, "role": "additional", "samples": present[t.domain]} for t in other_tags] if dom != "D00" else \
              [{"domain": dom, "topic_id": topic, "role": "primary", "samples": present[dom]}]
    # agreement with a retrieval-only vote (confidence flag, never overrides the label)
    knn = collections.Counter()
    for n_ in nb:
        knn[n_["domain"]] += n_["sim"]
    knn_dom = knn.most_common(1)[0][0] if knn else None
    return {"ok": True, "obj": final_obj, "domains": domains, "errors": [], "endpoint": chosen["endpoint"], "votes": dict(votes),
            "vote_share": round(votes[dom] / len(ok), 2), "neighbours": nb, "knn_domain": knn_dom,
            "domain_confidence": "high" if knn_dom == dom else "review"}


def _merge_extraction(base: dict, extra, item_text, types, s0, e1, sentences=None):
    clean, dropped, _re = filter_extraction(extra, item_text, types, s0, e1, sentences)
    have_e = {(e["type"], norm(e["text"])) for e in base["entities"]}
    have_v = {norm(e["trigger"]) for e in base["events"]}
    added_e = [e.model_dump() for e in clean.entities if (e.type, norm(e.text)) not in have_e]
    added_v = [e.model_dump() for e in clean.events if norm(e.trigger) not in have_v]
    base["entities"] += added_e; base["events"] += added_v
    return len(added_e), len(added_v), dropped, _re


async def process_article(pool, art, mode):
    title = art.get("title") or ""
    text, units = prepare(art["text"])
    out = {"article_id": art["article_id"], "title": title, "n_units": len(units), "meta": art.get("meta", {}),
           "units": units, "status": "OK", "flags": []}
    if not units:
        out["status"] = "NEEDS_REVIEW"; out["flags"].append("no units"); return out
    system, user = prompts.stage1_messages(title, units)
    system += prompts.stage1_fewshot_block()
    samples = await asyncio.gather(*[
        call_model(pool, Segmentation, system, user, mode, t, s, prefer=s, tag=f"seg{s}",
                   validate=lambda o: validate_segmentation(o, units)) for t, s in SAMPLES])
    out["stage1_samples"] = [{"ok": s["ok"], "endpoint": s["endpoint"], "errors": s["errors"],
                              "n_news": s["obj"].n_news_items if s["ok"] else None,
                              "items": [r.model_dump() for r in s["obj"].items] if s["ok"] else None,
                              "reasoning": s["obj"].reasoning if s["ok"] else None} for s in samples]
    valid = [s for s in samples if s["ok"]]
    if not valid:
        out["status"] = "NEEDS_REVIEW"; out["flags"].append("no valid segmentation"); return out
    nonzero = [s for s in valid if s["obj"].n_news_items > 0]
    if nonzero and len(nonzero) < len(valid):
        out["flags"].append(f"{len(valid) - len(nonzero)} sample(s) called the whole article non-news; ignored (not unanimous)")
        valid = nonzero
    counts = collections.Counter(s["obj"].n_news_items for s in valid)
    if len(counts) > 1:
        out["flags"].append(f"segmentation count disagreement {dict(counts)}")
    best_n = max(counts, key=lambda n: (counts[n], -n))
    chosen = next((s for s in valid if s["obj"].n_news_items == best_n), valid[0])
    seg = chosen["obj"]
    # deterministic overrides: ranges made only of duplicated units or a headline-list tail are non_news
    def _all_flag(r):
        return all(units[i - 1].get("duplicate_hint") or units[i - 1].get("headline_list_hint") for i in range(r.start_unit, r.end_unit + 1))
    overridden = [r for r in seg.items if r.kind == "news" and _all_flag(r)]
    if overridden and len(overridden) < sum(1 for r in seg.items if r.kind == "news"):
        out["overrides"] = [(r.start_unit, r.end_unit, "duplicate/headline-list -> non_news") for r in overridden]
    else:
        overridden = []
    ov = {id(r) for r in overridden}
    # contiguous news ranges grouped by item_id
    groups = collections.OrderedDict()
    for r in sorted(seg.items, key=lambda r: r.start_unit):
        if r.kind == "news" and id(r) not in ov:
            groups.setdefault(r.item_id, []).append(r)
    items = [{"item_id": i, "ranges": [(r.start_unit, r.end_unit) for r in rs], "headline": rs[0].headline,
              "event_summary": rs[0].event_summary} for i, rs in groups.items()]
    # Stage 1b: merge adjacent items judged to be the same event
    merged, merges = [], []
    for it in items:
        if merged:
            prev = merged[-1]
            a = " ".join(span_text(units, s, e, text) for s, e in prev["ranges"])
            b = " ".join(span_text(units, s, e, text) for s, e in it["ranges"])
            ev = boundary_evidence(units, it["ranges"][0][0])
            r = await call_model(pool, SameEvent, prompts.SAME_EVENT_SYSTEM,
                                 f"BOUNDARY EVIDENCE: {ev}\n\nPART A:\n{a[:6000]}\n\nPART B:\n{b[:6000]}",
                                 mode, tag="same", repair=True)
            if r["ok"] and r["obj"].same_event:
                prev["ranges"] += it["ranges"]; merges.append((prev["item_id"], it["item_id"], r["obj"].reasoning)); continue
        merged.append(it)
    out["stage1_chosen_endpoint"] = chosen["endpoint"]
    out["merges"] = merges
    out["n_news_items"] = len(merged)
    out["non_news_ranges"] = [(r.start_unit, r.end_unit) for r in seg.items if r.kind == "non_news" or id(r) in ov]
    out["items"] = []
    for k, it in enumerate(merged, 1):
        s0, e1 = it["ranges"][0][0], it["ranges"][-1][1]
        item_text = " ".join(span_text(units, s, e, text) for s, e in it["ranges"])
        rec = {"item_id": k, "ranges": it["ranges"], "headline": it["headline"], "event_summary": it["event_summary"], "text": item_text}
        sents = [units[i - 1]["text"] for a_, b_ in it["ranges"] for i in range(a_, b_ + 1)]
        d = await classify_domain(pool, item_text, art.get("title") or it["headline"], mode, sents)
        rec["domain"] = d["obj"].model_dump() if d["ok"] else None
        rec["domain_errors"] = d["errors"]; rec["domain_endpoint"] = d["endpoint"]
        rec["domain_votes"] = d.get("votes"); rec["domain_vote_share"] = d.get("vote_share"); rec["neighbours"] = d.get("neighbours")
        rec["knn_domain"] = d.get("knn_domain"); rec["domain_confidence"] = d.get("domain_confidence"); rec["domains"] = d.get("domains")
        if d["ok"] and STAGE3 == "frame":
            fsys = prompts.actor_frame_system(); fusr = prompts.actor_frame_user(units, it["ranges"], it["headline"], it["event_summary"])
            FS = [(0.0, 0), (0.3, 1), (0.3, 2)]
            frs = await asyncio.gather(*[call_model(pool, ActorFrame, fsys, fusr, mode, t, sidx, prefer=sidx, tag=f"frame{sidx}",
                                                    schema=json_schema_for(ActorFrame), max_tokens=3000,
                                                    validate=lambda o: validate_actor_frame(o, item_text)) for t, sidx in FS])
            grounded, notes_all, errs = [], [], []
            for fr in frs:
                obj = fr["obj"] if fr["ok"] else fr.get("unvalidated")
                if obj is None:
                    errs += fr["errors"]; continue
                gf, nt_ = ground_actor_frame(obj, item_text, sents)
                grounded.append(gf); notes_all += nt_
            rec["frame_endpoint"] = frs[0]["endpoint"]; rec["frame_errors"] = errs; rec["frame_n_samples"] = len(grounded)
            if grounded:
                clean = vote_frames(grounded)
                rec["frame"] = clean.model_dump(); rec["frame_notes"] = notes_all[:12]
                rec["frame_samples"] = [{"initiators": [a.name for a in g.initiators], "targets": [a.name for a in g.targets],
                                         "date": g.date.text if g.date else None} for g in grounded]
            else:
                rec["frame"] = None
        elif d["ok"]:
            sysm, types = prompts.extraction_system(d["obj"].primary_domain, (d["obj"].other_domains[0].domain if d["obj"].other_domains else None))
            x = await call_model(pool, Extraction, sysm, prompts.extraction_user(units, s0, e1), mode, tag="ext",
                                 schema=extraction_schema(types), repair=False, max_tokens=8192,
                                 validate=lambda o: validate_extraction(o, item_text, types, s0, e1))
            rec["extraction_endpoint"] = x["endpoint"]; rec["extraction_errors"] = x["errors"]; rec["dropped"] = []
            if x["ok"]:
                rec["extraction"] = x["obj"].model_dump()
            elif x.get("unvalidated") is not None:
                clean, dropped, reanch = filter_extraction(x["unvalidated"], item_text, types, s0, e1, sents)
                total = len(x["unvalidated"].entities) + len(x["unvalidated"].events)
                rec["reanchored_evidence"] = reanch
                if clean.entities and len(dropped) <= 0.3 * max(total, 1):
                    rec["extraction"] = clean.model_dump(); rec["dropped"] = dropped; rec["extraction_errors"] = []
                else:
                    rec["extraction"] = None; rec["dropped"] = dropped
            else:
                rec["extraction"] = None
            if rec.get("extraction"):
                x2 = await call_model(pool, Extraction, prompts.completeness_system(types, sysm),
                                      prompts.completeness_user(units, s0, e1, rec["extraction"]["entities"], rec["extraction"]["events"]),
                                      mode, tag="ext2", schema=extraction_schema(types), repair=False, max_tokens=4096)
                rec["completeness"] = {"ok": x2["ok"], "added_entities": 0, "added_events": 0}
                if x2["ok"]:
                    ae, av, dr, rn = _merge_extraction(rec["extraction"], x2["obj"], item_text, types, s0, e1, sents)
                    rec["completeness"].update(added_entities=ae, added_events=av, reanchored=rn); rec["dropped"] = (rec.get("dropped") or []) + dr
        out["items"].append(rec)
    if any(r.get("domain") is None or ("extraction" in r and r["extraction"] is None) or ("frame_endpoint" in r and r.get("frame") is None)
           for r in out["items"]):
        out["status"] = "NEEDS_REVIEW"; out["flags"].append("a stage failed validation")
    return out


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("articles"); ap.add_argument("run_dir")
    ap.add_argument("--mode", default="grammar", choices=["grammar", "free"])
    ap.add_argument("--concurrency", type=int, default=6)
    ap.add_argument("--stage3", default="frame", choices=["frame", "entities"])
    ap.add_argument("--skip-done", action="store_true", help="reuse existing per-article results whose status is OK (resume a stopped run)")
    a = ap.parse_args()
    run = pathlib.Path(a.run_dir); run.mkdir(parents=True, exist_ok=True)
    arts = json.loads(pathlib.Path(a.articles).read_text())
    global RETR, STAGE3
    STAGE3 = a.stage3
    from retrieval import Retriever
    RETR = Retriever()
    pool = GemmaPool(run / "cache.jsonl")
    print("health:", await pool.health())
    sem = asyncio.Semaphore(a.concurrency)

    async def one(art):
        async with sem:
            fp = run / f"{art['article_id'].replace(':', '_').replace('/', '_')}.json"
            if a.skip_done and fp.exists():
                try:
                    prev = json.loads(fp.read_text())
                    if prev.get("status") == "OK":
                        return prev
                except Exception:  # noqa: BLE001
                    pass
            try:
                r = await process_article(pool, art, a.mode)
            except Exception as e:  # noqa: BLE001
                r = {"article_id": art["article_id"], "status": "NEEDS_REVIEW", "flags": [f"exception {e!r}"]}
            (run / f"{art['article_id'].replace(':', '_').replace('/', '_')}.json").write_text(json.dumps(r, indent=1, ensure_ascii=False))
            print(art["article_id"], r.get("status"), "items=", r.get("n_news_items"), r.get("flags"))
            return r
    res = await asyncio.gather(*[one(x) for x in arts])
    (run / "all_results.json").write_text(json.dumps(res, ensure_ascii=False))
    print({e.url: e.calls for e in pool.eps})
    await pool.close()

if __name__ == "__main__":
    asyncio.run(main())
