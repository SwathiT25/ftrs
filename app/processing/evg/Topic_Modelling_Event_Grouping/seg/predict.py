"""T1 inference for the daily runner.
    from seg.predict import Segmenter, prepare_units
    seg = Segmenter()                       # loads store/seg_model (bf16, GPU)
    prepared_text, units = prepare_units(article_text)          # the pipeline's own deterministic unit splitter (preprocess.prepare)
    out = seg.predict(units)  ->  {"items": [{"ranges": [(s,e),...], "confidence": c}], "article_confidence": c, "low_confidence": bool, "p_news": [...], "p_link": [...]}
Units are dicts with "text" and the hint flags (is_separator, boilerplate_hint, duplicate_hint, headline_list_hint); ids are 1-based unit order.
low_confidence=True -> route the article to the Gemma stage-1 (light production fallback)."""
import os
for _k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_k, "4")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
import json, sys, pathlib, importlib.util
import numpy as np, torch
torch.set_num_threads(4)
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from seg import common as C
from seg.model import Seg, Encoder, collate


from seg.units import prepare_units  # noqa: E402  (kept importable from here for existing callers)


class Segmenter:
    def __init__(self, model_dir=None, device="auto"):
        d = pathlib.Path(model_dir or C.MODEL_DIR)
        cfg = json.load(open(d / "config.json"))
        self.news_thr, self.link_thr = cfg.get("news_thr", 0.5), cfg.get("link_thr", 0.5)
        self.conf_thr = cfg.get("conf_thr", 0.0)
        if device == "auto":                                   # GPU only if >=5 GB free, else CPU (fp32, 4 threads)
            try:
                free = torch.cuda.mem_get_info()[0] / 2**30 if torch.cuda.is_available() else 0
            except Exception:                                  # noqa: BLE001
                free = 0
            device = "cuda" if free >= 5 else "cpu"
        self.device = device
        self.enc = Encoder()
        self.model = Seg(pretrained=False)
        self.model.load_state_dict({k: v.float() for k, v in torch.load(d / "model.pt", map_location="cpu").items()})
        self.model.to(device).eval()

    @torch.no_grad()
    def probs(self, units_list, token_budget=24000):
        """-> list of (p_news[n], p_link[n]); p_link is vs the previous predicted-news unit (0.5 where undefined)"""
        encs = [self.enc.encode(u) for u in units_list]
        order = sorted(range(len(encs)), key=lambda i: len(encs[i][0]))
        out, cur, mx = {}, [], 0
        batches = []
        for i in order:
            L = len(encs[i][0])
            if cur and max(mx, L) * (len(cur) + 1) > token_budget:
                batches.append(cur); cur, mx = [], 0
            cur.append(i); mx = max(mx, L)
        if cur:
            batches.append(cur)
        for bidx in batches:
            ids, mask, pb, pi, offs = collate([encs[i] for i in bidx], self.enc.pad, self.device)
            with torch.autocast("cuda", dtype=torch.bfloat16, enabled=self.device == "cuda"):
                H = self.model.unit_vecs(ids, mask, pb, pi)
                pn = torch.sigmoid(self.model.news(H).squeeze(-1).float())
            pn_c = pn.cpu().numpy()
            ii, jj = [], []
            for k, i in enumerate(bidx):
                prev = -1
                for u in range(len(encs[i][1])):
                    if pn_c[offs[k] + u] >= self.news_thr:
                        if prev >= 0:
                            ii.append(offs[k] + u); jj.append(offs[k] + prev)
                        prev = u
            pl = torch.full((len(H),), 0.5, device=H.device)
            if ii:
                it, jt = torch.tensor(ii, device=H.device), torch.tensor(jj, device=H.device)
                with torch.autocast("cuda", dtype=torch.bfloat16, enabled=self.device == "cuda"):
                    pl[it] = torch.sigmoid(self.model.link_logits(H, it, jt).float())
            pl_c = pl.cpu().numpy()
            for k, i in enumerate(bidx):
                n = len(units_list[i]); m = len(encs[i][1])
                out[i] = (np.pad(pn_c[offs[k]:offs[k] + m], (0, n - m)), np.pad(pl_c[offs[k]:offs[k] + m], (0, n - m), constant_values=0.5))
        return [out[i] for i in range(len(units_list))]

    def finish(self, units, pn, pl, news_thr=None, link_thr=None):
        nt, lt = news_thr or self.news_thr, link_thr or self.link_thr
        items = C.decode(pn, pl, units, nt, lt)
        # confidence: smallest decision margin among news/non-news decisions and the link decisions of predicted-news units
        marg = [abs(pn[i] - nt) * 2 for i in range(len(units))]
        isnews = [pn[i] >= nt for i in range(len(units))]
        prev = -1
        for i in range(len(units)):
            if isnews[i]:
                if prev >= 0:
                    marg.append(abs(pl[i] - lt) * 2)
                prev = i
        art_conf = float(min(marg)) if marg else 1.0
        for it in items:
            us = [u - 1 for s, e in it["ranges"] for u in range(s, e + 1)]
            it["confidence"] = float(min(min(abs(pn[u] - nt) * 2 for u in us), abs(pl[us[0]] - lt) * 2 if us[0] > 0 and pl[us[0]] != 0.5 else 1.0))
        return {"items": items, "article_confidence": art_conf, "low_confidence": art_conf < self.conf_thr, "p_news": pn.tolist(), "p_link": pl.tolist()}

    def predict_many(self, units_list, **kw):
        return [self.finish(u, pn, pl, **kw) for u, (pn, pl) in zip(units_list, self.probs(units_list))]

    def predict(self, units, **kw):
        return self.predict_many([units], **kw)[0]
