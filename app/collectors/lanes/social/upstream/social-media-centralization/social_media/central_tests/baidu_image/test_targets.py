"""BaiduImage: run.load_keywords reads monitor_targets (baidu_image/keyword) like config/keywords.json did."""
import sys, os, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
import target_store

sys.path.insert(0, str(SM_ROOT / "BaiduImage"))
import run as bi_run

# old loader from the reference run.py, pointed at the reference config dir
ns = {"json": json, "CONFIG_DIR": REF_ROOT / "BaiduImage" / "config"}
extract_funcs(REF_ROOT / "BaiduImage" / "run.py", ["load_keywords"], ns)
old, new = ns["load_keywords"](), bi_run.load_keywords()
check(f"loaded {len(new)} keywords", len(new) > 0)
check(f"same count (file={len(old)} db={len(new)})", len(old) == len(new))
check("same (keyword, category) pairs", set(old) == set(new))
check("same order", old == new)
cat = new[0][1]
of, nf = ns["load_keywords"](cat[:5]), bi_run.load_keywords(cat[:5])
check("category filter identical", of == nf and len(nf) > 0)
check("config/keywords.json no longer read", 'keywords.json").read_text' not in Path(bi_run.__file__).read_text())
os.environ["DB_PORT"] = "1"
try:
    bi_run.load_keywords(); ok = False
except target_store.TargetStoreError:
    ok = True
check("fails closed when the DB is unreachable", ok)
finish()
