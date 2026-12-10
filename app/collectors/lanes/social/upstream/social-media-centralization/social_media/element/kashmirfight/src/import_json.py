"""Load the old JSON archives into the SQLite database.

  python src/import_json.py                      # default: all four files in project root
  python src/import_json.py a.json b.json        # first file keeps its ids, rest are merged

Nothing is overwritten: the first file is inserted as-is (ids preserved), later files are
merged with storage.merge_new (new rows appended, NULL fields of old rows completed).
all_media_and_links.json (a derived report) only fills missing media URLs / local paths.
Safe to re-run: duplicates are skipped by dedupe_key.
"""
import argparse
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import db
import storage

log = logging.getLogger("import_json")
DEFAULT_FILES = [
    "all_data.json",
    "all_data_json.bak",
    "kashmirfight_all_data_backup-20261108-001626.json",
    "all_media_and_links.json",
]


def read_file(path):
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(d, list):
        return d, None, []
    if "messages" in d:
        return d["messages"], d.get("room_name"), d.get("removed_duplicates", [])
    return [], None, []  # all_media_and_links.json handled separately


def prepare(rec, file_room):
    rec = dict(rec)
    if not rec.get("room_name") and not rec.get("room_id") and file_room:
        rec["room_name"] = file_room
    rec["links"] = rec.get("links") or []
    return rec


def enrich_from_media_report(data, report):
    by = {}
    for r in data["messages"]:
        by.setdefault((r.get("username"), r.get("timestamp"), r.get("media_filename")), []).append(r)
    filled = 0
    for kind in ("images", "videos", "audio"):
        for item in report.get(kind, []):
            for r in by.get((item.get("username"), item.get("timestamp"), item.get("media_filename")), []):
                for f in ("image_url", "video_url", "local_path"):
                    if storage._is_missing(r.get(f)) and not storage._is_missing(item.get(f)):
                        r[f] = item[f]; filled += 1
    return filled


URL_FIELDS = ("image_url", "video_url", "document_url", "source_url")


def _norm(v):
    return " ".join(str(v or "").split())


def drop_known(data, cands):
    """Remove candidates that are already in the database in an OLDER/less complete form.
    Same sender+time+content (filename/URL equal or one side empty) = same message.
    Same media URL as another row = duplicate (same rule clean_data.py uses).
    Fills the existing row's NULL fields from the candidate. Returns the really-new ones."""
    by_id, by_url = {}, {}
    for r in data["messages"]:
        by_id.setdefault((_norm(r.get("username")), _norm(r.get("timestamp")), _norm(r.get("message_content"))), []).append(r)
        for f in URL_FIELDS:
            if r.get(f):
                by_url[r[f]] = r
    used, new, skipped = set(), [], 0
    for c in cands:
        hit = None
        for f in URL_FIELDS:
            if c.get(f) and c[f] in by_url:
                hit = by_url[c[f]]; break
        if hit is None:
            for r in by_id.get((_norm(c.get("username")), _norm(c.get("timestamp")), _norm(c.get("message_content"))), []):
                if id(r) in used:
                    continue
                same_file = not (r.get("media_filename") and c.get("media_filename")) or r["media_filename"] == c["media_filename"]
                same_url = not any(r.get(f) and c.get(f) and r[f] != c[f] for f in URL_FIELDS)
                if same_file and same_url:
                    hit = r; break
        if hit is None:
            new.append(c); continue
        used.add(id(hit)); skipped += 1
        for f in storage.FILL_FIELDS + ["media_filename", "media_type", "poll_question", "time_text"]:
            if storage._is_missing(hit.get(f)) and not storage._is_missing(c.get(f)):
                hit[f] = c[f]
    return new, skipped


@db.tracked("import_json")
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    files = [Path(f) for f in args.files] or [ROOT / f for f in DEFAULT_FILES if (ROOT / f).exists()]

    data = storage.load_database(None, "KashmirFight")
    first = True
    for path in files:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and "images" in raw and "messages" not in raw:
            n = enrich_from_media_report(data, raw)
            log.info("%s: filled %d empty media fields", path.name, n)
            storage.save_database(None, data)
            continue
        msgs, file_room, removed = read_file(path)
        cands = [prepare(m, file_room) for m in msgs]
        before = len(data["messages"])
        if first and before == 0:
            for c in cands:                         # keep original ids
                c.setdefault("dedupe_key", storage.dedupe_key(c))
                if not c.get("dedupe_key"):
                    c["dedupe_key"] = storage.dedupe_key(c)
                data["messages"].append(c)
            added, enriched = len(cands), 0
        else:
            cands, matched = drop_known(data, cands)
            added, enriched = storage.merge_new(data, cands)
            enriched += matched
        first = False
        storage.save_database(None, data)
        if removed:
            conn = db.init_db()
            for r in removed:
                conn.execute(
                    "INSERT OR IGNORE INTO removed_duplicates(removed_id, kept_id, reason, duplicate_url, removed_record, run_id) "
                    "VALUES (?,?,?,?,?,?)",
                    (r.get("removed_id"), r.get("kept_id"), r.get("reason"), r.get("duplicate_url"),
                     json.dumps(r.get("removed_record"), ensure_ascii=False), db.current_run()))
            conn.commit(); conn.close()
        log.info("%s: %d records read, %d added, %d completed, %d removed_duplicates",
                 path.name, len(cands), added, enriched, len(removed))
    log.info("Import done. Total messages in database: %d", len(data["messages"]))


if __name__ == "__main__":
    main()