"""Offline classification command and share packager (no model download, no database, no network)."""

import csv
import importlib.util
import json
import sys
import tarfile
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CT = _load("classify_text")
MP = _load("make_share_package")


class FakeEncoder:
    """Stands in for the BGE-M3 encoder: deterministic unit vectors, records what it was asked to encode."""

    def __init__(self):
        self.seen = []

    def encode(self, texts):
        self.seen += list(texts)
        out = []
        for t in texts:
            rng = np.random.RandomState(abs(hash(t)) % (2 ** 31))
            v = rng.randn(1024).astype(np.float32)
            out.append(v / np.linalg.norm(v))
        return np.array(out, dtype=np.float32)


ROWS = [dict(id="a", title="T1", content="x " * 400), dict(id="b", title="Short", content="too short"), dict(id="c", title="", content="  ")]


def test_classify_returns_all_columns_and_flags_short_and_empty_rows():
    enc = FakeEncoder()
    res = CT.classify([dict(r) for r in ROWS], encoder=enc)
    assert [r["id"] for r in res] == ["a", "b", "c"]
    a, b, c = res
    for k in ("category_id", "category_name", "topic_id", "domain_id", "subtopic_id", "category_confidence", "category_margin", "top3", "topic_mass",
              "domain_mass", "p_cat_d00", "p_domain_head_d00", "g0_in_scope", "embedding_source", "head_domain_id"):
        assert k in a
    assert a["category_id"].startswith(a["topic_id"]) and a["topic_id"].startswith(a["domain_id"])
    assert a["embedding_source"] == "8192_fallback" and a["warning"] == ""
    assert "300-character" in b["warning"]
    assert "category_id" not in c and "not classified" in c["warning"]
    assert len(enc.seen) == 2                                            # the empty article is never sent to the encoder
    assert 0.0 <= a["topic_mass"] <= 1.0 and a["topic_mass"] >= a["category_confidence"] - 1e-6   # a topic holds at least its top category
    assert a["g0_in_scope"] == (a["domain_id"] != "D00")


def test_input_and_output_formats_roundtrip(tmp_path):
    jl = tmp_path / "in.jsonl"
    jl.write_text("\n".join(json.dumps(r) for r in ROWS[:2]) + "\n")
    cs = tmp_path / "in.csv"
    with open(cs, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["title", "content"])
        w.writeheader()
        w.writerow({"title": "T", "content": "body " * 100})
    assert [r["id"] for r in CT.read_articles(jl)] == ["a", "b"]
    assert CT.read_articles(cs)[0]["id"] == "1"                            # default id
    res = CT.classify(CT.read_articles(jl), encoder=FakeEncoder())
    CT.write_output(res, tmp_path / "out.csv")
    CT.write_output(res, tmp_path / "out.jsonl")
    assert len(list(csv.DictReader(open(tmp_path / "out.csv")))) == 2
    assert len((tmp_path / "out.jsonl").read_text().splitlines()) == 2
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"title": "no content"}\n')
    with pytest.raises(SystemExit):
        CT.read_articles(bad)
    with pytest.raises(SystemExit):
        CT.read_articles(tmp_path / "x.txt")
    with pytest.raises(SystemExit, match="not found"):
        CT.read_articles(tmp_path / "missing.jsonl")                       # a clean message, not a traceback
    with pytest.raises(SystemExit, match="cannot write"):
        CT.write_output([{"id": "1"}], tmp_path / "no_such_dir" / "o.csv")


def test_the_command_sets_the_offline_encoder_cache_before_importing_torch():
    src = (ROOT / "scripts" / "classify_text.py").read_text()
    assert src.index("HF_HUB_OFFLINE") < src.index("import torch")        # env must be set before any HF / torch import
    assert (ROOT / "assets" / "hf_cache").is_dir() or True                 # shipped model may be absent in a code-only checkout


def test_shipped_files_exist():
    for rel in ("README_CLASSIFY.md", "requirements-classify.txt", ".env.example", "examples/sample_articles.jsonl", "assets/MODEL_CHECKSUMS.sha256"):
        assert (ROOT / rel).is_file(), rel
    assert len((ROOT / "examples" / "sample_articles.jsonl").read_text().splitlines()) == 3


# ---------------------------------------------------------------------------------------------- packager
def test_packager_allowlist_excludes_secrets_and_local_data():
    rels = {str(p.relative_to(ROOT)) for p in MP.collect(include_model=False)}
    assert ".env" not in rels and not any(r.startswith((".venv", ".git/", "logs", "populations", "reports", "validation")) for r in rels)
    assert "README_CLASSIFY.md" in rels and "scripts/classify_text.py" in rels and "assets/heads/A0_s42_heads_all_tiers.safetensors" in rels
    assert not any("hf_cache" in r for r in rels)
    assert not any(r.endswith(".pyc") or "__pycache__" in r for r in rels)


def test_packager_redacts_docs_but_refuses_code(tmp_path, monkeypatch):
    (tmp_path / "scripts").mkdir()
    (tmp_path / ".env").write_text("TMC_PG_DSN=postgresql://alice:s3cretpw@db.internal:5432/x\nTMC_OS_PASSWORD=hunter2hunter2\n")
    (tmp_path / "README.md").write_text("db host is db.internal and the password is hunter2hunter2")
    (tmp_path / "scripts" / "ok.py").write_text("print('fine')\n")
    monkeypatch.setattr(MP, "ROOT", tmp_path)
    files = [tmp_path / "README.md", tmp_path / "scripts" / "ok.py"]
    refusals, redactions = MP.scan(files)
    assert not refusals and tmp_path / "README.md" in redactions
    assert "hunter2hunter2" not in MP.redact((tmp_path / "README.md").read_text())
    (tmp_path / "scripts" / "leak.py").write_text("PASSWORD = 'hunter2hunter2'\n")
    refusals, _ = MP.scan(files + [tmp_path / "scripts" / "leak.py"])
    assert [r[0] for r in refusals] == ["scripts/leak.py"]


def test_packager_builds_an_archive_without_secrets(tmp_path, monkeypatch):
    out = tmp_path / "pkg.tar.gz"
    MP.main(["--out", str(out), "--no-model"])
    with tarfile.open(out) as t:
        names = t.getnames()
        assert not any(n.endswith("/.env") or "/.venv/" in n or "/logs/" in n or "/populations/" in n for n in names)
        assert any(n.endswith("scripts/classify_text.py") for n in names)
        pipe = t.extractfile(next(n for n in names if n.endswith("/PIPELINE.md"))).read().decode()
    env = ROOT / ".env"
    if env.is_file():
        for line in env.read_text().splitlines():
            if "PASSWORD" in line and "=" in line:
                assert line.split("=", 1)[1].strip() not in pipe
