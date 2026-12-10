import os

import pytest

from tmc import db
from tmc.classify import input_identity as ii
from tmc.classify.embed import recipe_text
from tmc.ingest import source_plane as sp

UNICODE_SPACES = [" ", " ", "　", "\u0085", " ", " ", " ", " ", "\u001c", "\t", "\r\n", " "]


def test_input_hash_depends_only_on_title_and_body_not_on_any_timestamp():
    h = ii.classification_input_hash("Title", "Body text")
    assert h == ii.classification_input_hash("Title", "Body text")
    # nothing else (ingested_at, updated_at, ...) is an input of the function: the signature is the whole identity
    assert ii.classification_input_hash.__code__.co_varnames[:2] == ("title", "content")


def test_title_change_changes_the_hash_and_body_change_changes_it():
    base = ii.classification_input_hash("Title", "Body text")
    assert ii.classification_input_hash("Title 2", "Body text") != base
    assert ii.classification_input_hash("Title", "Body text!") != base
    assert ii.classification_input_hash("", "Body text") != base


def test_whitespace_only_differences_do_not_change_the_hash():
    base = ii.classification_input_hash("A  title", "one two\nthree")
    for sp_ in UNICODE_SPACES:
        assert ii.classification_input_hash(f"A{sp_}title", f"one{sp_}two\n three") == base, repr(sp_)
    assert ii.classification_input_hash("  A title  ", "one two three  \n") == base


def test_recipe_version_is_part_of_the_hash(monkeypatch):
    a = ii.classification_input_hash("T", "B")
    monkeypatch.setattr(ii, "RECIPE_VERSION", "r2")
    assert ii.classification_input_hash("T", "B") != a


def test_input_hash_from_parts_matches_the_full_function():
    assert ii.input_hash_from_parts("T x", sp.body_hash("B  y")) == ii.classification_input_hash("T x", "B y")


def test_config_id_changes_with_every_spec_field():
    spec = ii.inference_spec({"heads/a": "1" * 64}, encoder=dict(model_id="m", revision="r", weights=dict(file="f", sha256="2" * 64)))
    base = ii.inference_config_id(spec)
    assert base == ii.inference_config_id(dict(spec))                                   # deterministic
    for mutate in (lambda s: s.update(recipe_version="r9"), lambda s: s["encoder"].update(revision="r2"),
                   lambda s: s["encoder"]["weights"].update(sha256="3" * 64), lambda s: s.update(max_seq_length=1024),
                   lambda s: s.update(pooling="mean"), lambda s: s.update(dim=768), lambda s: s["heads"].update({"heads/a": "9" * 64}),
                   lambda s: s.update(taxonomy_version="v9"), lambda s: s.update(model_version="other")):
        s2 = ii.json.loads(ii.canonical_json(spec))
        mutate(s2)
        assert ii.inference_config_id(s2) != base


def test_provenance_records_declared_fields_for_stored_vectors_and_encoder_for_fresh():
    p = ii.provenance("opensearch", doc=dict(embedding_model="bge-m3", embedding_truncated=False, ingest_version="1.2.0"))
    assert p["declared"]["ingest_version"] == "1.2.0" and "encoder" not in p
    q = ii.provenance("8192_fallback", encoder=dict(model_id="m", revision="r"))
    assert q["encoder"]["revision"] == "r"


# ------------------------------------------------------------------ live (read-only SELECTs only)
@pytest.mark.live_db
def test_sql_hash_equals_python_hash_incl_unicode_whitespace(dsn):
    samples = ["plain body", "  padded\n\n text  ", "nbsp in middle", "tab\tand\r\nnewline", "ideographic　space", "", "ünïcödé  é\u0085x"]
    titles = ["T", " a  b ", "x y", "", "t t", "t", "tt"]
    rows = db.fetch(dsn, "SELECT t.i, " + sp.body_hash_sql("t.b") + " AS bh, " + ii.input_hash_sql("t.ti", "t.b") + " AS ih FROM "
                    "(SELECT * FROM unnest(%s::text[], %s::text[], %s::int[]) AS u(b, ti, i)) t ORDER BY t.i",
                    (samples, titles, list(range(len(samples)))))
    for r in rows:
        b, ti = samples[r["i"]], titles[r["i"]]
        assert r["bh"] == sp.body_hash(b), repr(b)
        assert r["ih"] == ii.classification_input_hash(ti, b), (repr(ti), repr(b))


def test_ascii_only_whitespace_regex_would_not_be_equivalent():
    """documents why the Unicode class is mandatory: an ASCII-only class differs from str.split() on NBSP"""
    import re
    ascii_only = lambda s: re.sub(r"[ \t\n\r\f\v]+", " ", s).strip()
    assert ascii_only("a b") != " ".join("a b".split())
    assert sp.WS_CLASS.count("\\u") >= 10


def test_ws_class_matches_python_isspace_exactly():
    import re
    cls = re.compile(sp.WS_CLASS.replace("\\u", "\\u"))
    for c in range(0x10000):
        assert bool(cls.match(chr(c))) == chr(c).isspace(), hex(c)


def test_encoder_identity_resolves_revision_and_weights_or_fails_closed(monkeypatch):
    import glob
    cached = bool(glob.glob(os.path.expanduser("~/.cache/huggingface/hub/models--BAAI--bge-m3/snapshots/*")))
    if not cached:
        pytest.skip("bge-m3 is not in the local Hugging Face cache")
    e = ii.encoder_identity()                                     # cached on disk: a failure here is a real defect, never a skip
    assert len(e["revision"]) == 40 and len(e["weights"]["sha256"]) == 64
    monkeypatch.setattr("huggingface_hub.snapshot_download", lambda *a, **k: (_ for _ in ()).throw(OSError("offline, not cached")))
    with pytest.raises(ii.ConfigError):
        ii.encoder_identity("BAAI/not-cached")


# ------------------------------------------------------------------ tokenizer guard: exact text vs collapsed text
def _tokenizer():
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    try:
        from transformers import AutoTokenizer
        from config.settings import EMBED_MODEL
        return AutoTokenizer.from_pretrained(EMBED_MODEL, local_files_only=True)
    except Exception:
        pytest.skip("bge-m3 tokenizer not cached locally")


def test_tokenizer_ignores_whitespace_runs_on_synthetic_text():
    tok = _tokenizer()
    base = "Dhaka police said the protest was peaceful. Officials denied it."
    ids = tok(recipe_text("Headline here", base), truncation=True, max_length=8192)["input_ids"]
    for sp_ in ["  ", "\t", "\n\n", " ", "　", " \r\n "]:
        text = base.replace(" ", sp_)
        assert tok(recipe_text("Headline here", text), truncation=True, max_length=8192)["input_ids"] == ids, repr(sp_)


@pytest.mark.live_db
def test_tokenizer_identity_on_real_documents_guard(dsn):
    """the guard QA runs every time: exact text and whitespace-collapsed text give identical token ids"""
    tok = _tokenizer()
    rows = db.fetch(dsn, "SELECT article_title AS t, article_content AS c FROM raw.scraped_articles_trusted WHERE id % 900 = 0 LIMIT 120")
    assert rows
    differing = 0
    for r in rows:
        exact, collapsed = recipe_text(r["t"], r["c"]), recipe_text(sp.collapse(r["t"]), sp.collapse(r["c"]))
        differing += exact != collapsed
        assert tok(exact, truncation=True, max_length=8192)["input_ids"] == tok(collapsed, truncation=True, max_length=8192)["input_ids"]
    assert differing > 0, "the sample must contain documents whose raw whitespace differs, or the guard proves nothing"


def test_weights_digest_is_the_content_hash_not_the_blob_name(tmp_path, monkeypatch):
    """regression: a cache that names blobs by another hash must not leak that name into the config identity"""
    import hashlib
    snap = tmp_path / "snapshots" / "a"
    snap.mkdir(parents=True)
    blob = tmp_path / "blobs"
    blob.mkdir()
    real = blob / ("f" * 64)                                       # a well-formed 64-hex name that is NOT the content hash
    real.write_bytes(b"weights-bytes")
    (snap / "pytorch_model.bin").symlink_to(real)
    monkeypatch.setattr("huggingface_hub.snapshot_download", lambda *a, **k: str(snap))
    e = ii.encoder_identity("any/model")
    assert e["weights"]["sha256"] == hashlib.sha256(b"weights-bytes").hexdigest() != "f" * 64
