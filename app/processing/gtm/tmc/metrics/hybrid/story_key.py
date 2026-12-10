"""Stage 2 -- story deduplication.

THE central methodology this project adopts from SET 2. GDELT's extractor emits several
differently-coded event rows from one article (they differ in actor and event code precisely
BECAUSE the same text was parsed several ways), so a raw event count measures the parser as
much as the world.

[tmc port] The story key is (grain key, primary_doc, category_id): one representative event per place per source
document per TAXONOMY CATEGORY (PIPELINE.md stage 5: the category id replaces eventrootcode, hour_bucket excluded).
Original: the story key was (grain key, primary_doc, CAMEO root): one representative event per
place per source document per CAMEO root. The representative is the row with the most
mentions, tie-broken on id, so the choice is deterministic across rebuilds.

Two properties worth knowing:

  * The key is GRAIN-SCOPED. One document covering two cities of one state is one story at
    adm1 grain and two at loc grain, so there is one flag per grain rather than one shared
    flag. All three grain keys are columns of hybrid_story_base, so all three precompute here.

  * The partition deliberately EXCLUDES hour_bucket. A window-scoped flag is additive across
    hours, so summing hourly story counts equals the key-level total; an hour-scoped flag
    would double-count a document whose events straddle a bucket boundary.

Events with no mention document keep FALSE and are excluded from every story count -- no
document, no story -- but the count of those events is logged, because silently dropping
rows is how a count starts lying.
"""

import time

from tmc.metrics.hybrid.hsettings import get_logger, qualified
from tmc.metrics.hybrid.hconn import execute

log = get_logger("dedup")


STORY_FLAGS_SQL = f"""
UPDATE {qualified('story_base')} b SET
    story_ok_country = f.ok_c,
    story_ok_adm1    = f.ok_a,
    story_ok_loc     = f.ok_l
  FROM (
    SELECT globaleventid,
           row_number() OVER (PARTITION BY countrycode, primary_doc, category_id
                              ORDER BY n_mentions DESC, globaleventid) = 1 AS ok_c,
           row_number() OVER (PARTITION BY adm1code, primary_doc, category_id
                              ORDER BY n_mentions DESC, globaleventid) = 1 AS ok_a,
           row_number() OVER (PARTITION BY loc_key, primary_doc, category_id
                              ORDER BY n_mentions DESC, globaleventid) = 1 AS ok_l
      FROM {qualified('story_base')}
     WHERE primary_doc IS NOT NULL
  ) f
 WHERE f.globaleventid = b.globaleventid;
"""

COLLAPSE_STATS_SQL = f"""
SELECT count(*)                                          AS n_events,
       count(*) FILTER (WHERE primary_doc IS NULL)       AS n_no_doc,
       count(*) FILTER (WHERE story_ok_country)          AS n_stories_country,
       count(*) FILTER (WHERE story_ok_adm1)             AS n_stories_adm1,
       count(*) FILTER (WHERE story_ok_loc)              AS n_stories_loc
  FROM {qualified('story_base')}
"""


def build(conn):
    """Set the three story flags. Returns a dict of collapse statistics."""
    t0 = time.time()
    log.info("stage 2/6  deduplication: marking one representative event per story")

    execute(conn, STORY_FLAGS_SQL, label="story flags")
    conn.commit()

    with conn.cursor() as cur:
        cur.execute(COLLAPSE_STATS_SQL)
        n_events, n_no_doc, s_country, s_adm1, s_loc = cur.fetchone()

    stats = {
        "n_events": n_events,
        "n_no_document": n_no_doc,
        "n_stories_country": s_country,
        "n_stories_adm1": s_adm1,
        "n_stories_loc": s_loc,
        "collapse_country": round(n_events / s_country, 4) if s_country else None,
        "collapse_adm1": round(n_events / s_adm1, 4) if s_adm1 else None,
        "collapse_loc": round(n_events / s_loc, 4) if s_loc else None,
    }

    log.info("  story dedup  %12s events", f"{n_events:,}")
    for g in ("country", "adm1", "loc"):
        n_st = stats[f"n_stories_{g}"]
        ratio = stats[f"collapse_{g}"]
        log.info("    %-8s %10s stories  (%.2fx collapse)", g, f"{n_st:,}", ratio or 0)
    if n_no_doc:
        log.info("    %s events carry no mention document and count as no story",
                 f"{n_no_doc:,}")
    log.info("  deduplication complete in %.1fs", time.time() - t0)
    return stats
