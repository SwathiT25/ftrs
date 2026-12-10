import shutil

import pytest

from config.settings import ASSETS_DIR, EXPECTED_TIER_COUNTS, SEEDS
from tmc import assets


def test_checksums_verify():
    exp = assets.verify_checksums()
    assert len(exp) == len(SEEDS) + 3


def test_tampered_head_is_detected(tmp_path):
    shutil.copytree(ASSETS_DIR, tmp_path / "a")
    head = tmp_path / "a" / "heads" / "A0_s42_heads_all_tiers.safetensors"
    b = bytearray(head.read_bytes())
    b[-1] ^= 0xFF
    head.write_bytes(bytes(b))
    with pytest.raises(assets.AssetIntegrityError, match="A0_s42"):
        assets.verify_checksums(tmp_path / "a")


def test_missing_manifest_entry_is_detected(tmp_path):
    shutil.copytree(ASSETS_DIR, tmp_path / "a")
    m = tmp_path / "a" / "CHECKSUMS.sha256"
    m.write_text("\n".join(l for l in m.read_text().splitlines() if "A0_s46" not in l) + "\n")
    with pytest.raises(assets.AssetIntegrityError, match="lacks entries"):
        assets.verify_checksums(tmp_path / "a")


def test_taxonomy_counts_and_order():
    nodes, classes = assets.load_taxonomy()
    assert {t: len(v) for t, v in classes.items()} == EXPECTED_TIER_COUNTS
    for ids in classes.values():
        assert ids == sorted(ids)
    assert "D00" in classes["domain"]
    assert {"D00.T01.C01", "D00.T01.C02"} <= set(classes["category"])


def test_category_prior_matches_taxonomy_order():
    pri = assets.load_category_prior()
    assert abs(sum(pri["prior"]) - 1.0) < 1e-3
    assert pri["tau"] == 0.25


def test_parent_chain():
    topic, domain = assets.parent_chain("D01.T01.C01")
    assert (topic, domain) == ("D01.T01", "D01")


def test_every_category_has_topic_and_domain_parent():
    nodes, classes = assets.load_taxonomy()
    for c in classes["category"]:
        t, d = assets.parent_chain(c)
        assert nodes[t]["tier"] == "topic" and nodes[d]["tier"] == "domain"


def test_head_shapes_match_taxonomy():
    shapes = assets.head_shapes()
    assert set(shapes) == set(SEEDS)
    assert shapes[42]["category.weight"] == (105, 1024)
    assert shapes[46]["subtopic.weight"] == (297, 1024)
