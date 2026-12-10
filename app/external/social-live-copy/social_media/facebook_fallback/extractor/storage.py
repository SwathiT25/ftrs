"""Local JSON persistence. One record per post, one copy of every fact. Writes are atomic."""
from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from extractor.dedupe import canonical_media_key, record_id, text_fingerprint, unique_list
from extractor.timeparse import is_ts_warning, ts_rank
from extractor.schema import (
    clean_record, conform, dedupe_media_items, new_record, post_media, set_post_media, upgrade_record,
)

log = logging.getLogger("fbmonitor.storage")
SCHEMA_FILE = Path(__file__).resolve().parents[1] / "schema" / "consolidated_facebook_metadata_schema.json"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        os.replace(path, path.with_suffix(path.suffix + ".corrupt"))
        return default


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        last_error = None
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                last_error = None
                break
            except PermissionError as exc:
                last_error = exc
                if attempt == 4:
                    raise
                time.sleep(0.25 * (attempt + 1))
        if last_error is not None:
            raise last_error
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


# ------------------------------------------------------------------- merging
_REPLACE: set = set()      # keywords / ids / categories accumulate: the same post can be found by several keywords
_MEDIA_KEYS = ("attachments_type", "attachments_url", "attachments_captions", "media_items")


def _empty(v: Any) -> bool:
    return v is None or v == "" or v == []


def _union_by(old: list, new: list, key) -> list:
    out, index = list(old), {key(x): i for i, x in enumerate(old)}
    for item in new:
        k = key(item)
        if k in index:
            out[index[k]] = _merge(out[index[k]], item)
        else:
            index[k] = len(out)
            out.append(item)
    return out


def _merge(old: Any, new: Any, key: str | None = None) -> Any:
    """Merge fresh data into stored data without ever replacing a known value with nothing."""
    if _empty(new):
        return old
    if key in _REPLACE:
        return new
    if key in ("ingested_at", "id") and old:
        return old                                    # set once, never changes
    if key == "post_text":
        return new if len(new or "") > len(old or "") else old
    if key in {"reactions_count", "comments_count", "shares_count", "video_views_count"}:
        if isinstance(old, (int, float)) and isinstance(new, (int, float)):
            return max(old, new)
    if isinstance(old, dict) and isinstance(new, dict):
        if key == "extraction" and not new.get("detail_page_visited") and old.get("detail_page_visited"):
            return old                                # a feed-only pass must not erase detail results
        merged = dict(old)
        for k, v in new.items():
            merged[k] = _merge(old.get(k), v, k) if k in old else v
        return merged
    if isinstance(old, list) and isinstance(new, list):
        if key == "comments":
            return _union_by(old, new, lambda c: c.get("comment_id"))
        return unique_list(old + new, key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))
    return new


def merge_records(old: dict, new: dict) -> dict:
    o, n = {k: v for k, v in old.items() if k not in _MEDIA_KEYS}, {k: v for k, v in new.items() if k not in _MEDIA_KEYS}
    # A fresh detail-page extraction is tied to this record's canonical URL.
    # Prefer its post text even when it is shorter: retaining the longest
    # value can preserve a malformed DOM wrapper containing neighboring posts.
    if (n.get("extraction") or {}).get("detail_page_visited") and n.get("post_text"):
        o["post_text"] = n["post_text"]
    merged = _merge(o, n)
    items, _ = dedupe_media_items(post_media(old) + post_media(new))   # union of media, once per file
    set_post_media(merged, items)
    merged = conform(clean_record(merged))

    # timestamp: the best evidence wins (exact > estimated from "23h" > scrape-time fallback)
    ow, nw = old["extraction"]["warnings"], new["extraction"]["warnings"]
    chosen = new if ts_rank(new.get("timestamp"), nw) > ts_rank(old.get("timestamp"), ow) else old
    merged["timestamp"] = chosen.get("timestamp")
    others = unique_list([w for w in ow + nw if not is_ts_warning(w)])
    merged["extraction"]["warnings"] = (others + [w for w in chosen["extraction"]["warnings"] if is_ts_warning(w)])[-20:]
    if merged["extraction"].get("detail_page_visited"):
        merged["extraction"]["warnings"] = [
            w for w in merged["extraction"]["warnings"]
            if not w.startswith("detail failed: NameError: name 'parser' is not defined")
        ]
    return merged


def _fingerprint(rec: dict) -> str:
    r = json.loads(json.dumps(rec))
    r.get("extraction", {}).pop("updated_at", None)
    r.pop("scraped_at", None)
    return json.dumps(r, sort_keys=True, ensure_ascii=False)


# --------------------------------------------------------------------- store
class PostStore:
    """Keyed by (source_url, post_id); a second index on (source_url, text) catches the same post
    arriving under a different id/URL form, so it is merged instead of stored twice."""

    def __init__(self, path: Path, require_permalink: bool = False, initial_records: list[dict] | None = None):
        self.path = path
        self.require_permalink = require_permalink
        self._records: dict[tuple[str, str], dict] = {}
        self._by_text: dict[tuple[str, str], tuple[str, str]] = {}
        self.merged_on_load = 0
        for rec in (initial_records if initial_records is not None else read_json(path, [])):
            if isinstance(rec, dict):
                if self.require_permalink and not rec.get("url"):
                    self.merged_on_load += 1
                    continue
                if self.add(upgrade_record(rec), _loading=True) != "added":
                    self.merged_on_load += 1

    @staticmethod
    def _key(rec: dict) -> tuple[str, str]:
        return (rec.get("source_url") or "", rec.get("post_id") or rec.get("url") or "")

    @staticmethod
    def _text_key(rec: dict) -> tuple[str, str] | None:
        fp = text_fingerprint(rec.get("post_text"))
        return ((rec.get("source_url") or "", fp) if fp else None)

    def __len__(self) -> int:
        return len(self._records)

    def records(self) -> list[dict]:
        """Return the current deduplicated records in stable output order."""
        return sorted(self._records.values(),
                      key=lambda r: (r.get("timestamp") or r.get("scraped_at") or ""), reverse=True)

    def find(self, record: dict) -> dict | None:
        key = self._key(record)
        if key in self._records:
            return self._records[key]
        tk = self._text_key(record)
        if not tk:
            return None
        candidate = self._records.get(self._by_text.get(tk))
        if candidate and record.get("url") and candidate.get("url"):
            # Text is only a fallback dedupe key. Never merge two verified
            # Facebook URLs with different post IDs, or URL/text metadata can
            # be combined from separate posts.
            if (record.get("post_id") and candidate.get("post_id") and
                    record["post_id"] != candidate["post_id"]):
                return None
        return candidate

    def _locate(self, record: dict) -> tuple[str, str] | None:
        key = self._key(record)
        if key in self._records:
            return key
        tk = self._text_key(record)
        if not tk:
            return None
        candidate_key = self._by_text.get(tk)
        candidate = self._records.get(candidate_key) if candidate_key else None
        if candidate and record.get("url") and candidate.get("url"):
            # Exact post identity wins over text-only similarity.
            if (record.get("post_id") and candidate.get("post_id") and
                    record["post_id"] != candidate["post_id"]):
                return None
        return candidate_key

    def add(self, record: dict, _loading: bool = False) -> str:
        """Insert or merge. Returns 'added', 'updated' or 'unchanged'."""
        now = utc_now()
        record = conform(record)
        record["id"] = record["id"] or record_id(record["source_url"], record["post_id"])
        loc = self._locate(record)
        if loc is None:
            record["ingested_at"] = record["ingested_at"] or (record["scraped_at"] if _loading else now)
            key = self._key(record)
            self._records[key] = record
            tk = self._text_key(record)
            if tk:
                self._by_text[tk] = key
            return "added"

        existing = self._records[loc]
        before = _fingerprint(existing)
        # keep the real Facebook id if the stored one is only a text-hash fallback
        if str(existing.get("post_id", "")).startswith("text_") and not str(record.get("post_id", "")).startswith("text_"):
            existing["post_id"], existing["id"] = record["post_id"], record["id"]
        merged = merge_records(existing, record)
        merged["scraped_at"] = record["scraped_at"] or existing["scraped_at"]
        merged["ingested_at"] = existing["ingested_at"] or merged["ingested_at"]
        new_key = self._key(merged)
        if new_key != loc:
            del self._records[loc]
        self._records[new_key] = merged
        tk = self._text_key(merged)
        if tk:
            self._by_text[tk] = new_key
        return "unchanged" if _fingerprint(merged) == before else "updated"

    def save(self) -> None:
        atomic_write_json(self.path, self.records())

    def validate(self) -> list[str]:
        """Check every stored record against the consolidated JSON Schema. Returns error messages."""
        try:
            import jsonschema
        except ImportError:
            return []
        schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
        validator = jsonschema.Draft7Validator(schema)
        errors = []
        for rec in self._records.values():
            for err in validator.iter_errors(rec):
                errors.append(f"{rec.get('post_id')}: {'/'.join(map(str, err.path))}: {err.message}")
        return errors


class RunLog:
    """Appends one entry per run to extraction_log.json (keeps the last 200)."""

    def __init__(self, path: Path, max_entries: int = 200):
        self.path = path
        self.max_entries = max_entries
        self.entries: list[dict] = read_json(path, [])

    def append(self, entry: dict) -> None:
        self.entries.append(entry)
        self.entries = self.entries[-self.max_entries:]
        atomic_write_json(self.path, self.entries)
