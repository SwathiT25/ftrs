"""Plan definition + ETA scheduler for the News Intelligence POC.
Tasks follow the approved plan (tasks 1-17). Status is derived from artifacts on disk, so the dashboard stays true
without anyone updating it.  Override by writing store/status_override.json  {"5": "running"}.
Times: hours of work. coder = sequential (Claude writing/debugging code); machine = GPU/Gemma/CPU run that overlaps the next coding task."""
import json, os, pathlib, time, datetime

ROOT = pathlib.Path(__file__).resolve().parents[1]
T0 = datetime.datetime(2026, 11, 24, 16, 45)          # work started (IST, local time)

# id, name, phase, code_h, mach_h, resource, deps, artifacts (relative to ROOT), kind
T = lambda *a: dict(zip("id name phase code mach res deps art".split(), a))
TASKS = [
 T("1","Env setup (uv venv + installs)","Setup",.25,.3,"cpu",[],[".venv/bin/python"]),
 T("2","Downloads: RAMS, WikiEvents, HuffPost, GeoNames, stream (ASAM unavailable; DB pull needs credentials)","Data",.5,.5,"net",[],
   ["external/rams/RAMS_1.0","external/wikievents/train.jsonl","external/huffpost/data.json","external/geonames/cities15000.txt","store/stream_articles.parquet"]),
 T("3","Item store from existing outputs (bulk, sources100, trusted50, dev/held-out)","Data",1.5,.08,"cpu",["1"],["store/items.parquet","store/articles.parquet"]),
 T("4","BGE-M3 embeddings (items, units, HuffPost, stream)","Data",.5,.75,"gpu",["1","3"],["store/emb_items.npy","store/emb_units.npy","store/emb_huffpost.npy"]),
 T("5","T2 heads + legacy filter + D00 gate + multi-label + eval","Train",3,.5,"gpu",["4"],["store/t2_final_nets.pt","store/t2_cat_net.pt"]),
 T("6","Option-2 check + dynamic themes (BERTopic)","Train",1,.3,"gpu",["4"],["cls/runs/option2/report.json"]),
 T("7","Public data -> frames (ACLED, ASAM, RAMS, WikiEvents)","Data",2.5,.5,"cpu",["2","3"],["store/ext_train.jsonl"]),
 T("8","Synthetic roundups + T1 segmenter (ModernBERT-large) + eval","Train",2,1.75,"gpu",["3"],["store/seg_model/model.pt","store/seg_eval.json"]),
 T("9","T3 pilot + GLiNER fine-tune + linking classifier + eval","Train",3,3,"gpu",["3","7"],["store/ext_link","store/ext_eval_v1_linker_tuned.json","store/run_stream/frames.parquet"]),
 T("10","Normalisation (dates, GeoNames, aliases) + dynamic entities (M2)","Build",2,.3,"cpu",["2"],["store/run_stream/entities.parquet"]),
 T("11a","Gemma G3: subtopic intensity table (297 calls)","Gemma",.2,.1,"gemma",["3"],["store/teacher_g3_intensity.json"]),
 T("11b","Gemma G1: D00 hard set (~400 items x 4 votes)","Gemma",.5,.45,"gemma",["5"],["store/teacher_g1_d00.parquet"]),
 T("11c","Gemma G2: same-event pairs (~1,000)","Gemma",.4,.3,"gemma",["4"],["store/run_stream/g2_labels.parquet"]),
 T("11d","Gemma G4: severity pairs (~1,350)","Gemma",.2,.4,"gemma",["3"],["store/teacher_g4_pairs.parquet"]),
 T("11e","Gemma G5: audit sample (~300)","Gemma",.2,.1,"gemma",["16"],["store/run_stream/audit_g5.parquet"]),
 T("12","Grouping: dedup, blocking, reranker, LightGBM T4, clustering","Build",2.5,.5,"gpu",["4","11c"],["store/run_stream/events.parquet"]),
 T("13","Storylines + phases","Build",1.5,.2,"cpu",["12"],["store/run_stream/stories.parquet"]),
 T("14","Severity (9 rubrics, factors, weight fit)","Build",2,.1,"cpu",["11a","11d","12"],["store/run_stream/severity.parquet"]),
 T("15","Dynamics (velocity, acceleration, bursts)","Build",1,.1,"cpu",["13"],["store/run_stream/metrics_daily.parquet"]),
 T("16","run_daily.py + 14-day stream end to end","Run",1.5,2,"gpu",["5","8","9","10","12","13","14","15"],["store/run_stream/items_enriched.parquet","store/run_stream/events.parquet"]),
 T("17","Gate fixes, fallbacks, final report","Report",3,1.2,"cpu",["16","11e"],["eval/REPORT.md"]),
]
ORDER = ["1","2","3","4","11a","5","11d","11b","7","8","6","9","10","11c","12","13","14","15","16","11e","17"]
GEMMA_JOBS = {"g1":1588,"g2":392,"g3":891,"g4":2700,"g5":300}   # calls: 397 items x 4 votes; 392 stream pairs; 297 subtopics x 3; 1,350 pairs x 2 orders; 300 audit items
GEMMA_FILES = {"g1":"store/teacher_cache_g1.jsonl","g2":"store/teacher_cache_g2.jsonl","g3":"store/teacher_cache_g3.jsonl","g4":"store/teacher_cache_g4.jsonl","g5":"store/teacher_cache_audit_stream.jsonl"}
GEMMA_RATE = 3700   # calls / hour (measured by the earlier plan)
GATES = [  # (id, label, op, target, task)
 ("t1_count","T1 segmenter: count match","ge",.95,"8"),("t1_bf1","T1 segmenter: boundary F1","ge",.95,"8"),("t1_over","T1 over-split rate","le",.023,"8"),
 ("d00_p","D00 precision (auto)","ge",.98,"5"),("d00_ret","In-scope retention (auto)","ge",.98,"5"),("d00_rev","D00 review band","le",.15,"5"),
 ("pri","Primary-domain agreement","ge",.82,"5"),("sec_p","Secondary precision","ge",.85,"5"),
 ("t3_ini","T3 initiator F1","ge",.73,"9"),("t3_date","T3 date F1","ge",.72,"9"),("t3_tgt","T3 target F1","ge",.50,"9"),("t3_gv","T3 grounding violations","le",0,"9"),
]
BY = {t["id"]: t for t in TASKS}


def _exists(rel):
    return (ROOT / rel).exists()

def task_state(t, ov):
    if t["id"] in ov: st = ov[t["id"]]; 
    else:
        have = [_exists(a) for a in t["art"]]
        st = "done" if all(have) else ("partial" if any(have) else "pending")
    frac = sum(_exists(a) for a in t["art"]) / len(t["art"])
    if t["id"] == "2":                       # DB pulls need credentials that may not exist: don't block on them
        core = [_exists(a) for a in t["art"][:-1]]
        if all(core) and not _exists("store/db_pull.done"): st, frac = "partial", sum(core)/len(t["art"])
    return st, frac


def schedule(states, pace=1.0, now=None):
    """List-schedule remaining work. Returns {id: dict(code_start, code_end, mach_start, mach_end)} in datetime."""
    now = now or datetime.datetime.now()
    H = lambda h: datetime.timedelta(hours=h * pace)
    out, coder, res = {}, now, {}
    fin, cend = {}, {}
    for tid, (st, frac) in states.items():
        if st == "done": fin[tid] = cend[tid] = now
    pending = [i for i in ORDER if states[i][0] != "done"]
    guard = 0
    while pending and guard < 200:
        guard += 1
        for tid in pending:
            t = BY[tid]
            if all(d in fin for d in t["deps"]): break
        else: break
        pending.remove(tid)
        st, frac = states[tid]
        rem = 1 - frac if st in ("partial", "running") else 1
        rem = max(rem, .1)
        cs = max([coder] + [cend[d] for d in t["deps"]])
        ce = cs + H(t["code"] * rem)
        ms = max([ce] + [fin[d] for d in t["deps"]] + [res.get(t["res"], now)] if t["res"] in ("gpu", "gemma") else [ce] + [fin[d] for d in t["deps"]])
        me = ms + H(t["mach"] * rem)
        if t["res"] in ("gpu", "gemma"): res[t["res"]] = me
        coder = ce; cend[tid] = ce; fin[tid] = me
        out[tid] = dict(code_start=cs, code_end=ce, mach_start=ms, mach_end=me)
    return out


# ---- per-task model + data (path, what, expected sample count) shown in the UI; actual counts are read from disk ----
NM = "/home/sherya/anjali/news_media"; PO = NM + "/news_split_pipeline/outputs"
def D(label, path, exp=None, role="input"): return dict(label=label, path=path, exp=exp, role=role)
META = {
 "1": dict(model="— (uv venv: torch 2.14 cu130, bertopic, umap, hdbscan, faiss, lightgbm, igraph…)", data=[]),
 "2": dict(model="— (downloads)", data=[D("NGA ASAM (endpoint returned HTML error page; source unavailable)", "external/asam/asam.xml", 5000, "output"), D("RAMS (docs)", "external/rams/RAMS_1.0/data", 9124, "output"),
      D("WikiEvents train", "external/wikievents/train.jsonl", 206, "output"), D("HuffPost News Category", "external/huffpost/data.json", 210000, "output"), D("GeoNames cities15000", "external/geonames/cities15000.txt", 25000, "output")]),
 "3": dict(model="— (re-uses Gemma outputs of the split pipeline)", data=[D("bulk run (2,000 articles)", PO+"/bulk/run_bulk/all_results.json", 2000), D("sources100 run", PO+"/sources100/run_sources100/all_results.json", 1170),
      D("trusted50 run", PO+"/trusted50/run_trusted50/all_results.json", 50), D("dev reference (run_v6)", PO+"/run_v6/all_results.json", 72), D("held-out (run_final)", PO+"/heldout/run_final/all_results.json", 54),
      D("→ items table (distinct news items)", "store/items.parquet", 3700, "output"), D("→ articles table", "store/articles.parquet", 3346, "output")]),
 "4": dict(model="BAAI/bge-m3 (frozen, 1024-d)", data=[D("items", "store/items.parquet", 3700), D("→ item embeddings", "store/emb_items.npy", 3700, "output"), D("→ unit embeddings", "store/emb_units.npy", 68113, "output"), D("→ HuffPost embeddings", "store/emb_huffpost.npy", 5250, "output")]),
 "5": dict(model="Frozen BGE-M3 + MLP heads (D00 gate, domain, primary, topic, category), 5 seeds. Fallback: BGE-M3 LoRA", data=[D("items (silver, high weight)", "store/items.parquet", 3700), D("HuffPost D00 examples", "store/huffpost_d00.parquet", 5250),
      D("legacy article-level vectors (agreement-filtered, low weight)", NM+"/LAYA_pack_full/TM_BASE/TM_Data/imbalance/cache/phase_b/data.npz", 87935), D("dev reference (tuning)", "store/refs_dev.parquet", 87), D("held-out reference (final)", "store/refs_heldout.parquet", 65), D("→ report", "store/t2_final_nets.pt", None, "output")]),
 "6": dict(model="BERTopic: UMAP + HDBSCAN + c-TF-IDF on BGE-M3; names by Gemma", data=[D("item embeddings", "store/emb_items.npy", 3700), D("→ report", "cls/runs/option2/report.json", None, "output")]),
 "7": dict(model="— (alignment rules + fuzzy aliases)", data=[D("ACLED (distant supervision, keep ~20–30k)", NM+"/acled_scraper/data", 1800000), D("NGA ASAM (~5k)", "external/asam/asam.xml", 5000), D("RAMS + WikiEvents (~10k)", "external/rams/RAMS_1.0/data", 10000), D("→ frame training data", "store/ext_train.jsonl", 35000, "output")]),
 "8": dict(model="ModernBERT-large unit tagger (news/non-news + item boundary + same-item link)", data=[D("real labelled articles", "store/articles.parquet", 3346), D("→ synthetic roundups (~3,000)", "store/seg_synth_train.jsonl", 3000, "output"), D("held-out reference", "store/refs_heldout.parquet", 65), D("→ report", "store/seg_eval.json", None, "output")]),
 "9": dict(model="GLiNER M2 `t2_m2_s1` fine-tune (frame roles) + DeBERTa-v3-base pair linker; fallback: Qwen3.5-0.8B LoRA", data=[D("in-domain frames ×3 (~3.6k items)", "store/items.parquet", 3700), D("public frames (ACLED/ASAM/RAMS/WikiEvents)", "store/ext_train.jsonl", 35000),
      D("dev/held-out reference", "store/refs_dev.parquet", 87), D("→ report", "store/ext_eval_v1_linker_tuned.json", None, "output")]),
 "10": dict(model="GLiNER M2 (98 DEE entity types, zero training) + dateparser + GeoNames", data=[D("GeoNames", "external/geonames/cities15000.txt", 25000), D("→ dynamic entities", "store/run_stream/entities.parquet", 3700, "output")]),
 "11a": dict(model="Gemma-4-26B-A4B-it (server 10.10.180.241:30004)", data=[D("→ G3 intensity table", "store/teacher_g3_intensity.json", 297, "output")]),
 "11b": dict(model="Gemma-4-26B-A4B-it, 4 votes/item", data=[D("→ G1 D00 hard set", "store/teacher_g1_d00.parquet", 1600, "output")]),
 "11c": dict(model="Gemma-4-26B-A4B-it (SAME_EVENT prompt)", data=[D("→ G2 same-event pairs", "store/run_stream/g2_labels.parquet", 1000, "output")]),
 "11d": dict(model="Gemma-4-26B-A4B-it (pairwise rubric)", data=[D("→ G4 severity pairs", "store/teacher_g4_pairs.parquet", 1350, "output")]),
 "11e": dict(model="Gemma-4-26B-A4B-it (blind audit)", data=[D("→ G5 audit sample", "store/run_stream/audit_g5.parquet", 300, "output")]),
 "12": dict(model="bge-reranker-v2-m3 (pretrained) + LightGBM scorer + average-linkage clustering", data=[D("G2 labelled pairs", "store/run_stream/g2_labels.parquet", 1000), D("→ report", "store/run_stream/events.parquet", None, "output")]),
 "13": dict(model="Leiden graph + ruptures change-points; names by Gemma", data=[D("→ stories", "store/run_stream/stories.parquet", None, "output")]),
 "14": dict(model="Bradley–Terry weight fit (G4) + rubric factors", data=[D("G3 intensity", "store/teacher_g3_intensity.json", 297), D("G4 pairs", "store/teacher_g4_pairs.parquet", 1350), D("→ severity", "store/run_stream/severity.parquet", None, "output")]),
 "15": dict(model="EWMA velocity/acceleration, Kleinberg bursts (no training)", data=[D("→ daily metrics", "store/run_stream/metrics_daily.parquet", None, "output")]),
 "16": dict(model="All trained components, local only (no Gemma except review band)", data=[D("14-day Trusted + SATP stream", "store/stream_articles.parquet", None), D("→ stream done flag", "store/run_stream/items_enriched.parquet", None, "output")]),
 "17": dict(model="—", data=[D("→ final report", "eval/REPORT.md", None, "output")]),
}
