"""Frozen A0r assets: integrity check and taxonomy loading. Inference-only -- nothing here trains or edits heads.

Class order contract (from the model's training code): column i of a tier's head is sorted(ids of that tier)[i].
"""

import hashlib
import json
from functools import lru_cache

from config.settings import ASSETS_DIR, EXPECTED_TIER_COUNTS, SEEDS, TIERS
from tmc import remote as _remote


class AssetIntegrityError(RuntimeError):
    pass


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_checksums(assets_dir=ASSETS_DIR):
    """Compare every file listed in CHECKSUMS.sha256 with disk. Returns {relpath: digest}; raises on any mismatch."""
    manifest = assets_dir / "CHECKSUMS.sha256"
    if not manifest.is_file():
        raise AssetIntegrityError(f"missing {manifest}")
    expected = {}
    for line in manifest.read_text().splitlines():
        if line.strip():
            digest, rel = line.split(None, 1)
            expected[rel.strip().lstrip("*")] = digest
    required = {f"heads/A0_s{s}_heads_all_tiers.safetensors" for s in SEEDS} | {
        "taxonomy_v41.json", "category_prior.json", "FROZEN_CONFIG.json"}
    missing = required - expected.keys()
    if missing:
        raise AssetIntegrityError(f"manifest lacks entries: {sorted(missing)}")
    bad = []
    remote = _remote.is_remote()
    if remote:                                                   # heads live on the model server: its digests must equal this manifest
        served = _remote.info()["head_checksums"]
        for rel, digest in expected.items():
            if rel.startswith("heads/") and served.get(rel) != digest:
                bad.append(f"{rel}: the model server serves a different head file")
    for rel, digest in expected.items():
        p = assets_dir / rel
        if remote and rel.startswith("heads/"):
            continue
        if rel.startswith("hf_cache/") or rel.startswith("models--"):
            continue
        if not p.is_file():
            bad.append(f"{rel}: missing")
        elif _sha256(p) != digest:
            bad.append(f"{rel}: checksum mismatch")
    if bad:
        raise AssetIntegrityError("; ".join(bad))
    return expected


@lru_cache(maxsize=1)
def load_taxonomy(assets_dir=ASSETS_DIR):
    """Return (nodes, classes) where classes[tier] is the sorted id list (the head column order)."""
    nodes = json.loads((assets_dir / "taxonomy_v41.json").read_text())["nodes"]
    classes = {t: sorted(k for k, v in nodes.items() if v["tier"] == t) for t in TIERS}
    counts = {t: len(v) for t, v in classes.items()}
    if counts != EXPECTED_TIER_COUNTS:
        raise AssetIntegrityError(f"taxonomy tier counts {counts} != {EXPECTED_TIER_COUNTS}")
    return nodes, classes


def load_category_prior(assets_dir=ASSETS_DIR):
    pri = json.loads((assets_dir / "category_prior.json").read_text())
    _, classes = load_taxonomy(assets_dir)
    if pri["category_ids"] != classes["category"]:
        raise AssetIntegrityError("category_prior.json order does not match sorted taxonomy category ids")
    return pri


def parent_chain(category_id, assets_dir=ASSETS_DIR):
    """(topic_id, domain_id) of a category -- the recommended topic/domain for a category prediction."""
    nodes, _ = load_taxonomy(assets_dir)
    topic = nodes[category_id]["parent"]
    return topic, nodes[topic]["parent"]


def head_shapes(assets_dir=ASSETS_DIR):
    """Read tensor shapes of every seed file (metadata only; no weights loaded into memory)."""
    if _remote.is_remote():                                      # heads are on the model server (verified there at load)
        return {}
    from safetensors import safe_open
    _, classes = load_taxonomy(assets_dir)
    out = {}
    for s in SEEDS:
        with safe_open(str(assets_dir / "heads" / f"A0_s{s}_heads_all_tiers.safetensors"), "pt") as f:
            shapes = {k: tuple(f.get_slice(k).get_shape()) for k in f.keys()}
        for t in TIERS:
            c = len(classes[t])
            want = {f"{t}.weight": (c, 1024), f"{t}.bias": (c,), f"{t}.mu": (1024,), f"{t}.sd": (1024,)}
            for k, shp in want.items():
                if shapes.get(k) != shp:
                    raise AssetIntegrityError(f"seed {s}: {k} has shape {shapes.get(k)}, expected {shp}")
        out[s] = shapes
    return out
