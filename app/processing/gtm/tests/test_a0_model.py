import numpy as np
import pytest
from safetensors.numpy import load_file

from config.settings import ASSETS_DIR, SEEDS, TIERS
from tmc import assets
from tmc.classify.a0_model import A0Ensemble


@pytest.fixture(scope="module")
def model():
    return A0Ensemble()


@pytest.fixture(scope="module")
def E():
    X = np.random.default_rng(0).standard_normal((64, 1024)).astype(np.float32)
    return (X / np.linalg.norm(X, axis=1, keepdims=True)).astype(np.float16).astype(np.float32)


def reference_probs(E):
    """Independent numpy restatement of predict_a0.py: standardise, linear, softmax, mean over 5 seeds."""
    P = {t: 0 for t in TIERS}
    for s in SEEDS:
        w = load_file(str(ASSETS_DIR / "heads" / f"A0_s{s}_heads_all_tiers.safetensors"))
        for t in TIERS:
            z = ((E - w[f"{t}.mu"]) / w[f"{t}.sd"]) @ w[f"{t}.weight"].T + w[f"{t}.bias"]
            z = np.exp(z - z.max(1, keepdims=True))
            P[t] = P[t] + z / z.sum(1, keepdims=True) / len(SEEDS)
    return P


def test_probabilities_match_reference(model, E):
    P, R = model.probabilities(E), reference_probs(E)
    for t in TIERS:
        assert P[t].shape == R[t].shape
        np.testing.assert_allclose(P[t], R[t], atol=1e-5)
        np.testing.assert_allclose(P[t].sum(1), 1.0, atol=1e-5)


def test_decode_is_hierarchy_consistent(model, E):
    nodes, classes = assets.load_taxonomy()
    for r in model.predict(E):
        assert nodes[r["subtopic_id"]]["parent"] == r["category_id"]
        assert nodes[r["category_id"]]["parent"] == r["topic_id"]
        assert nodes[r["topic_id"]]["parent"] == r["domain_id"]
        assert r["top3"][0]["id"] == r["category_id"]
        ps = [x["p"] for x in r["top3"]]
        assert ps == sorted(ps, reverse=True)
        assert 0 <= r["category_margin"] <= r["category_confidence"] <= 1
        assert 0 < r["subtopic_confidence"] <= 1
        for t in ("domain", "topic", "subtopic"):
            assert r[f"head_{t}_id"] in classes[t] and 0 < r[f"head_{t}_conf"] <= 1


def test_category_is_argmax_and_chain_matches_predict_a0(model, E):
    P = model.probabilities(E)
    _, classes = assets.load_taxonomy()
    for j, r in enumerate(model.decode(P)):
        assert r["category_id"] == classes["category"][int(P["category"][j].argmax())]
        assert (r["topic_id"], r["domain_id"]) == assets.parent_chain(r["category_id"])


def test_subtopic_is_restricted_to_children_of_category(model):
    nodes, classes = assets.load_taxonomy()
    cats, subs = classes["category"], classes["subtopic"]
    c = "D01.T01.C01"
    outside = next(s for s in subs if nodes[s]["parent"] != c)
    child = [s for s in subs if nodes[s]["parent"] == c][-1]
    P = {t: np.full((1, len(classes[t])), 1e-6, dtype=np.float32) for t in TIERS}
    P["category"][0, cats.index(c)] = 0.9
    P["subtopic"][0, subs.index(outside)] = 0.8                 # unconstrained winner is outside the category
    P["subtopic"][0, subs.index(child)] = 0.1
    r = model.decode(P)[0]
    assert r["subtopic_id"] == child and abs(r["subtopic_confidence"] - 0.1) < 1e-6
    assert r["head_subtopic_id"] == outside                     # audit column keeps the raw head argmax


def test_refuses_altered_heads(tmp_path):
    import shutil
    shutil.copytree(ASSETS_DIR, tmp_path / "a")
    h = tmp_path / "a" / "heads" / "A0_s43_heads_all_tiers.safetensors"
    b = bytearray(h.read_bytes()); b[-1] ^= 0xFF; h.write_bytes(bytes(b))
    with pytest.raises(assets.AssetIntegrityError):
        A0Ensemble(tmp_path / "a")
