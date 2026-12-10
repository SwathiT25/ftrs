"""Download images / videos of matching posts AND of their comments into a separate folder.

downloads/
  manifest.json                         <- what was saved, from which URL, for which post/comment
  posts/<NNN_source>/<post_key>/image_01.jpg, video_01.mp4 ...
  comments/<NNN_source>/<post_key>/<comment_key>/image_01.jpg ...

* every real file is saved once (signed-URL variants of the same picture are one file)
* identical content inside the same post/comment is saved once (sha256)
* re-runs skip files that already exist
* videos: the SD/HD file captured from the page is downloaded directly; optionally yt-dlp
  (config use_ytdlp_fallback) is used when no direct file was captured.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from extractor.dedupe import canonical_media_key, is_ui_asset
from extractor.schema import post_media
from extractor.storage import atomic_write_json, read_json

log = logging.getLogger("fbmonitor.download")

_EXT_BY_TYPE = {
    "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png", "image/gif": ".gif",
    "image/webp": ".webp", "image/avif": ".avif", "video/mp4": ".mp4", "video/webm": ".webm",
    "video/quicktime": ".mov",
}
_KNOWN_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".mp4", ".webm", ".mov"}


@dataclass
class FetchResult:
    ok: bool
    status: int | None = None
    content_type: str | None = None
    body: bytes | None = None
    error: str | None = None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def safe_key(value: str | None, limit: int = 40) -> str:
    """Filesystem-safe, short, still unique (hash suffix when truncated)."""
    value = value or "unknown"
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", value)
    if len(cleaned) <= limit and cleaned == value:
        return cleaned
    return cleaned[:limit].rstrip("._") + "_" + hashlib.sha1(value.encode("utf-8")).hexdigest()[:8]


def source_dir_name(rec: dict) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", rec.get("page_name") or "").strip("_")[:30]
    sid = rec.get("source_id")
    return f"{int(sid):03d}_{slug}".rstrip("_") if isinstance(sid, int) else (slug or "source")


def guess_ext(content_type: str | None, url: str, kind: str) -> str:
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in _EXT_BY_TYPE:
        return _EXT_BY_TYPE[ct]
    ext = os.path.splitext(urlparse(url).path)[1].lower()
    if ext in _KNOWN_EXT:
        return ".jpg" if ext == ".jpeg" else ext
    return ".mp4" if kind == "video" else ".jpg"


class MediaDownloader:
    def __init__(self, fetch: Callable[[str, int], FetchResult], root: Path, cfg: dict,
                 ytdlp: Callable[[str, Path, str], Path | None] | None = None):
        self.fetch = fetch
        self.root = Path(root)
        self.cfg = cfg
        self.ytdlp = ytdlp if ytdlp is not None else (self._ytdlp_default if cfg.get("use_ytdlp_fallback") else None)
        self.manifest_path = self.root / "manifest.json"
        self._manifest: dict[str, dict] = {e["key"]: e for e in read_json(self.manifest_path, [])}

    # ------------------------------------------------------------- planning
    def _max_bytes(self, kind: str) -> int:
        mb = self.cfg.get("max_video_mb", 300) if kind == "video" else self.cfg.get("max_image_mb", 25)
        return int(mb * 1024 * 1024)

    def _jobs(self, item: dict) -> list[dict]:
        """One job per real file of this media item."""
        t, url = item.get("type"), item.get("url")
        jobs = []
        if is_ui_asset(url):
            return jobs
        if t in ("image", "gif", "sticker") and url and url.startswith(("http://", "https://")):
            jobs.append({"kind": "image", "url": url})
        elif t == "video":
            files = item.get("video_files") or {}
            pref = self.cfg.get("video_quality", "sd")
            chosen = files.get(pref) or files.get("hd" if pref == "sd" else "sd")
            if chosen:
                jobs.append({"kind": "video", "url": chosen})
            elif self.ytdlp and url:
                jobs.append({"kind": "video_page", "url": url})
        if self.cfg.get("download_thumbnails") and item.get("thumbnail_url"):
            jobs.append({"kind": "thumbnail", "url": item["thumbnail_url"]})
        return jobs

    def plan(self, rec: dict) -> list[dict]:
        plan = []
        if self.cfg.get("download_post_media", True):
            for item in post_media(rec):
                plan.append({"scope": "post", "comment": None, "item": item})
        if self.cfg.get("download_comment_media", True):
            for c in rec.get("comments") or []:
                for item in c.get("media") or []:
                    plan.append({"scope": "comment", "comment": c, "item": item})
        return plan

    # -------------------------------------------------------------- doing it
    def _dest_dir(self, rec: dict, scope: str, comment: dict | None) -> Path:
        base = self.root / ("comments" if scope == "comment" else "posts")
        d = base / source_dir_name(rec) / safe_key(rec.get("post_id"))
        return d / safe_key(comment.get("comment_id")) if comment else d

    def _existing(self, directory: Path, stem: str) -> Path | None:
        for p in directory.glob(stem + ".*"):
            if p.is_file() and p.stat().st_size > 0:
                return p
        return None

    def download_for_record(self, rec: dict) -> dict:
        stats = {"downloaded": 0, "existing": 0, "duplicate": 0, "failed": 0, "skipped": 0, "bytes": 0}
        counters: dict[tuple, int] = {}
        hashes: dict[tuple, str] = {}
        seen_keys: set[str] = set()

        for entry in self.plan(rec):
            scope, comment, item = entry["scope"], entry["comment"], entry["item"]
            directory = self._dest_dir(rec, scope, comment)
            scope_id = (scope, comment["comment_id"] if comment else None)
            for job in self._jobs(item):
                canon = canonical_media_key(job["url"]) or job["url"]
                is_emoji = job["kind"] == "image" and "/emoji.php/" in job["url"]
                if is_emoji and not self.cfg.get("download_emojis", True):
                    continue
                mkey = f"emoji|{canon}" if is_emoji else f"{scope}|{rec['post_id']}|{scope_id[1]}|{canon}"
                if mkey in seen_keys:                      # same file listed twice in one record
                    stats["duplicate"] += 1
                    continue
                seen_keys.add(mkey)

                if is_emoji:                               # one shared copy per emoji, e.g. emojis/v9_tabc_2_16_1f600.png
                    n = 0
                    directory = self.root / "emojis"
                    tail = urlparse(job["url"]).path.split("/emoji.php/")[-1].rsplit(".", 1)[0]
                    stem = re.sub(r"[^A-Za-z0-9]+", "_", tail).strip("_") or "emoji"
                else:
                    counters[scope_id] = counters.get(scope_id, 0) + 1     # numbering is stable across re-runs
                    n = counters[scope_id]
                    stem = f"{'video' if job['kind'] in ('video', 'video_page') else job['kind']}_{n:02d}"

                known = self._manifest.get(mkey)
                if known and known["status"] in ("downloaded", "duplicate") and (self.root / known["file"]).exists():
                    stats["existing"] += 1
                    continue
                row = {"key": mkey, "scope": scope, "source_id": rec.get("source_id"), "page_name": rec.get("page_name"),
                       "post_id": rec.get("post_id"), "post_url": rec.get("url"),
                       "comment_id": comment["comment_id"] if comment else None, "media_index": n,
                       "type": item.get("type"), "url": job["url"], "file": None, "bytes": None,
                       "sha256": None, "content_type": None, "status": None, "error": None, "downloaded_at": None}

                found = self._existing(directory, stem)
                if found and not known:                     # file from an earlier run, manifest lost
                    row.update(file=found.relative_to(self.root).as_posix(), bytes=found.stat().st_size, status="downloaded")
                    stats["existing"] += 1
                else:
                    self._fetch_and_store(job, directory, stem, row, hashes, scope_id, stats)
                self._manifest[mkey] = row
        if self.cfg.get("download_media", True):
            atomic_write_json(self.manifest_path, list(self._manifest.values()))
        return stats

    def _fetch_and_store(self, job, directory, stem, row, hashes, scope_id, stats) -> None:
        kind = "video" if job["kind"] in ("video", "video_page") else "image"
        try:
            if job["kind"] == "video_page":
                path = self.ytdlp(job["url"], directory, stem) if self.ytdlp else None
                if not path:
                    raise RuntimeError("yt-dlp could not download this video")
                body = path.read_bytes()
                ctype, ext = None, path.suffix
                tmp_final = path
            else:
                res = self.fetch(job["url"], self._max_bytes(kind))
                if not res.ok or not res.body:
                    raise RuntimeError(res.error or f"HTTP {res.status}")
                body, ctype = res.body, res.content_type
                ext = guess_ext(ctype, job["url"], kind)
                tmp_final = None

            digest = hashlib.sha256(body).hexdigest()
            if (scope_id, digest) in hashes:                # identical bytes already saved for this post/comment
                if tmp_final:
                    tmp_final.unlink(missing_ok=True)
                row.update(status="duplicate", sha256=digest, bytes=len(body), file=hashes[(scope_id, digest)],
                           downloaded_at=_now())
                stats["duplicate"] += 1
                return
            directory.mkdir(parents=True, exist_ok=True)
            dest = directory / f"{stem}{ext}"
            if tmp_final is None:
                fd, tmp = tempfile.mkstemp(dir=directory, suffix=".part")
                with os.fdopen(fd, "wb") as fh:
                    fh.write(body)
                os.replace(tmp, dest)
            elif tmp_final != dest:
                os.replace(tmp_final, dest)
            rel = dest.relative_to(self.root).as_posix()
            hashes[(scope_id, digest)] = rel
            row.update(status="downloaded", file=rel, bytes=len(body), sha256=digest,
                       content_type=ctype, downloaded_at=_now())
            stats["downloaded"] += 1
            stats["bytes"] += len(body)
        except Exception as exc:
            row.update(status="failed", error=f"{type(exc).__name__}: {exc}"[:300])
            stats["failed"] += 1
            log.warning("    download failed (%s): %s", job["url"][:90], exc)

    def _ytdlp_default(self, page_url: str, directory: Path, stem: str) -> Path | None:
        try:
            import yt_dlp
        except ImportError:
            log.warning("yt-dlp is not installed (uv sync --extra video)")
            return None
        directory.mkdir(parents=True, exist_ok=True)
        opts = {"outtmpl": str(directory / f"{stem}.%(ext)s"), "quiet": True, "no_warnings": True,
                "noplaylist": True, "format": "best[ext=mp4]/best", "max_filesize": self._max_bytes("video")}
        with yt_dlp.YoutubeDL(opts) as y:
            info = y.extract_info(page_url, download=True)
            return Path(y.prepare_filename(info))
