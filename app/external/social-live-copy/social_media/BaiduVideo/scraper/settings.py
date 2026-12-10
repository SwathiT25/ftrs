"""Settings for the monitor: defaults here, overridden by config/config.json -> BAIDU_VIDEO."""
import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config" / "config.json"
KEYWORD_DIR = BASE_DIR / "keywords"          # every *.json in here is loaded
DATA_DIR = BASE_DIR / "data"
PENDING_DIR = DATA_DIR / "pending"           # per-run spool written by the workers
PROFILE_DIR = DATA_DIR / "browser_profile"   # keeps Baidu cookies (captcha solved once)
DEBUG_DIR = BASE_DIR / "debug"
LOG_DIR = BASE_DIR / "logs"

HAOKAN_SEARCH_URL = "https://haokan.baidu.com/web/search/page?query={q}"
BAIDU_VIDEO_URL = "https://www.baidu.com/sf/vsearch?pd=video&tn=vsearch&wd={q}&pn={pn}"
BLOCK_RESOURCES = {"image", "media", "font"}  # not needed, big speed-up

DEFAULTS = {
    "SOURCES": ["haokan"],                 # "haokan", "baidu" (video tab)
    "KEYWORD_LANG": "both",                # zh | en | both
    "WORKERS": 3,
    "HEADLESS": True,
    "RECENCY_WINDOW_HOURS": 24,
    "UNPARSEABLE_DATE_POLICY": "drop",     # drop | keep (keep = store videos whose time can't be read)
    "HAOKAN_SCROLLS": 3,
    "BAIDU_PAGES": 2,
    "DELAY_RANGE": [0.8, 1.8],
    "SETTLE_MS": 1500,
    "SCROLL_WAIT_MS": 800,
    "PAGE_TIMEOUT_MS": 25000,
    "RETRIES": 1,
    "MAX_CONSECUTIVE_CAPTCHAS": 3,
    "CAPTCHA_WAIT_SECONDS": 180,
    "OUTPUT_FILE": "baidu_video_posts.jsonl",
    "KEYWORDS_PER_RUN": 80,
    "LOG_RETENTION_MONTHS": 3,
    "LOG_LEVEL": "INFO",
}


def load_settings(path=None):
    cfg = dict(DEFAULTS)
    p = Path(path or CONFIG_PATH)
    if p.exists():
        with open(p, encoding="utf-8") as fh:
            cfg.update(json.load(fh).get("BAIDU_VIDEO", {}))
    cfg["DELAY_RANGE"] = tuple(cfg["DELAY_RANGE"])
    if str(cfg["UNPARSEABLE_DATE_POLICY"]).lower() not in ("keep", "drop"):
        raise ValueError("UNPARSEABLE_DATE_POLICY must be 'keep' or 'drop'")
    if str(cfg["KEYWORD_LANG"]) not in ("zh", "en", "both"):
        raise ValueError("KEYWORD_LANG must be zh, en or both")
    return cfg
