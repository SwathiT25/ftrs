"""BaiduTieba: forums + keywords from monitor_targets match zh_keywords.json (python3 test_targets.py)."""
import sys, os
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
import logging

SRC = SM_ROOT / "BaiduTieba" / "src" / "baidu_tieba_data.py"
REF_SRC = REF_ROOT / "BaiduTieba" / "src" / "baidu_tieba_data.py"
REF_KW = REF_ROOT / "BaiduTieba" / "config" / "zh_keywords.json"
import target_store

# old (file based) loaders from the live reference scraper, new (DB based) ones from the ported file
old = {"json": __import__("json"), "Path": Path, "KEYWORDS_PATH": REF_KW}
extract_funcs(REF_SRC, ["_flatten_keywords", "_read_keyword_file", "_load_forums", "_load_keywords",
                        "_load_keyword_groups"], old)
new = {"Path": Path, "load_targets": target_store.load_targets, "load_target_rows": target_store.load_target_rows,
       "TargetStoreError": target_store.TargetStoreError}
extract_funcs(SRC, ["_load_forums", "_load_keywords", "_load_keyword_groups"], new)

of, nf = old["_load_forums"](), new["_load_forums"]()
ok_, nk = old["_load_keywords"](), new["_load_keywords"]()
og, ng = old["_load_keyword_groups"](), new["_load_keyword_groups"]()
check("forums non-empty", len(nf) > 0)
check(f"forums identical set/count (file={len(of)} db={len(nf)})", set(of) == set(nf) and len(of) == len(nf))
check("forums same order", of == nf, "order differs")
# NOTE: the scratch DB was imported from a newer zh_keywords.json than the reference copy in
# Social_media2.0 (DB = the file's keywords PLUS ~427 more), so assert "file is a subset, same groups,
# same relative order" instead of equality.
print(f"NOTE keywords file={len(ok_)} db={len(nk)}")
check("every file keyword is in the DB result", set(ok_) <= set(nk), str(set(ok_) - set(nk)))
it = iter(nk)
check("relative order of the file keywords is preserved", all(any(x == y for y in it) for x in ok_))
check("keyword->group mapping identical for the file keywords", all(ng.get(k) == g for k, g in og.items()),
      str([(k, g, ng.get(k)) for k, g in og.items() if ng.get(k) != g][:5]))
check("no duplicate keywords (case-insensitive)", len({k.lower() for k in nk}) == len(nk))
check("no forum ends with the suffix 吧", not any(f.endswith("吧") for f in nf))

code = SRC.read_text(encoding="utf-8")
check("no zh_keywords.json read any more", "zh_keywords.json" not in code.replace("zh_keywords.json -> newest", "") or "KEYWORDS_PATH" not in code)
# fail closed: DB down -> TargetStoreError, keyword groups degrade to {} only for the optional category map
old_port = os.environ["DB_PORT"]; os.environ["DB_PORT"] = "1"
try:
    new["_load_keywords"](); raised = False
except target_store.TargetStoreError:
    raised = True
try:
    g = new["_load_keyword_groups"]()
finally:
    os.environ["DB_PORT"] = old_port
check("_load_keywords fails closed when the DB is unreachable", raised)
check("_load_keyword_groups returns {} (no file fallback) when the DB is unreachable", g == {})
finish()
