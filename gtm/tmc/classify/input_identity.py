"""Classification input identity and inference configuration identity.

classification_input_hash
    sha256 of  "<recipe_version>|<collapse(title)>|<body_hash>"  where collapse() is " ".join(text.split()) and body_hash is
    the writer's own content_hash (sha256 of the whitespace-collapsed body). The classifier text is
    embed.recipe_text(title, content) = title.strip() + "\\n" + content.strip(); the bge-m3 tokenizer (XLMRobertaTokenizer)
    maps runs of whitespace to the same tokens, so the collapsed form is exact in TOKEN space (verified on 500 documents,
    367 of them differing in raw whitespace, and on four whitespace perturbations; tests/test_input_identity.py re-checks it).
    It is computable from light fields (title + content_hash) and in SQL, so no body has to be transferred to compare it.

inference_config_id
    sha256 of the canonical JSON of everything that changes what a stored label MEANS: recipe version, embedding model id,
    revision and weights hash, max sequence length, pooling, normalisation, dtype round trip, dimension, classifier
    model_version, taxonomy_version and the head-file digests. A label is reusable only if its config id is registered as
    active or compatible (tmc.inference_config_state); equality is the default policy.
"""

import functools
import hashlib
import json
import os
import re
from pathlib import Path

from config.settings import EMBED_DIM, EMBED_MODEL, FALLBACK_MAX_SEQ, MODEL_VERSION, TAXONOMY_VERSION
from tmc.ingest.source_plane import body_hash, collapse, collapse_sql, sha256_hex_sql, body_hash_sql

RECIPE_VERSION = "r1"
LEGACY_CONFIG_ID = "legacy-A0r-stored-v1"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class ConfigError(RuntimeError):
    pass


def input_hash_from_parts(title, body_hash_hex):
    return hashlib.sha256(f"{RECIPE_VERSION}|{collapse(title)}|{body_hash_hex}".encode("utf-8")).hexdigest()


def classification_input_hash(title, content):
    return input_hash_from_parts(title, body_hash(content))


def input_hash_sql(title_col="article_title", content_col="article_content"):
    """SQL expression equal to classification_input_hash(title, content)"""
    return sha256_hex_sql(f"'{RECIPE_VERSION}|' || {collapse_sql(title_col)} || '|' || {body_hash_sql(content_col)}")


def canonical_json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


@functools.lru_cache(maxsize=8)
def _file_sha256(path):
    """sha256 of a weights file read in 8 MiB chunks (about 2 s for 2.2 GB when cached by the OS); cached per process"""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def encoder_identity(model_id=EMBED_MODEL):
    """revision and weights digest of the LOCAL encoder snapshot. Fails closed: no revision means no regeneration."""
    from tmc import remote as _remote
    if _remote.is_remote():                                        # the model server's bge-m3 snapshot (revision + weights digest), same structure as below
        return _remote.info()["encoder"]
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    try:
        from huggingface_hub import snapshot_download
        snap = Path(snapshot_download(model_id, local_files_only=True))
    except Exception as exc:                                       # not cached, offline, library missing: refuse
        raise ConfigError(f"cannot resolve the local revision of {model_id}: {exc!r}") from exc
    weights = None
    for name in ("model.safetensors", "pytorch_model.bin"):
        f = snap / name
        if f.exists():
            # the blob NAME is not trusted as a digest (a Hugging Face xet cache names blobs by another hash): hash the content
            weights = dict(file=name, sha256=_file_sha256(str(f.resolve())))
            break
    if weights is None or weights["sha256"] is None:
        raise ConfigError(f"cannot establish the weights digest of {model_id} in {snap}")
    return dict(model_id=model_id, revision=snap.name, weights=weights)


def inference_spec(head_checksums, encoder=None):
    """the full, human-readable configuration (stored in tmc.inference_config.spec); head_checksums = assets.verify_checksums()"""
    enc = encoder or encoder_identity()
    return dict(
        recipe_version=RECIPE_VERSION, model_version=MODEL_VERSION, taxonomy_version=TAXONOMY_VERSION,
        encoder=enc, max_seq_length=FALLBACK_MAX_SEQ, dim=EMBED_DIM, pooling="cls", normalise="l2", dtype_roundtrip="float16",
        heads={k: v for k, v in sorted(head_checksums.items())})


def inference_config_id(spec):
    return hashlib.sha256(canonical_json(spec).encode("utf-8")).hexdigest()


def provenance(source, doc=None, encoder=None):
    """embedding provenance stored per label: what produced the vector the classifier read"""
    p = dict(source=source, dim=EMBED_DIM, max_seq_length=FALLBACK_MAX_SEQ)
    if source == "opensearch":
        d = doc or {}
        p.update(declared=dict(embedding_model=d.get("embedding_model"), embedding_truncated=d.get("embedding_truncated"),
                               ingest_version=d.get("ingest_version")))
    else:
        p["encoder"] = encoder or encoder_identity()
    return p
