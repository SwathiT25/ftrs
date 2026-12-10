"""ChirpWire (review only): hashtag_db reads monitor_targets chirpwire/hashtag; compare with config/hashtags.json.
psycopg (v3) is not installed here, so a tiny shim over psycopg2 stands in (same SQL, dict rows)."""
import sys, types, os
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
import psycopg2, psycopg2.extras


def install_psycopg_shim():
    m, rows = types.ModuleType("psycopg"), types.ModuleType("psycopg.rows")
    rows.dict_row = object()
    m.rows, m.OperationalError = rows, psycopg2.OperationalError
    def connect(**kw):
        kw.pop("row_factory", None)
        c = psycopg2.connect(cursor_factory=psycopg2.extras.RealDictCursor, **kw)
        return c
    m.connect = connect
    sys.modules.update({"psycopg": m, "psycopg.rows": rows})
    from unittest.mock import MagicMock
    for extra in ("httpx", "filelock", "selectolax", "selectolax.parser", "lxml", "bs4"):
        try:
            __import__(extra)
        except Exception:
            sys.modules[extra] = MagicMock()


if __name__ == "__main__":
    install_psycopg_shim()
    sys.path.insert(0, str(SM_ROOT / "ChirpWire"))
    from chirpwire_collector.hashtag_db import load_hashtags_from_db, PLATFORM, TARGET_TYPE
    ref = ref_json("ChirpWire/config/hashtags.json")["hashtags"]
    got = load_hashtags_from_db()
    check(f"vocabulary {PLATFORM}/{TARGET_TYPE}", (PLATFORM, TARGET_TYPE) == ("chirpwire", "hashtag"))
    check(f"hashtags loaded ({len(got)}; file enabled {sum(1 for r in ref if r.get('enabled', True))})",
          len(got) == sum(1 for r in ref if r.get("enabled", True)) > 0)
    exp = {r["keyword"].lstrip("#") for r in ref if r.get("enabled", True)}
    check("same tags (without '#')", {g.tag for g in got} == exp, str(({g.tag for g in got} ^ exp)))
    check("ids come from extra.src_id (unique ints)", len({g.id for g in got}) == len(got))
    finish()
