"""Weibo (review only): db_loader reads monitor_targets weibo/keyword - compare with config/keywords.json."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
sys.path.insert(0, str(SM_ROOT / "Weibo"))
from src.db_loader import load_keywords_from_db
ref = ref_json("Weibo/config/keywords.json")
ref = ref["keywords"] if isinstance(ref, dict) else ref
got = load_keywords_from_db()
check(f"rows loaded ({len(got)}; file {len(ref)})", len(got) == len(ref))
check("same keyword set", {g["keyword"] for g in got} == {r["keyword"] for r in ref})
en = [g for g in got if g["enabled"]]
print(f"NOTE scratch DB has {len(en)} enabled of {len(got)} weibo keywords (file: all {len(ref)} enabled)")
check("entries carry {id,keyword,enabled,startDate,endDate}", all(set(g) == {"id", "keyword", "enabled", "startDate", "endDate"} for g in got))
check("vocabulary: platform 'weibo' / target_type 'keyword'", "PLATFORM = \"weibo\"" in (SM_ROOT / "Weibo/src/db_loader.py").read_text() and "TARGET_TYPE = \"keyword\"" in (SM_ROOT / "Weibo/src/db_loader.py").read_text())
finish()
