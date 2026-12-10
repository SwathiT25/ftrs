"""scripts/satp_index_sync.py: documents must match the shape already in satp-v1 (offline; no DB, no network)."""
import hashlib
import importlib.util
import sys
from datetime import date, datetime
from pathlib import Path

_spec = importlib.util.spec_from_file_location("satp_index_sync", Path(__file__).parents[1] / "scripts" / "satp_index_sync.py")
sync = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = sync      # dataclasses resolve their module through sys.modules
_spec.loader.exec_module(sync)
SPECS = {spec.table: spec for spec in sync.TABLES}


def test_terrorism_update_matches_the_indexed_shape():
    row = {"update_id": "31260", "update_date": "2009-02-18", "country": "Sri Lanka",
           "headline": "108 civilians killed", "summary": "The  SLA\r\n   launched", "url": "https://www.satp.org/x",
           "scraped_at": datetime(2026, 7, 27, 19, 28, 25, 759449)}
    doc_id, doc, text = sync.build_document(SPECS["satp_terrorism_updates"], row)
    assert doc_id == "terrorism_update-31260"
    assert text == "108 civilians killed The SLA launched"           # whitespace collapsed, title first
    assert doc["content_hash"] == hashlib.sha256(text.encode()).hexdigest()
    assert doc["content"] == row["summary"]                          # stored raw, only the hash/embedding text collapse
    assert (doc["source_id"], doc["event_date"], doc["scraped_at"]) == (31260, "2009-02-18", "2026-07-27T19:28:25.759449")
    assert doc["schema_version"] == "satp-v1" and doc["source_domain"] == "www.satp.org"


def test_incident_hash_equals_its_description_hash():
    description = "The NIA says a racket has spread."
    row = {"incident_id": "321", "incident_date": date(2016, 3, 11), "country": "Afghanistan", "description": description,
           "source_url": "https://www.satp.org/y", "scraped_at": datetime(2026, 7, 27),
           "description_hash": hashlib.sha256(description.encode()).hexdigest()}
    doc_id, doc, _ = sync.build_document(SPECS["satp_incidents"], row)
    assert doc_id == "incident-321" and doc["title"] is None and doc["event_date"] == "2016-03-11"
    assert doc["content_hash"] == doc["description_hash"]


def test_assessment_and_document_extras():
    _, doc, _ = sync.build_document(SPECS["satp_assessment"], {
        "assessment_id": "1", "country": "India", "year": "2000", "url": "u", "content": "c", "has_table": "False",
        "table_content": '{"rows": [1]}', "scraped_at": None})
    assert (doc["year"], doc["has_table"], doc["table_content"]) == (2000, False, {"rows": [1]})
    _, doc, text = sync.build_document(SPECS["satp_documents"], {
        "document_id": "1", "country": "Afghanistan", "document_title": "UNAMA Annual Report 2017", "text_content": None,
        "document_url": "u", "pdf_url": "p.pdf", "scraped_at": None})
    assert text == "UNAMA Annual Report 2017" and doc["content"] == "" and doc["pdf_url"] == "p.pdf"


def test_every_table_spec_names_a_distinct_doc_type():
    assert len({s.doc_type for s in sync.TABLES}) == len(sync.TABLES) == 6


def test_pause_waits_after_each_embedding_batch(monkeypatch):
    """--pause / SATP_EMBED_PAUSE throttles a shared embedder: one sleep per embedding batch, none when 0."""
    spec = SPECS["satp_terrorism_updates"]
    rows = [{"update_id": str(i), "update_date": "2026-12-01", "country": "India", "headline": f"h{i}", "summary": "s",
             "url": "u", "scraped_at": datetime(2026, 12, 1)} for i in range(70)]               # 70 texts -> 3 batches of 32

    class FakeOS:
        def watermark(self, table): return None
        def existing_hashes(self, ids): return {}
        def bulk(self, out): return len(out)

    class FakeEmbedder:
        def embed(self, texts): return [[0.0] for _ in texts]

    monkeypatch.setattr(sync, "rows", lambda conn, spec, since: iter(rows))
    sleeps = []
    monkeypatch.setattr(sync.time, "sleep", sleeps.append)
    monkeypatch.setattr(sync, "EMBED_PAUSE", 1.5)
    stats = sync.sync_table(None, FakeOS(), FakeEmbedder(), "bge-m3", spec, full=True, dry_run=False)
    assert stats["embedded"] == 70 and stats["written"] == 70 and sleeps == [1.5, 1.5, 1.5]
    sleeps.clear()
    monkeypatch.setattr(sync, "EMBED_PAUSE", 0.0)
    sync.sync_table(None, FakeOS(), FakeEmbedder(), "bge-m3", spec, full=True, dry_run=False)
    assert sleeps == []
