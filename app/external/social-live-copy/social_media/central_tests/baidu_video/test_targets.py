"""BaiduVideo: scraper.keywords.load_keywords reads monitor_targets (baidu_video/keyword)."""
import sys, os, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
sys.path.insert(0, str(SM_ROOT / "BaiduVideo"))
import target_store
from scraper.keywords import load_keywords

import shutil, tempfile
# DATA GAP: the DB holds only the English keywords for baidu_video (426). The Chinese file
# (keywords_zh.json, 212 terms incl. forum names) is NOT in baidu_video/keyword (it exists only under
# baidu_tieba/*), so the comparison uses keywords_en.json and the gap is reported below.
REF_DIR = Path(tempfile.mkdtemp(prefix="bv_ref_kw_"))
shutil.copy(REF_ROOT / "BaiduVideo" / "keywords" / "keywords_en.json", REF_DIR)
shutil.copy(REF_ROOT / "BaiduVideo" / "keywords" / "keywords_zh.json", REF_DIR)
# old file loader (reference scraper), run against the reference keyword files
ref_ns = {"json": json, "re": __import__("re"), "Path": Path, "KEYWORD_DIR": REF_DIR}
src = (REF_ROOT / "BaiduVideo" / "scraper" / "keywords.py").read_text(encoding="utf-8")
src = src.replace("from scraper.settings import KEYWORD_DIR", "")
exec(compile(src, "ref_keywords.py", "exec"), ref_ns)
old = ref_ns["load_keywords"]()
new = load_keywords()
full = ref_json("BaiduVideo/keywords/keywords_zh.json")
zh_terms = {t.strip().lower() for v in full.values() if isinstance(v, list) for t in v if isinstance(t, str) and len(t.strip()) >= 2}
print(f"NOTE data gap: {len(zh_terms - {i['keyword'].lower() for i in new})} of {len(zh_terms)} terms of keywords_zh.json are not in baidu_video/keyword")
check(f"loaded keywords from DB ({len(new)})", len(new) > 0)
check(f"same count as keywords_en+zh.json (file={len(old)} db={len(new)})", len(old) == len(new))
check("same keyword set", {i["keyword"] for i in old} == {i["keyword"] for i in new})
check("same keyword -> group (category)", {i["keyword"]: i["group"] for i in old} == {i["keyword"]: i["group"] for i in new})
check("same keyword -> lang", {i["keyword"]: i["lang"] for i in old} == {i["keyword"]: i["lang"] for i in new})
# order: DB order is import order (English first, Chinese appended) - the loader still sorts Chinese first
check("Chinese terms sorted first", [i["lang"] for i in new] == sorted([i["lang"] for i in new], key=lambda l: l != "zh"))
check("dict shape {keyword,group,lang,file}", all(set(i) == {"keyword", "group", "lang", "file"} for i in new))
zh = load_keywords("zh"); en = load_keywords("en")
check("lang filter works", all(i["lang"] == "zh" for i in zh) and all(i["lang"] == "en" for i in en) and len(zh) + len(en) == len(new))
g = new[0]["group"]
check("group filter works", all(g.lower() in i["group"].lower() for i in load_keywords(group_filter=g)))
old_port = os.environ["DB_PORT"]; os.environ["DB_PORT"] = "1"
try:
    load_keywords(); ok = False
except target_store.TargetStoreError:
    ok = True
finally:
    os.environ["DB_PORT"] = old_port
check("fails closed (TargetStoreError) when the DB is unreachable", ok)
shutil.rmtree(REF_DIR, ignore_errors=True)
finish()
