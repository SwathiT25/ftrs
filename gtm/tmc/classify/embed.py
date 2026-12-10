"""Article embeddings for A0r inference.

Policy (fixed after the embedding parity test, reports/embedding_parity.md):
  1. primary  -- the `embedding` vector stored in OpenSearch. The heads were trained on exactly these vectors.
  2. fallback -- only for a doc with no usable stored vector: a fresh BAAI/bge-m3 dense CLS vector, L2-normalised,
                 on the training text format with max_seq_length 8192. This reproduces the stored vectors (cosine
                 median 1.000, min 0.993); the 1024-token recipe of predict_a0.py does not (p05 0.949) and is not used.

Both sources then get the training preprocessing: the training matrix held the stored vectors cast to float16 with
no re-normalisation (TM_Data/imbalance/build_real_dataset.py), so vectors are rounded through float16 and returned
as float32. Standardisation with each head's mu/sd happens in a0_model.
"""

import numpy as np

from config.settings import EMBED_DIM, EMBED_MODEL, FALLBACK_MAX_SEQ
from tmc import remote as _remote

SOURCE_STORED, SOURCE_FALLBACK = "opensearch", "8192_fallback"


def recipe_text(title, content):
    """Training text format: title + newline + content, both stripped."""
    return ((title or "").strip() + "\n" + (content or "").strip()).strip()


def as_training_dtype(v):
    return np.asarray(v, dtype=np.float32).astype(np.float16).astype(np.float32)


def stored_vector(doc):
    """The doc's stored vector, or None when it is absent or unusable (wrong length, non-finite, all zero)."""
    v = doc.get("embedding")
    if v is None:
        return None
    v = np.asarray(v, dtype=np.float32)
    if v.shape != (EMBED_DIM,) or not np.isfinite(v).all() or not np.any(v):
        return None
    return v


class FallbackEncoder:
    """bge-m3 at 8192 tokens, loaded on first use (most docs never need it)."""

    def __init__(self, device="auto", batch_size=2):
        self.device, self.batch_size, self._enc = device, batch_size, None

    def _load(self):
        import torch
        from sentence_transformers import SentenceTransformer
        dev = ("cuda" if torch.cuda.is_available() else "cpu") if self.device == "auto" else self.device
        enc = SentenceTransformer(EMBED_MODEL, device=dev)
        if dev.startswith("cuda"):
            enc.half()
        enc.max_seq_length = FALLBACK_MAX_SEQ
        if enc.max_seq_length != FALLBACK_MAX_SEQ:          # a silent cap would bring back the parity failure
            raise RuntimeError(f"encoder max_seq_length is {enc.max_seq_length}, need {FALLBACK_MAX_SEQ}")
        self.device, self._enc = dev, enc
        return enc

    @property
    def max_seq_length(self):
        if _remote.is_remote():                                    # hosted encoder: the server encodes at FALLBACK_MAX_SEQ
            return FALLBACK_MAX_SEQ
        return (self._enc or self._load()).max_seq_length

    def encode(self, texts):
        if _remote.is_remote():                                    # bge-m3 at 8192 tokens on the model server (same revision + weights digest as assets/hf_cache)
            E = _remote.embed(texts, max_len=FALLBACK_MAX_SEQ, chunk=max(1, self.batch_size * 4))
        else:
            enc = self._enc or self._load()
            E = enc.encode(texts, batch_size=self.batch_size, normalize_embeddings=True, show_progress_bar=False)
        E = np.asarray(E, dtype=np.float32)
        if E.shape != (len(texts), EMBED_DIM):
            raise RuntimeError(f"fallback encoder returned shape {E.shape}")
        return E


def embed_articles(docs, encoder=None):
    """Return (E float32 [n, 1024], sources list[str]) for docs carrying title/content/embedding."""
    E = np.zeros((len(docs), EMBED_DIM), dtype=np.float32)
    sources, need = [], []
    for i, d in enumerate(docs):
        v = stored_vector(d)
        if v is None:
            need.append(i)
            sources.append(SOURCE_FALLBACK)
        else:
            E[i] = v
            sources.append(SOURCE_STORED)
    if need:
        texts = [recipe_text(docs[i].get("title"), docs[i].get("content")) for i in need]
        if any(not t for t in texts):
            raise ValueError("a doc without a stored vector also has no text to encode")
        E[need] = (encoder or FallbackEncoder()).encode(texts)
    return as_training_dtype(E), sources
