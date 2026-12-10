"""A0r inference: frozen 5-seed linear heads over bge-m3 vectors (from TM_Data A0_production/code/predict_a0.py).

Per seed and tier: z = ((E - mu) / sd) @ W.T + b, softmax; the 5 seed softmaxes are averaged. Column i of a tier
is sorted(tier ids)[i]. No logit adjustment (tau) is applied.

Cascade decode (hierarchy-consistent):
  category = argmax of the category tier            (headline, as in predict_a0.py)
  topic, domain = parent chain of the category      (as in predict_a0.py)
  subtopic = argmax of the subtopic tier restricted to the children of the category
The unconstrained argmax of the domain/topic/subtopic heads is kept as head_* for audit; those heads may disagree
with the chain. The D00 scope gate is not applied here: it is the v_article_scoped view over gate_config.
"""

import numpy as np

from config.settings import ASSETS_DIR, SEEDS, TIERS
from tmc import assets
from tmc import remote as _remote

try:
    import torch
except ImportError:                                  # hosted heads (TMC_MODEL_BACKEND=remote): no torch needed on this server
    torch = None


class A0Ensemble:
    def __init__(self, assets_dir=ASSETS_DIR):
        self.checksums = assets.verify_checksums(assets_dir)        # refuse to run on altered heads (remote: the server's head digests must equal the manifest)
        self.nodes, self.classes = assets.load_taxonomy(assets_dir)
        if _remote.is_remote():
            self.heads = []                                          # the five heads run on the model server (/v1/a0/probabilities)
        else:
            from safetensors.torch import load_file
            self.heads = [load_file(str(assets_dir / "heads" / f"A0_s{s}_heads_all_tiers.safetensors")) for s in SEEDS]
        cats, subs = self.classes["category"], self.classes["subtopic"]
        ci = {c: i for i, c in enumerate(cats)}
        self.sub_mask = np.zeros((len(cats), len(subs)), dtype=bool)  # [category, subtopic] = is child
        for j, s in enumerate(subs):
            self.sub_mask[ci[self.nodes[s]["parent"]], j] = True

    @staticmethod
    def head_logits(E, w, tier):
        x = (torch.from_numpy(E) - w[f"{tier}.mu"]) / w[f"{tier}.sd"]
        return x @ w[f"{tier}.weight"].T + w[f"{tier}.bias"]

    def probabilities(self, E):
        """{tier: mean 5-seed softmax, float32 [n, C_tier]}."""
        E = np.ascontiguousarray(E, dtype=np.float32)
        if _remote.is_remote():
            return _remote.a0_probabilities(E)
        P = {t: 0 for t in TIERS}
        with torch.no_grad():
            for w in self.heads:
                for t in TIERS:
                    P[t] = P[t] + torch.softmax(self.head_logits(E, w, t), 1).numpy() / len(self.heads)
        return P

    def decode(self, P):
        CL, nodes = self.classes, self.nodes
        PC, PS = P["category"], P["subtopic"]
        rows = []
        for j in range(len(PC)):
            top = np.argsort(-PC[j], kind="stable")[:3]
            c = CL["category"][top[0]]
            topic = nodes[c]["parent"]
            domain = nodes[topic]["parent"]
            ps = np.where(self.sub_mask[top[0]], PS[j], -1.0)
            k = int(ps.argmax())
            r = dict(category_id=c, topic_id=topic, domain_id=domain,
                     category_confidence=float(PC[j][top[0]]),
                     category_margin=float(PC[j][top[0]] - PC[j][top[1]]),
                     top3=[{"id": CL["category"][i], "p": round(float(PC[j][i]), 6)} for i in top],
                     subtopic_id=CL["subtopic"][k], subtopic_confidence=float(PS[j][k]))
            for t in ("domain", "topic", "subtopic"):
                h = int(P[t][j].argmax())
                r[f"head_{t}_id"], r[f"head_{t}_conf"] = CL[t][h], float(P[t][j][h])
            rows.append(r)
        return rows

    def predict(self, E):
        return self.decode(self.probabilities(E))
