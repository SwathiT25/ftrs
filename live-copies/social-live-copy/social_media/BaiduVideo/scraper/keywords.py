"""Loads the enabled keywords from PostgreSQL public.monitor_targets
(platform "baidu_video", target_type "keyword").

`group_name` is the keyword group (formerly the key of the JSON list, including the
Chinese "forums" / "extra_additions" lists); it becomes the video's `category`.
There is no file fallback: a DB problem raises TargetStoreError.
"""
import re
import sys
from pathlib import Path

_SOCIAL_MEDIA_ROOT = str(Path(__file__).resolve().parents[2])   # social_media/ -> target_store
if _SOCIAL_MEDIA_ROOT not in sys.path:
    sys.path.append(_SOCIAL_MEDIA_ROOT)     # append: BaiduVideo/utils must keep winning over social_media/utils

from target_store import load_target_rows  # noqa: E402

CJK = re.compile(r"[一-鿿]")


def _target_rows():
    return load_target_rows("baidu_video", "keyword")


def load_keywords(lang="both", group_filter=None, keyword_dir=None):
    # keyword_dir is kept for call compatibility; keywords no longer come from files.
    items, seen = [], set()
    for row in _target_rows():
        t = str(row["value"] or "").strip()
        if len(t) < 2:
            continue
        k = t.lower()
        if k in seen:
            continue
        seen.add(k)
        items.append({"keyword": t, "group": row["group_name"] or "general",
                      "lang": "zh" if CJK.search(t) else "en", "file": "monitor_targets"})
    if lang in ("zh", "en"):
        items = [i for i in items if i["lang"] == lang]
    if group_filter:
        g = group_filter.lower()
        items = [i for i in items if g in i["group"].lower()]
    items.sort(key=lambda i: i["lang"] != "zh")  # Chinese first (stable)
    return items
