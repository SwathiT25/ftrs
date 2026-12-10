import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import deduplicate_opensearch as dedup


def response(data):
    result = Mock()
    result.json.return_value = data
    return result


class DeduplicationTests(unittest.TestCase):
    def run_case(self, directory, new_found=True, delete_status=200, new_time=None):
        old_index, new_index = "articles-1", "articles-2"
        directory.joinpath("audit.json").write_text(json.dumps({"older": old_index, "newer": new_index}))
        directory.joinpath("candidates.jsonl").write_text(json.dumps({"id": "trusted-1"}) + "\n")
        source = {"article_id": 1, "source_table": "scraped_articles_trusted", "url": "https://example.org/a",
                  "ingested_at": "2026-10-27T12:00:00+05:30"}
        old = {"_id": "trusted-1", "found": True, "_source": source,
               "_seq_no": 12, "_primary_term": 3}
        new = {"_id": "trusted-1", "found": new_found, "_source": dict(source), "_version": 8,
               "_seq_no": 7, "_primary_term": 2}
        if new_time:
            new["_source"]["ingested_at"] = new_time
        session = Mock()
        session.request.side_effect = [
            response({old_index: {"aliases": {"full-articles": {"is_write_index": False}}},
                      new_index: {"aliases": {"full-articles": {"is_write_index": True}}}}),
            response({"docs": [old]}), response({"docs": [new]}), response({}),
        ]
        session.post.return_value = response({"items": [{"delete": {"_id": "trusted-1", "status": delete_status}}]})
        client = Mock(url="https://example.invalid", auth=None)
        client._session.return_value = session
        with patch.object(dedup, "OpenSearchClient", return_value=client), patch.dict(
            dedup.os.environ, {"OPENSEARCH_URL": client.url, "OPENSEARCH_PASSWORD": "test"}
        ), patch("sys.argv", ["dedup", "cleanup", "--directory", str(directory)]):
            if delete_status != 200:
                with self.assertRaises(RuntimeError):
                    dedup.main()
            else:
                dedup.main()
        return session, old

    def test_archive_full_old_document_and_delete_only_with_version_guard(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            session, old = self.run_case(directory)
            with gzip.open(directory / "removed-documents.jsonl.gz", "rt") as archive:
                self.assertEqual(json.loads(archive.readline())["old"], old)
            action = json.loads(session.post.call_args.kwargs["data"])
            self.assertEqual(action["delete"], {"_index": "articles-1", "_id": "trusted-1",
                                               "if_seq_no": 12, "if_primary_term": 3})

    def test_never_delete_if_retained_document_is_absent(self):
        with tempfile.TemporaryDirectory() as folder:
            session, _ = self.run_case(Path(folder), new_found=False)
            session.post.assert_not_called()

    def test_later_ingested_copy_wins_over_index_name(self):
        with tempfile.TemporaryDirectory() as folder:
            session, _ = self.run_case(Path(folder), new_time="2026-10-26T12:00:00+05:30")
            action = json.loads(session.post.call_args.kwargs["data"])
            self.assertEqual(action["delete"]["_index"], "articles-2")
            self.assertEqual(action["delete"]["if_seq_no"], 7)

    def test_concurrent_change_stops_cleanup_and_preserves_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            self.run_case(directory, delete_status=409)
            self.assertFalse((directory / "cleanup.json").exists())
            with gzip.open(directory / "removed-documents.jsonl.gz", "rt") as archive:
                self.assertEqual(json.loads(archive.readline())["old"]["_id"], "trusted-1")


if __name__ == "__main__":
    unittest.main()
