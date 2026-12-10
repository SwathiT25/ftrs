"""Regression coverage for reconciliation through a rollover alias."""
import unittest
from unittest.mock import Mock

from opensearch_ingestion import OpenSearchClient, OpenSearchError


def response(body):
    result = Mock()
    result.json.return_value = body
    return result


class ReconciliationTests(unittest.TestCase):
    def client(self):
        client = OpenSearchClient("https://example.invalid", "articles")
        client._local.session = Mock()
        return client, client._local.session

    def test_union_across_rollover_indices_and_only_missing_stays_missing(self):
        client, session = self.client()
        session.get.return_value = response({"articles-1": {}, "articles-2": {}})
        session.post.side_effect = [
            response({"docs": [{"_id": key, "found": key == "old"}
                               for key in ("old", "new", "missing")]}),
            response({"docs": [{"_id": key, "found": key == "new"}
                               for key in ("old", "new", "missing")]}),
        ]
        self.assertEqual(client.existing_doc_ids(["old", "new", "missing"]), {"old", "new"})
        urls = [call.args[0] for call in session.post.call_args_list]
        self.assertEqual(urls, ["https://example.invalid/articles-1/_mget?_source=false",
                                "https://example.invalid/articles-2/_mget?_source=false"])

    def test_per_document_errors_and_malformed_results_abort(self):
        invalid = [
            {"_id": "a", "error": {"type": "illegal_argument_exception"}},
            {"_id": "a"}, {"_id": "wrong", "found": True},
            {"_id": "a", "found": "false"}, None,
        ]
        for item in invalid:
            with self.subTest(item=item):
                client, session = self.client()
                client._read_indices = ("articles-1",)
                session.post.return_value = response({"docs": [item]})
                with self.assertRaises(OpenSearchError):
                    client.existing_doc_ids(["a"])

    def test_failed_second_index_does_not_return_partial_existence(self):
        client, session = self.client()
        client._read_indices = ("articles-1", "articles-2")
        session.post.side_effect = [response({"docs": [{"_id": "a", "found": True}]}),
                                    response({"docs": []})]
        with self.assertRaises(OpenSearchError):
            client.existing_doc_ids(["a"])

    def test_concrete_index_and_empty_input(self):
        client, session = self.client()
        self.assertEqual(client.existing_doc_ids([]), set())
        session.get.assert_not_called()
        client._read_indices = ("articles-1",)
        session.post.return_value = response({"docs": [{"_id": "a", "found": True}]})
        self.assertEqual(client.existing_doc_ids(["a"]), {"a"})


if __name__ == "__main__":
    unittest.main()
