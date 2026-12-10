"""ModernBERT-large unit tagger. Input: [CLS] ([unused0] [flags] unit tokens)* [SEP]; per-unit vector = hidden state at its [unused0] marker.
Heads: news (unit is news vs non-news); link (news unit continues the item of the previous news unit) on [h_i, h_j, h_i*h_j, |h_i-h_j|]."""
import os
os.environ.setdefault("HF_HUB_OFFLINE", "1")
import torch, torch.nn as nn
from transformers import AutoTokenizer, AutoModel
from seg import common as C

FLAG_TOKS = {"is_separator": "[unused1]", "boilerplate_hint": "[unused2]", "duplicate_hint": "[unused3]", "headline_list_hint": "[unused4]"}


class Seg(nn.Module):
    def __init__(self, backbone=C.BACKBONE, pretrained=True):
        super().__init__()
        if pretrained:
            self.bb = AutoModel.from_pretrained(backbone, attn_implementation="sdpa", dtype=torch.float32)
        else:
            from transformers import AutoConfig
            self.bb = AutoModel.from_config(AutoConfig.from_pretrained(backbone), attn_implementation="sdpa")
        d = self.bb.config.hidden_size
        self.news = nn.Sequential(nn.LayerNorm(d), nn.Linear(d, 256), nn.GELU(), nn.Linear(256, 1))
        self.link = nn.Sequential(nn.Linear(4 * d, 256), nn.GELU(), nn.Dropout(0.1), nn.Linear(256, 1))

    def unit_vecs(self, ids, mask, pos_b, pos_i):
        h = self.bb(input_ids=ids, attention_mask=mask).last_hidden_state
        return h[pos_b, pos_i]                                       # [Ntot, d] marker states of all units in the batch

    def link_logits(self, H, i, j):
        a, b = H[i], H[j]
        return self.link(torch.cat([a, b, a * b, (a - b).abs()], -1)).squeeze(-1)


class Encoder:
    def __init__(self):
        self.tok = AutoTokenizer.from_pretrained(C.BACKBONE)
        g = self.tok.convert_tokens_to_ids
        self.cls, self.sep, self.pad, self.mark = self.tok.cls_token_id, self.tok.sep_token_id, self.tok.pad_token_id, g("[unused0]")
        self.flag = {k: g(v) for k, v in FLAG_TOKS.items()}

    def encode(self, units):
        n = len(units)
        per = max(12, min(160, (C.MAX_TOK - 2) // max(n, 1) - 6))
        ids, pos = [self.cls], []
        texts = [(u.get("text") or "") for u in units]
        toks = self.tok(texts, add_special_tokens=False, truncation=True, max_length=per)["input_ids"]
        for u, t in zip(units, toks):
            pos.append(len(ids)); ids.append(self.mark)
            ids.extend(self.flag[k] for k in FLAG_TOKS if u.get(k))
            ids.extend(t)
        ids.append(self.sep)
        return ids[:C.MAX_TOK], pos


def collate(encs, pad_id, device="cuda"):
    """encs: list of (ids, pos). -> ids, mask, pos_b, pos_i, offsets (start of each example in the flattened unit axis)"""
    L = max(len(e[0]) for e in encs)
    ids = torch.full((len(encs), L), pad_id, dtype=torch.long); mask = torch.zeros((len(encs), L), dtype=torch.long)
    pb, pi, offs, o = [], [], [], 0
    for b, (x, pos) in enumerate(encs):
        ids[b, :len(x)] = torch.tensor(x); mask[b, :len(x)] = 1
        pos = [p for p in pos if p < len(x)]                      # units cut by the 8192 cap are dropped (never happens: per-unit budget)
        pb += [b] * len(pos); pi += pos; offs.append(o); o += len(pos)
    return ids.to(device), mask.to(device), torch.tensor(pb, device=device), torch.tensor(pi, device=device), offs
