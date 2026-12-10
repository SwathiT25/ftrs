"""Where the Element collector keeps its files (kashmirfight.db, logs/, config/).

Finds the collector folder automatically so the dashboard does not depend on
ELEMENT_ROOT pointing at exactly the right level. Overrides (optional env vars):
  ELEMENT_DIR  = full path of the kashmirfight folder
  ELEMENT_DB   = full path of the SQLite file only

Expected layout:
  <social_media>/element/kashmirfight/kashmirfight.db
  <social_media>/element/kashmirfight/logs/run.log
  <social_media>/element/kashmirfight/config/rooms.json
"""
import os
from pathlib import Path

# every script name the collector has ever written to pipeline_runs.script
SCRAPER_SCRIPTS = ("main_collect", "collect.py", "collect")
SCRAPER_PIPELINE = "element_room_scraper"

_MARKERS = ("kashmirfight.db", "config/rooms.json", "logs/run.log")

# Last-resort guess (the developer machine layout). Only used if nothing else
# scores better, so it is harmless on other machines.
_KNOWN_LOCATIONS = (r"C:\Users\kabir\SM_Dev\social_media\element\kashmirfight",)


def read_text_file(path) -> str:
    """Read a text file whatever Windows saved it as.

    Handles UTF-8 with BOM (Notepad / PowerShell), UTF-16 (PowerShell `>` redirect)
    and cp1252. Never raises on bad bytes. The old code used plain utf-8, so a BOM in
    rooms.json made json.load fail and the Rooms page came up empty.
    """
    data = Path(path).read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    # UTF-16 without BOM: lots of NUL bytes
    if data[:200].count(b"\x00") > 20:
        for enc in ("utf-16-le", "utf-16-be"):
            text = data.decode(enc, errors="replace")
            if "20" in text[:40]:
                return text
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _candidates():
    env = os.getenv("ELEMENT_DIR")
    if env:
        yield Path(env)
    try:
        from socialmon_backend.utils.paths import ELEMENT_ROOT
        root = Path(ELEMENT_ROOT)
        yield root / "kashmirfight"
        yield root
        yield root.parent / "kashmirfight"
    except Exception:
        pass
    for parent in Path(__file__).resolve().parents:
        for name in ("element", "Element"):
            yield parent / name / "kashmirfight"
            yield parent / name
        yield parent / "kashmirfight"
    for known in _KNOWN_LOCATIONS:
        yield Path(known)


def _freshness(cand: Path) -> float:
    """Newest mtime among the marker files: breaks ties between two copies of the folder."""
    newest = 0.0
    for m in _MARKERS:
        p = cand / m
        try:
            if p.exists():
                newest = max(newest, p.stat().st_mtime)
        except OSError:
            pass
    return newest


def _resolve() -> Path:
    best, best_key, first_existing, seen = None, (0, 0.0), None, set()
    for cand in _candidates():
        key = str(cand).lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            if not cand.is_dir():
                continue
        except OSError:
            continue
        first_existing = first_existing or cand
        score = sum((cand / m).exists() for m in _MARKERS)
        rank = (score, _freshness(cand))        # most markers first, then freshest files
        if score and rank > best_key:
            best, best_key = cand, rank
    return best or first_existing or Path(__file__).resolve().parent.parent


ELEMENT_DIR = _resolve()
DB_FILE = Path(os.getenv("ELEMENT_DB") or ELEMENT_DIR / "kashmirfight.db")
LOG_DIR = ELEMENT_DIR / "logs"
CONFIG_FILE = ELEMENT_DIR / "config" / "rooms.json"

print(f"[Element] data folder: {ELEMENT_DIR}")


def describe() -> dict:
    log_files = []
    if LOG_DIR.exists():
        for p in sorted(LOG_DIR.glob("*.log*")):
            if p.is_file():
                log_files.append({"name": p.name, "bytes": p.stat().st_size})

    rooms_info = {"path": str(CONFIG_FILE), "exists": CONFIG_FILE.exists()}
    if CONFIG_FILE.exists():
        try:
            import json
            raw = json.loads(read_text_file(CONFIG_FILE))
            items = raw if isinstance(raw, list) else raw.get("rooms", [])
            rooms_info["rooms_in_file"] = len(items) if isinstance(items, list) else 0
        except Exception as exc:
            rooms_info["read_error"] = str(exc)

    return {
        "element_dir": str(ELEMENT_DIR),
        "database": {"path": str(DB_FILE), "exists": DB_FILE.exists()},
        "logs": {"dir": str(LOG_DIR), "exists": LOG_DIR.exists(), "files": log_files},
        "rooms_json": rooms_info,
    }