"""Download the media files referenced by scraped tweets."""
import logging
import re
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

log = logging.getLogger(__name__)

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"}
CT_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
          "image/gif": ".gif", "video/mp4": ".mp4"}


class MediaDownloader:
    def __init__(self, root: str = "downloads", retries: int = 2):
        self.root = Path(root)
        self.retries = retries

    def _ext(self, url: str, content_type: str = "") -> str:
        ext = Path(urlparse(url).path).suffix.lower()
        if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4"):
            return ext
        return CT_EXT.get(content_type.split(";")[0].strip(), ".bin")

    def _fetch(self, url: str, dest_stem: Path):
        """Returns the saved Path or None."""
        for attempt in range(self.retries + 1):
            try:
                req = urllib.request.Request(url, headers=UA)
                with urllib.request.urlopen(req, timeout=60) as r:
                    dest = dest_stem.with_suffix(self._ext(url, r.headers.get("Content-Type", "")))
                    tmp = dest.with_name(dest.name + ".part")
                    with open(tmp, "wb") as f:
                        while chunk := r.read(1 << 16):
                            f.write(chunk)
                    tmp.replace(dest)
                    return dest
            except Exception as e:
                log.warning("  download failed (%s) %s", type(e).__name__, url)
                time.sleep(1.5 * (attempt + 1))
        return None

    def download(self, tweets: list) -> int:
        """Saves to <root>/<author>/<tweet_id>/<n>.<ext>; sets media[i]['local_path']."""
        ok = 0
        for t in tweets:
            media = t.get("media") or []
            if not media:
                continue
            folder = self.root / re.sub(r"\W", "_", t["author_username"]) / t["id"]
            folder.mkdir(parents=True, exist_ok=True)
            for i, m in enumerate(media, 1):
                url = m.get("url")
                if not url:
                    continue
                if urlparse(url).path.endswith(".m3u8"):
                    log.warning("  %s: only an HLS playlist is available, skipping", t["id"])
                    continue
                existing = next(folder.glob(f"{i}.*"), None)
                if existing and existing.suffix != ".part":
                    m["local_path"] = str(existing)  # already downloaded
                    continue
                saved = self._fetch(url, folder / str(i))
                if saved:
                    m["local_path"] = str(saved)
                    ok += 1
        log.info("Downloaded %d media files to %s", ok, self.root)
        return ok
