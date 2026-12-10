r"""Where the Discord scraper keeps its files.

The scraper lives under DISCORD_ROOT (utils/paths.py), e.g.

    social_media/discord/discord_scraper/logs/scrape_2026-11.log <- Logs page

(Keywords are no longer read from the scraper's keywords.json: they live in
monitor_targets, see discord_keyword_service.py.)

The search is confined to DISCORD_ROOT (and is skipped when that folder does
not exist). It never walks the whole project or filesystem.

Optional override (environment variable):
    DISCORD_LOG_DIR        folder (or single file) with the .log files
"""
import os
from functools import lru_cache
from pathlib import Path

from socialmon_backend.utils.paths import DISCORD_ROOT

SKIP_DIRS = {
    "node_modules", ".git", ".venv", "venv", "env", "__pycache__",
    "dist", "build", "site-packages", ".idea", ".vscode",
}
LOG_PATTERNS = ("scrape_*.log", "discord_audit*.log")
MAX_DEPTH = 4


def _walk(root: Path):
    """Depth-limited os.walk below `root`; yields nothing if it is missing."""
    if not root.is_dir():
        return
    base_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS]
        if len(Path(dirpath).parts) - base_depth >= MAX_DEPTH:
            dirnames[:] = []
        yield Path(dirpath), filenames


def _is_scraper_log(name: str) -> bool:
    n = name.lower()
    return n.endswith(".log") and (n.startswith("scrape_") or n.startswith("discord_audit"))


@lru_cache(maxsize=1)
def _find_log_dir() -> Path | None:
    hits = [d for d, files in _walk(DISCORD_ROOT) if any(_is_scraper_log(f) for f in files)]
    return min(hits, key=lambda p: len(str(p))) if hits else None


def log_dir() -> Path:
    env = os.getenv("DISCORD_LOG_DIR")
    if env:
        return Path(env).expanduser()
    default = DISCORD_ROOT / "discord_scraper" / "logs"
    if default.is_dir():          # logs/2026-10/..., logs/2026-11/... live below this
        return default
    found = _find_log_dir()
    return found if found else default


def log_files() -> list[Path]:
    target = log_dir()
    if target.is_file():
        return [target]
    if not target.is_dir():
        return []
    seen, files = set(), []
    for pattern in LOG_PATTERNS:
        for p in target.rglob(pattern):
            if p.is_file() and p not in seen:
                seen.add(p)
                files.append(p)
    return sorted(files, key=lambda p: p.name)
