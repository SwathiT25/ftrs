"""T3 frame extractor: predict(item_text, headline, summary) -> ActorFrame-like dict with confidences.
 1. GLiNER (fine-tuned, store/ext_gliner/<ckpt>) proposes initiator/target/location/date spans (names are verbatim spans of the item text);
 2. optional RoleVerifier (store/ext_role) re-scores every initiator/target candidate span with the headline/summary as event context;
 3. assemble() thresholds + dedupes them into a frame (spans inside the headline/summary prefix are ignored);
 4. location per actor: location inside the actor name > demonym of the actor name > DeBERTa linker over gazetteer+GLiNER location mentions;
 5. date: event-date span, else the article publish date (date_basis="publish_date") when the caller passes one.
Two stages so thresholds can be tuned without re-running GLiNER: raw = fx.raw_spans(...); frames = fx.frames_from_raw(raw, th=...).
Output: {"date", "date_score", "date_basis", "initiators": [{"name","location","score","loc_score","loc_basis"}], "targets": [...], "locations", "conf"}"""
import os
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("MKL_NUM_THREADS", "4")

import os, sys, json, re, copy, pathlib
os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, "/home/sherya/anjali/news_media/news_split_pipeline")
import config
from ext.assemble import assemble
from ext import link_data, geo
from eval.frame_score import norm, same_text
from demonyms import DEMONYM

DEFAULT_TH = {"th_i": 0.5, "th_t": 0.5, "th_d": 0.5, "th_link": 0.5}
LABELS = ["initiator", "target", "location", "date"]


class FrameExtractor:
    def __init__(self, gliner_path=None, linker_path=None, thresholds=None, device="cuda", role_path=None, use_linker=True, use_role=True, window=None, split_lists=False):
        from gliner import GLiNER
        gp = gliner_path or config.STORE / "ext_gliner/final"
        self.model = GLiNER.from_pretrained(str(gp)).to(device).eval(); self.model.config.max_len = 768
        self.window, self.split_lists = window, split_lists          # window=(words, stride): sliding windows over long bodies; split_lists: split "A, B and C" actor spans (both off by default)
        lp = pathlib.Path(linker_path or config.STORE / "ext_link")
        self.linker = None
        if use_linker and (lp / "config.json").exists():
            from ext.linker import Linker
            self.linker = Linker(lp, device)
        rp = pathlib.Path(role_path or config.STORE / "ext_role")
        self.role = None
        if use_role and (rp / "config.json").exists():
            from ext.role import RoleVerifier
            self.role = RoleVerifier(rp, device)
        tf = config.STORE / "ext_thresholds.json"
        self.th = {**DEFAULT_TH, **(json.loads(tf.read_text()) if tf.exists() else {}), **(thresholds or {})}

    # ------------------------------------------------------------------ stage 1: model passes (expensive)
    def raw_spans(self, bodies, headlines=None, summaries=None, batch_size=8):
        """-> [{"text": model input, "start": body offset, "body": body text, "spans": GLiNER spans (threshold 0.1), "role": {(s,e): (p_init, p_targ, p_none)} | None}]"""
        headlines = headlines or [""] * len(bodies); summaries = summaries or [""] * len(bodies)
        texts, starts = [], []
        for b, h, s in zip(bodies, headlines, summaries):
            h, s = h or "", s or ""
            pre = (h.strip() + ". " + s.strip()).strip(". ") + "\n" if (h or s) else ""
            texts.append(pre + b); starts.append(len(pre))
        spans = self.model.batch_predict_entities(texts, LABELS, threshold=0.1, batch_size=batch_size)
        if self.window:
            spans = self._window_spans(texts, starts, spans, batch_size)
        raw = [{"text": t, "start": st, "body": t[st:], "prefix": t[:st], "spans": sp, "role": None} for t, st, sp in zip(texts, starts, spans)]
        if self.role is not None:
            self.role.annotate(raw)
        return raw


    def _window_spans(self, texts, starts, first_pass, batch_size):
        """Long bodies (> window[0]+40 words): run GLiNER over overlapping windows (prefix + a slice of the body) and map spans back to offsets of the full text;
        the best score is kept per (start, end, label). Short items keep the single-pass spans unchanged."""
        W, stride = self.window
        jobs, owner = [], []                                         # window texts, (item index, char offset of the window start in the body)
        for i, (t, st) in enumerate(zip(texts, starts)):
            body = t[st:]; ws = [(m.start(), m.end()) for m in re.finditer(r"\S+", body)]
            if len(ws) <= W + 40:
                continue
            for a in range(stride, len(ws), stride):                 # window 0 is the single pass already done (its first W words are inside it)
                if a >= len(ws) - 40 and a != stride:
                    break
                b = min(a + W, len(ws)); cs, ce = ws[a][0], ws[b - 1][1]
                jobs.append(t[:st] + body[cs:ce]); owner.append((i, st, cs))
                if b >= len(ws):
                    break
        if not jobs:
            return first_pass
        wsp = self.model.batch_predict_entities(jobs, LABELS, threshold=0.1, batch_size=batch_size)
        out = [list(sp) for sp in first_pass]
        best = [{(x["start"], x["end"], x["label"]): x for x in sp} for sp in out]
        for (i, st, cs), sp in zip(owner, wsp):
            for x in sp:
                if x["start"] < st:                                  # prefix span, already known from the first pass
                    continue
                y = {**x, "start": x["start"] + cs, "end": x["end"] + cs}
                k = (y["start"], y["end"], y["label"])
                if k not in best[i] or y["score"] > best[i][k]["score"]:
                    best[i][k] = y
        return [list(b.values()) for b in best]

    # ------------------------------------------------------------------ stage 2: thresholds, locations, date (cheap)
    def frames_from_raw(self, raw, th=None, pub_dates=None, use_linker=True):
        th = {**self.th, **(th or {})}
        pub_dates = pub_dates or [None] * len(raw)
        res, link_jobs = [], []
        for r, pd_ in zip(raw, pub_dates):
            # role candidates keep scores down to 0.1 (for the verifier); location/date keep the v1 cut of 0.2 so frames match the v1 extractor
            sp = [s for s in copy.deepcopy(r["spans"]) if s["label"] in ("initiator", "target") or s["score"] >= 0.2]
            if r["role"] is not None:
                sp = self.role.rescore(sp, r["role"], r["start"])
            fr = assemble(sp, r["start"], th["th_i"], th["th_t"], th["th_d"], max_i=int(th.get("max_i", 3)), max_t=int(th.get("max_t", 3)))
            if self.split_lists:
                self._split_lists(fr, r["body"])
            fr["date_basis"] = "text" if fr["date"] else None
            if not fr["date"] and pd_ is not None and str(pd_) not in ("", "NaT", "None", "nan"):
                fr["date"], fr["date_basis"] = str(pd_)[:10], "publish_date"
            link_jobs += self._locate(fr, r["body"], [{"name": l["name"]} for l in fr["locations"]], use_linker)
            sc = [a["score"] for k in ("initiators", "targets") for a in fr[k]] + ([fr["date_score"]] if fr["date_score"] else [])
            fr["conf"] = round(sum(sc) / len(sc), 3) if sc else 0.0
            res.append(fr)
        self._run_linker(link_jobs, th["th_link"])
        return res


    @staticmethod
    def _split_lists(fr, body):
        """"A, B and C" predicted as ONE actor span -> separate actors (each part capitalised, >= 3 chars, found in the body); each part keeps the span's score"""
        nb = norm(body)
        for role in ("initiators", "targets"):
            out = []
            for a in fr[role]:
                parts = [p.strip() for p in re.split(r",\s*(?:and\s+)?|\s+and\s+|\s*&\s*", a["name"]) if p.strip()]
                ok = len(parts) >= 2 and all(len(p) >= 3 and p[0].isupper() and norm(p) in nb for p in parts)
                if not ok:
                    out.append(a); continue
                for p in parts:
                    if not any(same_text(p, o["name"]) for o in out):
                        out.append({**a, "name": p})
            fr[role] = out

    def predict_batch(self, bodies, headlines=None, summaries=None, batch_size=8, pub_dates=None):
        return self.frames_from_raw(self.raw_spans(bodies, headlines, summaries, batch_size), pub_dates=pub_dates)

    def predict(self, item_text, headline="", summary="", pub_date=None):
        return self.predict_batch([item_text], [headline], [summary], pub_dates=[pub_date])[0]

    # ------------------------------------------------------------------ location per actor
    def _locate(self, frame, body, loc_spans, use_linker=True):
        """rules first (location inside the name, demonym); returns linker jobs [(actor, surface, model input)] for the rest"""
        cands = {(s, e): sf for s, e, sf in link_data.candidates(body, [l["name"] for l in loc_spans])}
        cl = [(s, e, sf) for (s, e), sf in sorted(cands.items())]
        todo = []
        for role in ("initiators", "targets"):
            for a in frame[role]:
                nm = norm(a["name"]); a["loc_basis"] = None; a["loc_score"] = None
                inside = [sf for s, e, sf in cl if re.search(r"(?<!\w)" + re.escape(norm(sf)) + r"(?!\w)", nm)]
                if inside:
                    a["location"], a["loc_basis"], a["loc_score"] = max(inside, key=len), "in_name", 1.0; continue
                dem = [c for d, c in DEMONYM.items() if re.search(r"(?<!\w)" + re.escape(norm(d)) + r"(?!\w)", nm)]
                if dem:
                    a["location"], a["loc_basis"], a["loc_score"] = dem[0], "demonym", 1.0; continue
                am = link_data.first_mention(body, a["name"])
                if am and self.linker and use_linker:
                    for s, e, sf in cl:
                        if not (s >= am[0] and e <= am[1]):
                            todo.append((a, sf, link_data.make_input(body, am, (s, e))))
        return todo

    def _run_linker(self, todo, th_link):
        if not todo or not self.linker:
            return
        ps = self.linker.score([t[0]["name"] for t in todo], [t[2] for t in todo])
        best = {}
        for (a, sf, _), p in zip(todo, ps):
            if p > best.get(id(a), (0, None, None))[0]:
                best[id(a)] = (p, sf, a)
        for p, sf, a in best.values():
            if p >= th_link:
                a["location"], a["loc_basis"], a["loc_score"] = sf, "linker", round(p, 3)
