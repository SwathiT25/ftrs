"""Build the state-level news prior for the geocoder: how often GDELT events are located AT a state/province, per (name, country), from the last N days of
raw.gdelt_events (read-only). Used for one thing only: choosing between states that share a name ('Punjab' is India or Pakistan; population says Pakistan,
the news says India about five to one). City names are NOT ranked with it: GDELT names mid-size cities too inconsistently.

Output next to the gazetteer:  TME/external/geonames/geo_admin1_prior.parquet   (name_norm, iso, n_events)
    python tools/build_geo_prior.py [--days 90]
"""
import re
import sys
import time
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db
import gdelt_geo
import geo_fallback as GF


def norm(s):                     # same normalisation as norm.geo._n
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"^(the|city of|district of|province of|state of)\s+", "", s.strip())
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", s)).strip()


def main(days=90):
    import pandas as pd
    fips = gdelt_geo.fips_to_iso()
    cur = db.src_conn().cursor()
    cnt: Counter = Counter()
    end = datetime.now(timezone.utc)
    t0 = time.time()
    for k in range(days):
        d0 = (end - timedelta(days=k)).strftime("%Y%m%d")
        d1 = (end - timedelta(days=k - 1)).strftime("%Y%m%d")
        cur.execute("select actiongeo_countrycode, actiongeo_fullname, count(*) from raw.gdelt_events where dateadded >= %s and dateadded < %s "
                    "and actiongeo_type in ('2','5') and actiongeo_fullname <> '' group by 1,2", (d0, d1))
        for cc, full, n in cur.fetchall():
            iso = fips.get(cc or "") or (cc if cc and len(cc) == 2 else None)
            name = norm(full.split(",")[0])
            if iso and name:
                cnt[(name, iso)] += n
    df = pd.DataFrame([dict(name_norm=k[0], iso=k[1], n_events=v) for k, v in cnt.items()]).sort_values("n_events", ascending=False)
    out = GF.GEO / "geo_admin1_prior.parquet"
    df.to_parquet(out, index=False)
    print(f"{len(df)} states from {days} days in {round(time.time() - t0)} s -> {out}")
    print(df[df.name_norm.isin(["punjab", "victoria", "central", "eastern province", "balochistan", "sindh"])].to_string(index=False))


if __name__ == "__main__":
    main(int(sys.argv[sys.argv.index("--days") + 1]) if "--days" in sys.argv else 90)
