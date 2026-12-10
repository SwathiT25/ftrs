"""Audit cross-index duplicates; archive redundant copies before guarded deletion.

Run audit first. Cleanup consumes that explicit candidate manifest, keeps the
later-ingested copy, and never deletes an index or changes an alias.
"""
import argparse
import gzip
import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from opensearch_ingestion import OpenSearchClient


def stamp():
    return datetime.now(ZoneInfo("Asia/Kolkata")).isoformat()


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument("mode", choices=("audit", "cleanup", "verify"))
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--source-table", choices=("scraped_articles", "scraped_articles_trusted"))
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    client = OpenSearchClient(os.environ["OPENSEARCH_URL"], "full-articles",
                              os.environ.get("OPENSEARCH_USER", "admin"),
                              os.environ["OPENSEARCH_PASSWORD"], verify_tls=False)
    session = client._session()

    def request(method, path, body=None):
        result = session.request(method, client.url + path, json=body,
                                 auth=client.auth, verify=False, timeout=120)
        result.raise_for_status()
        data = result.json()
        if data.get("error") or data.get("timed_out") or data.get("_shards", {}).get("failed", 0):
            raise RuntimeError(f"OpenSearch request failed: {data}")
        return data

    aliases = request("GET", "/_alias/full-articles")
    writers = [key for key, value in aliases.items()
               if value["aliases"]["full-articles"].get("is_write_index") is True]
    if len(writers) != 1 or len(aliases) != 2:
        raise RuntimeError("Expected exactly two indices with one explicit write index")
    newer = writers[0]
    older = next(key for key in aliases if key != newer)
    manifest = args.directory / "candidates.jsonl"
    summary_path = args.directory / "audit.json"

    def mget(index, ids, fields=None):
        path = f"/{index}/_mget"
        if fields is not None:
            path += "?_source=" + ",".join(fields)
        docs = request("POST", path, {"ids": ids}).get("docs")
        if not isinstance(docs, list) or len(docs) != len(ids):
            raise RuntimeError("Incomplete multi-get response")
        for expected, doc in zip(ids, docs):
            if doc.get("error") or doc.get("_id") != expected or type(doc.get("found")) is not bool:
                raise RuntimeError(f"Invalid multi-get result for {expected}")
        return docs

    if args.mode == "audit":
        counts = {"scanned": 0, "duplicates": 0, "same_hash": 0,
                  "changed_hash": 0, "identity_conflicts": 0, "by_source": {}}
        fields = ["article_id", "source_table", "url", "content_hash", "ingested_at"]
        scroll = None
        try:
            data = request("POST", f"/{newer}/_search?scroll=5m", {
                "size": 2000, "sort": ["_doc"], "_source": fields,
                "query": {"match_all": {}},
            })
            with manifest.open("x") as output:
                while True:
                    scroll = data.get("_scroll_id")
                    hits = data["hits"]["hits"]
                    if not hits:
                        break
                    old_docs = mget(older, [hit["_id"] for hit in hits], fields)
                    for new, old in zip(hits, old_docs):
                        counts["scanned"] += 1
                        if not old["found"]:
                            continue
                        ns, osrc = new["_source"], old["_source"]
                        if any(ns.get(key) != osrc.get(key) for key in ("article_id", "source_table", "url")):
                            counts["identity_conflicts"] += 1
                            continue
                        source = ns.get("source_table")
                        counts["duplicates"] += 1
                        counts["by_source"][source] = counts["by_source"].get(source, 0) + 1
                        same = bool(ns.get("content_hash")) and ns["content_hash"] == osrc.get("content_hash")
                        counts["same_hash" if same else "changed_hash"] += 1
                        output.write(json.dumps({"id": new["_id"], "older": older,
                                                 "newer": newer, "source": source}) + "\n")
                    if counts["scanned"] % 100000 == 0:
                        print(json.dumps({"at": stamp(), **counts}), flush=True)
                    data = request("POST", "/_search/scroll", {"scroll": "5m", "scroll_id": scroll})
        finally:
            if scroll:
                request("DELETE", "/_search/scroll", {"scroll_id": [scroll]})
        summary = {"at": stamp(), "older": older, "newer": newer, **counts}
        summary_path.write_text(json.dumps(summary, indent=2) + "\n")
        print(json.dumps(summary), flush=True)
        return

    audit = json.loads(summary_path.read_text())
    if audit["older"] != older or audit["newer"] != newer:
        raise RuntimeError("Alias topology changed since audit")
    if args.mode == "verify":
        counts = {"checked": 0, "duplicates_remaining": 0, "articles_missing": 0}
        ids = []

        def verify_batch():
            if not ids:
                return
            olds = mget(older, ids, ["article_id"])
            news = mget(newer, ids, ["article_id"])
            counts["checked"] += len(ids)
            counts["duplicates_remaining"] += sum(old["found"] and new["found"] for old, new in zip(olds, news))
            counts["articles_missing"] += sum(not old["found"] and not new["found"] for old, new in zip(olds, news))
            ids.clear()

        with manifest.open() as candidates:
            for line in candidates:
                ids.append(json.loads(line)["id"])
                if len(ids) >= 2000:
                    verify_batch()
            verify_batch()
        result = {"at": stamp(), **counts}
        (args.directory / "verification.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result), flush=True)
        if counts["duplicates_remaining"] or counts["articles_missing"]:
            raise RuntimeError("Cleanup verification requires attention")
        return
    counts = {"examined": 0, "deleted": 0, "skipped": 0}
    suffix = "-" + args.source_table if args.source_table else ""
    # Exclusive files prevent accidental reuse of an already-applied manifest.
    with manifest.open() as candidates, (args.directory / f"removed-documents{suffix}.jsonl.gz").open("xb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=1) as archive, (args.directory / f"deletion-results{suffix}.jsonl").open("x") as results:
            batch = []

            def flush():
                if not batch:
                    return
                ids = [row["id"] for row in batch]
                olds, news = mget(older, ids), mget(newer, ids)
                actions = []
                for old, new in zip(olds, news):
                    counts["examined"] += 1
                    if not old["found"] or not new["found"]:
                        counts["skipped"] += 1
                        continue
                    ns, osrc = new["_source"], old["_source"]
                    if any(ns.get(key) != osrc.get(key) for key in ("article_id", "source_table", "url")):
                        counts["skipped"] += 1
                        continue
                    try:
                        retained_time = datetime.fromisoformat(ns["ingested_at"].replace("Z", "+00:00"))
                        removed_time = datetime.fromisoformat(osrc["ingested_at"].replace("Z", "+00:00"))
                        remove_from, retain_in = older, newer
                        if retained_time < removed_time:
                            old, new = new, old
                            remove_from, retain_in = newer, older
                    except (KeyError, TypeError, ValueError):
                        counts["skipped"] += 1
                        continue
                    # Back up the complete old document, including its embedding.
                    archive.write((json.dumps({"archived_at": stamp(), "old": old,
                                               "retained_index": retain_in,
                                               "retained_version": new.get("_version")}) + "\n").encode())
                    actions.append({"delete": {"_index": remove_from, "_id": old["_id"],
                                               "if_seq_no": old["_seq_no"],
                                               "if_primary_term": old["_primary_term"]}})
                archive.flush()
                raw.flush()
                os.fsync(raw.fileno())
                if actions:
                    payload = "".join(json.dumps(action) + "\n" for action in actions)
                    response = session.post(client.url + "/_bulk", data=payload.encode(),
                                            headers={"Content-Type": "application/x-ndjson"},
                                            auth=client.auth, verify=False, timeout=120)
                    response.raise_for_status()
                    data = response.json()
                    items = data.get("items", [])
                    results.write(json.dumps({"at": stamp(), "response": data}) + "\n")
                    results.flush()
                    os.fsync(results.fileno())
                    if len(items) != len(actions):
                        raise RuntimeError("Incomplete delete response; inspect archive and results")
                    for action, item in zip(actions, items):
                        deleted = item.get("delete", {})
                        if deleted.get("_id") != action["delete"]["_id"] or deleted.get("status") != 200:
                            raise RuntimeError(f"Delete stopped: {item}")
                        counts["deleted"] += 1
                print(json.dumps({"at": stamp(), **counts}), flush=True)
                batch.clear()

            for line in candidates:
                candidate = json.loads(line)
                if args.source_table and candidate.get("source") != args.source_table:
                    continue
                batch.append(candidate)
                if len(batch) >= 500:
                    flush()
            flush()
    request("POST", f"/{older},{newer}/_refresh")
    (args.directory / f"cleanup{suffix}.json").write_text(json.dumps({"at": stamp(), **counts}, indent=2) + "\n")


if __name__ == "__main__":
    main()
