import sys
import types

import numpy as np
import pytest

from config import settings
from tmc.classify import embed


class FakeEncoder:
    def __init__(self):
        self.calls = []

    def encode(self, texts):
        self.calls.append(list(texts))
        E = np.full((len(texts), settings.EMBED_DIM), 0.5, dtype=np.float32)
        return E / np.linalg.norm(E, axis=1, keepdims=True)


def unit(seed):
    v = np.random.default_rng(seed).standard_normal(settings.EMBED_DIM).astype(np.float32)
    return v / np.linalg.norm(v)


def test_policy_constants():
    assert settings.FALLBACK_MAX_SEQ == 8192
    assert settings.EMBED_SOURCES == (embed.SOURCE_STORED, embed.SOURCE_FALLBACK) == ("opensearch", "8192_fallback")
    assert not hasattr(settings, "MAX_SEQ")             # the 1024-token recipe constant is gone


def test_stored_vector_is_primary_and_not_reencoded():
    v = unit(1)
    enc = FakeEncoder()
    E, src = embed.embed_articles([{"title": "t", "content": "c", "embedding": v.tolist()}], encoder=enc)
    assert src == ["opensearch"] and enc.calls == []
    np.testing.assert_array_equal(E[0], v.astype(np.float16).astype(np.float32))   # training preprocessing


def test_stored_vector_is_not_renormalised():
    v = unit(2) * 0.95                                   # stored norms go down to ~0.92 in training data
    E, _ = embed.embed_articles([{"title": "t", "content": "c", "embedding": v.tolist()}], encoder=FakeEncoder())
    assert abs(np.linalg.norm(E[0]) - 0.95) < 1e-3


@pytest.mark.parametrize("bad", [None, [], [0.0] * settings.EMBED_DIM, [0.1] * 768, [float("nan")] * settings.EMBED_DIM])
def test_missing_or_unusable_vector_falls_back(bad):
    enc = FakeEncoder()
    doc = {"title": " Title ", "content": " body ", "embedding": bad}
    E, src = embed.embed_articles([doc], encoder=enc)
    assert src == ["8192_fallback"]
    assert enc.calls == [["Title\nbody"]]                # training text format
    assert E.shape == (1, settings.EMBED_DIM) and np.isfinite(E).all()


def test_mixed_batch_keeps_order_and_encodes_only_missing():
    v0, v2 = unit(3), unit(4)
    docs = [{"title": "a", "content": "x", "embedding": v0.tolist()},
            {"title": "b", "content": "y"},
            {"title": "c", "content": "z", "embedding": v2.tolist()}]
    enc = FakeEncoder()
    E, src = embed.embed_articles(docs, encoder=enc)
    assert src == ["opensearch", "8192_fallback", "opensearch"]
    assert enc.calls == [["b\ny"]]
    assert np.allclose(E[0], v0, atol=1e-3) and np.allclose(E[2], v2, atol=1e-3)


def test_fallback_without_text_is_an_error():
    with pytest.raises(ValueError):
        embed.embed_articles([{"title": "", "content": ""}], encoder=FakeEncoder())


def _fake_st(monkeypatch, cap=None):
    class FakeST:
        def __init__(self, name, device):
            self.name, self._max = name, 512

        @property
        def max_seq_length(self):
            return self._max

        @max_seq_length.setter
        def max_seq_length(self, v):
            self._max = min(v, cap) if cap else v

        def half(self):
            return self

        def encode(self, texts, batch_size, normalize_embeddings, show_progress_bar):
            assert normalize_embeddings
            return np.ones((len(texts), settings.EMBED_DIM), dtype=np.float32) / np.sqrt(settings.EMBED_DIM)

    monkeypatch.setitem(sys.modules, "sentence_transformers", types.SimpleNamespace(SentenceTransformer=FakeST))


def test_fallback_encoder_uses_8192_tokens(monkeypatch):
    _fake_st(monkeypatch)
    enc = embed.FallbackEncoder(device="cpu")
    assert enc.max_seq_length == 8192
    assert enc._enc.name == settings.EMBED_MODEL
    assert enc.encode(["a", "b"]).shape == (2, settings.EMBED_DIM)


def test_fallback_encoder_refuses_a_silent_cap(monkeypatch):
    _fake_st(monkeypatch, cap=1024)
    with pytest.raises(RuntimeError, match="8192"):
        embed.FallbackEncoder(device="cpu").encode(["a"])
