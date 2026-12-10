"""Agent-free validation of actor frames using only what already exists.
Usage: [NEWS_SET=heldout] heldout_validate.py <run_dir>      (e.g. run_v6  or  run_final)
1. Grounding audit        : every name / location / date is written in its item (deterministic)  -> must be 100%
2. Self-consistency       : how often the 3 frame samples agree (stability proxy, no reference needed)
3. Reviewer key-entity check (article level): the blind segmentation reviewers listed key entities incl. ACT_INITIATOR, ACT_TARGET, EVT_DATE.
   Recall of those by Gemma's frame, plus a precision proxy (Gemma actors that any reviewer named as ANY actor).
4. Date audit             : items whose text has a date/weekday word but Gemma gave none
Weak reference (reviewers were not asked for frames), reported next to the dev set computed the same way. NOT human-validated."""
import json, re, sys, collections
import config
from validators import norm, same_name
from demonyms import location_supported
import metrics_ref

RUN = sys.argv[1] if len(sys.argv) > 1 else "run_final"
OUT = config.OUT
REVS = metrics_ref.available_revs()
blind = metrics_ref._load()
idm = json.loads((OUT / "review/id_map.json").read_text())
res = {r["article_id"]: r for r in json.loads((OUT / RUN / "all_results.json").read_text())}

DATE_RE = re.compile(r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|yesterday|today|tonight|last (?:week|month|year|night)|"
                     r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.? \d{1,2}|\d{1,2}(?:st|nd|rd|th)? (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*|20\d\d)\b", re.I)

items = [(tid, it) for tid, m in idm.items() for it in res[m["article_id"]].get("items", [])]
frames = [(tid, it) for tid, it in items if it.get("frame")]
out = {"run": RUN, "set": config.NEWS_SET or "dev", "reviewers": REVS, "n_articles": len(idm), "n_items": len(items), "n_frames": len(frames)}

# 1. grounding audit
viol = 0; checked = 0; demonym = 0; stated = 0
for tid, it in frames:
    f = it["frame"]; txt = it["text"]
    for role in ("initiators", "targets"):
        for a in f[role]:
            checked += 1
            if norm(a["name"]) not in norm(txt):
                viol += 1
            if a.get("location"):
                checked += 1
                ok, basis = location_supported(a["location"], txt)
                viol += 0 if ok else 1; demonym += basis == "demonym"; stated += basis == "stated"
    if f.get("date"):
        checked += 1; viol += norm(f["date"]["text"]) not in norm(txt)
out["grounding"] = {"fields_checked": checked, "violations": viol, "locations_stated": stated, "locations_via_demonym": demonym}

# 2. self-consistency across the 3 frame samples
agree3 = agree2 = tot = 0; date_all = date_n = 0; n_samples = collections.Counter()
for tid, it in frames:
    ss = it.get("frame_samples") or []
    n_samples[len(ss)] += 1
    if len(ss) < 3:
        continue
    for role in ("initiators", "targets"):
        for a in it["frame"][role]:
            hits = sum(1 for s in ss if any(same_name(a["name"], x) for x in s[role]))
            tot += 1; agree3 += hits == 3; agree2 += hits >= 2
    ds = [s["date"] for s in ss]
    date_n += 1; date_all += (all(d is None for d in ds) or all(d is not None and same_name(d, ds[0]) for d in ds))
out["self_consistency"] = {"samples_per_item": dict(n_samples), "final_actors_in_all_3_samples": round(agree3 / tot, 3) if tot else None,
                           "final_actors_in_at_least_2_samples": round(agree2 / tot, 3) if tot else None,
                           "date_agrees_across_all_samples": round(date_all / date_n, 3) if date_n else None}

# 3. reviewer key-entity check (article level)
def rev_entities(tid, rev, types):
    return [e["text"] for e in blind[rev][tid].get("key_entities", []) if e["type"] in types]


def covered(txt, names):
    return any(same_name(txt, n) for n in names)


per = {}
for rev in REVS:
    ini_h = ini_n = tgt_h = tgt_n = dat_h = dat_n = 0; prec_h = prec_n = 0; both_null = 0
    for tid, m in idm.items():
        g = res[m["article_id"]]; its = [i for i in g.get("items", []) if i.get("frame")]
        gi = [a["name"] for i in its for a in i["frame"]["initiators"]]
        gt = [a["name"] for i in its for a in i["frame"]["targets"]]
        gd = [i["frame"]["date"]["text"] for i in its if i["frame"].get("date")]
        for t in rev_entities(tid, rev, {"ACT_INITIATOR"}):
            ini_n += 1; ini_h += covered(t, gi)
        for t in rev_entities(tid, rev, {"ACT_TARGET"}):
            tgt_n += 1; tgt_h += covered(t, gt)
        rd = rev_entities(tid, rev, {"EVT_DATE"})
        if rd or gd:
            dat_n += 1; dat_h += (bool(rd) and bool(gd) and any(same_name(a, b) for a in rd for b in gd))
        anyactor = rev_entities(tid, rev, {"ACT_INITIATOR", "ACT_TARGET", "ACT_LEADER", "ACT_GOVT", "ACT_ARMED_FORCES", "ACT_MILITANT_ORG", "ACT_CORP",
                                           "ACT_IGO", "ACT_POLITICAL", "ACT_CIVILIAN", "ACT_LEGAL", "ACT_MEDIATOR", "ACT_VICTIM_GROUP", "ACT_CYBER_ACTOR",
                                           "ACT_HUMANITARIAN", "ACT_CRIMINAL", "ACT_MILITARY_PERSON", "ACT_INDIVIDUAL_RISK"})
        for n in gi + gt:
            prec_n += 1; prec_h += covered(n, anyactor)
    per[rev] = {"initiator_recall": round(ini_h / ini_n, 3) if ini_n else None, "n_initiators": ini_n,
                "target_recall": round(tgt_h / tgt_n, 3) if tgt_n else None, "n_targets": tgt_n,
                "date_agreement(either side has a date)": round(dat_h / dat_n, 3) if dat_n else None, "n_articles_with_date": dat_n,
                "gemma_actor_named_by_reviewer_as_any_actor": round(prec_h / prec_n, 3) if prec_n else None, "n_gemma_actors": prec_n}
out["reviewer_key_entity_check"] = per

# 4. date audit
has_word = sum(1 for _, it in frames if DATE_RE.search(it["text"]))
miss = sum(1 for _, it in frames if DATE_RE.search(it["text"]) and not it["frame"].get("date"))
out["date_audit"] = {"items_with_date_word": has_word, "of_which_gemma_gave_no_date": miss,
                     "items_without_date_word_but_gemma_gave_date": sum(1 for _, it in frames if not DATE_RE.search(it["text"]) and it["frame"].get("date"))}
# 5. run health + frame shape
out["health"] = {"articles_needs_review": sum(1 for r in res.values() if r.get("status") != "OK"),
                 "items_without_frame": len(items) - len(frames),
                 "items_no_initiator": sum(1 for _, it in frames if not it["frame"]["initiators"]),
                 "items_no_target": sum(1 for _, it in frames if not it["frame"]["targets"]),
                 "items_no_date": sum(1 for _, it in frames if not it["frame"].get("date")),
                 "mean_initiators": round(sum(len(it["frame"]["initiators"]) for _, it in frames) / max(len(frames), 1), 2),
                 "mean_targets": round(sum(len(it["frame"]["targets"]) for _, it in frames) / max(len(frames), 1), 2),
                 "multi_domain_items": round(sum(1 for _, it in items if len(it.get("domains") or []) > 1) / max(len(items), 1), 3)}
name = f"validate_{config.NEWS_SET or 'dev'}_{RUN}.json"
(OUT / name).write_text(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))
