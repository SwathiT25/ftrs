"""Discord: keyword groups (Matcher) and known servers come from monitor_targets."""
import sys, os, json, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
from unittest.mock import MagicMock
sys.modules.setdefault("playwright", MagicMock()); sys.modules.setdefault("playwright.async_api", MagicMock())
D = SM_ROOT / "discord_scraper" / "discord_scraper"
sys.path.insert(0, str(D))
import target_store
from dscrape.common import load_keyword_groups, load_server_rows
from dscrape.matcher import Matcher
import scrape

REFD = REF_ROOT / "discord_scraper" / "discord_scraper" / "config"
ref_kw = json.loads((REFD / "keywords.json").read_text(encoding="utf-8-sig"))
groups = load_keyword_groups()
check(f"groups loaded ({len(groups)} groups, {sum(map(len, groups.values()))} keywords)", len(groups) > 0)
check("same group names", set(groups) == set(ref_kw), str(set(groups) ^ set(ref_kw)))
# NOTE: tools/import_config_targets.py de-duplicates on (platform,type,lower(value)) ACROSS groups, so a term
# listed in several groups of keywords.json only lives in the first group in the DB. Everything else must match.
def subseq(small, big):
    it = iter(big); return all(any(x == y for y in it) for x in small)
all_db = {k.lower() for v in groups.values() for k in v}
dropped = {(g, k) for g, v in ref_kw.items() for k in v if k not in groups.get(g, [])}
print(f"NOTE {len(dropped)} (group,keyword) pairs of the file exist in the DB only under an earlier group")
check("per group: every file keyword is present in the DB group", all(set(ref_kw[g]) <= set(groups.get(g, [])) for g in ref_kw))
check("every dropped pair is still present in the DB under another group", all(k.lower() in all_db for _g, k in dropped))
check("every keyword of the file is covered by the DB", {k.lower() for v in ref_kw.values() for k in v} == all_db)
# the old Matcher read the file path; build it from the reference file for a behavioural comparison
class OldMatcher(Matcher):
    def __init__(self, path): super().__init__(json.load(open(path, encoding="utf-8-sig")))
old_m, new_m = OldMatcher(REFD / "keywords.json"), Matcher(groups)
check("Matcher: every old (group, keyword) pair is present in the new items", {(g, k) for g, k, _ in old_m.items} <= {(g, k) for g, k, _ in new_m.items})
txt = "The Indian Navy and CPEC were discussed; pakistan neet-scam"
check("Matcher.match finds the same keywords on a sample text (groups may differ for cross-group duplicates)",
      {k for v in old_m.match(txt).values() for k in v} == {k for v in new_m.match(txt).values() for k in v} and len(new_m.match(txt)) > 0, str(new_m.match(txt)))

ref_srv = json.loads((REFD / "known_servers.json").read_text(encoding="utf-8-sig"))["servers"]
rows = load_server_rows()
check(f"servers: same id->name mapping ({len(rows)} rows)", dict(rows) == {str(k): v for k, v in ref_srv.items()} and len(rows) > 0)
ids = scrape.load_known_servers()
check("load_known_servers returns the numeric ids in file order", ids == [k for k in ref_srv if k.isdigit()], str(ids))
check("config/keywords.json and known_servers.json no longer read",
      "known_servers.json" not in Path(scrape.__file__).read_text() and "keywords.json\")" not in Path(scrape.__file__).read_text())
os.environ["DB_PORT"] = "1"
try:
    load_keyword_groups(); a = False
except target_store.TargetStoreError:
    a = True
try:
    scrape.load_known_servers(); b = False
except target_store.TargetStoreError:
    b = True
check("both loaders fail closed when the DB is unreachable", a and b)
finish()
