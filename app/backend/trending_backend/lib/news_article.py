"""Six per-article tables folded into ONE table of our own (every column kept; the old names stay as views).

  article   one row per (source_table, article_id)
            replaces: article_fact, article_geo, article_tone, window_cluster_member, pending_label, excluded_article

An article is one row; the facts, the location, the tone, the window cluster it belongs to, a pending-label marker and an
"excluded" marker are columns of that row. The old table names are views with exactly the old columns and types, so every SELECT
(the dashboard, reports, tests, the ranking) is unchanged. Writes go through `Store.upsert` / `Store.delete_where`, which turn a row
of the old shape into a change of the right columns of `article` (`upsert`, `delete_part`). Raw `DELETE` on a part view is caught by an
INSTEAD OF trigger (it clears that part, it never deletes the article's other parts).

Row kinds (column `kind`):  'fact' (a processed article: the article_fact row) | 'excluded' (seen, not used) | NULL (provisional: a part
arrived before the fact row; it is invisible in `article_fact` until the fact row is written).
Part markers: has_geo, has_tone, is_pending (booleans), wc_id IS NOT NULL (member of a window cluster), kind = 'excluded'.

Names that had to change inside the one table (a view maps them back):
  window_cluster_member.cluster_id -> wc_id, .sim -> wc_sim          (article_fact keeps its own legacy cluster_id / cluster_sim)
  article_tone.src -> tone_src, .fetched_at -> tone_fetched_at
  pending_label.first_seen_at / last_checked_at / attempts -> pending_first_seen_at / pending_checked_at / pending_attempts
  excluded_article.reason / seen_at -> exclude_reason / exclude_seen_at
  published_at (pending_label, excluded_article) and run_id (excluded_article) are the article's own published_at / run_id

`migrate` moves an existing database over IN PLACE (no copy of the big table): it adds the new columns to article_fact, fills them in
batches (resumable, VACUUM between batches so the table does not grow), checks every part with a row-count + hash fingerprint against
the old tables, and only then swaps names in ONE short transaction and drops the old tables.
"""
from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path
from typing import Optional

import pandas as pd

LEGACY = ("article_fact", "article_geo", "article_tone", "window_cluster_member", "pending_label", "excluded_article")
PK = ["source_table", "article_id"]

FACT_TYPES = {
    "os_id": "text", "os_index": "text", "published_at": "timestamptz", "day": "date", "ingested_at": "timestamptz", "lag_hours": "double precision",
    "date_confidence": "text", "date_source": "text", "date_precision": "text", "has_label": "boolean", "domain_id": "text", "topic_id": "text",
    "category_id": "text", "subtopic_id": "text", "category_conf": "double precision", "subtopic_conf": "double precision", "taxonomy_version": "text",
    "content_hash": "text", "is_duplicate": "boolean", "dup_of": "text", "source_domain": "text", "url": "text", "title": "text", "gdelt_event_id": "text",
    "cluster_id": "text", "cluster_sim": "double precision", "cluster_note": "text", "run_id": "text", "processed_at": "timestamptz"}
GEO_TYPES = {
    "ev_country_iso": "text", "ev_adm1_code": "text", "ev_place": "text", "ev_lat": "double precision", "ev_lon": "double precision", "ev_precision": "text",
    "geo_source": "text", "geo_inconsistent": "boolean", "geo_snapped": "boolean", "loc_status": "text", "country_code_unmapped": "boolean",
    "mention_countries_iso": "text[]", "geo_scores": "text"}
TONE_MAP = {"tone": "tone", "positive": "positive", "negative": "negative", "goldstein": "goldstein", "quad_class": "quad_class", "src": "tone_src",
            "fetched_at": "tone_fetched_at"}
TONE_TYPES = {"tone": "double precision", "positive": "double precision", "negative": "double precision", "goldstein": "double precision",
              "quad_class": "integer", "tone_src": "text", "tone_fetched_at": "timestamptz"}
MEMBER_MAP = {"cluster_id": "wc_id", "sim": "wc_sim"}
PENDING_MAP = {"first_seen_at": "pending_first_seen_at", "last_checked_at": "pending_checked_at", "attempts": "pending_attempts", "published_at": "published_at"}
EXCL_MAP = {"reason": "exclude_reason", "seen_at": "exclude_seen_at", "published_at": "published_at", "run_id": "run_id"}

FACT = list(FACT_TYPES)
GEO = list(GEO_TYPES)

# column -> (type, default); everything except the key and `kind` is nullable
NEW_COLUMNS = {"kind": ("text", "'fact'")}                       # DEFAULT 'fact' is metadata-only: the existing rows are all facts
NEW_COLUMNS.update({c: (t, None) for c, t in FACT_TYPES.items()})
NEW_COLUMNS["has_geo"] = ("boolean NOT NULL", "false")
NEW_COLUMNS.update({c: (t, None) for c, t in GEO_TYPES.items()})
NEW_COLUMNS["has_tone"] = ("boolean NOT NULL", "false")
NEW_COLUMNS.update({c: (t, None) for c, t in TONE_TYPES.items()})
NEW_COLUMNS.update({"wc_id": ("text", None), "wc_sim": ("double precision", None)})
NEW_COLUMNS["is_pending"] = ("boolean NOT NULL", "false")
NEW_COLUMNS.update({"pending_first_seen_at": ("timestamptz", None), "pending_checked_at": ("timestamptz", None), "pending_attempts": ("integer", None)})
NEW_COLUMNS.update({"exclude_reason": ("text", None), "exclude_seen_at": ("timestamptz", None)})


def _add_columns(only_new: bool) -> str:
    """ALTER .. ADD COLUMN for every column of the one table (the fact columns already exist on a migrated article_fact)."""
    cols = {c: v for c, v in NEW_COLUMNS.items() if not (only_new and c in FACT_TYPES)}
    return ", ".join(f"ADD COLUMN IF NOT EXISTS {c} {t}" + (f" DEFAULT {d}" if d else "") for c, (t, d) in cols.items())


TABLE_DDL = ("CREATE TABLE IF NOT EXISTS article (source_table text NOT NULL, article_id bigint NOT NULL, PRIMARY KEY (source_table, article_id));\n"
             f"ALTER TABLE article {_add_columns(False)};\n")

# indexes of the one table (names are the old ones where the old index is kept; the geo ones are new names because the old index names
# are still taken while the old geo table exists)
OLD_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS article_day ON article (day);
CREATE INDEX IF NOT EXISTS article_cluster_id ON article (cluster_id);
CREATE INDEX IF NOT EXISTS article_hash ON article (content_hash) WHERE NOT is_duplicate;
CREATE INDEX IF NOT EXISTS article_pub ON article (published_at DESC);
CREATE INDEX IF NOT EXISTS article_todo ON article (published_at) WHERE cluster_id IS NULL AND cluster_note IS NULL;
"""
NEW_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS article_ev_country ON article (ev_country_iso);
CREATE INDEX IF NOT EXISTS article_ev_adm1 ON article (ev_adm1_code);
CREATE INDEX IF NOT EXISTS article_mention_iso ON article USING gin (mention_countries_iso);
CREATE INDEX IF NOT EXISTS article_wc ON article (wc_id) WHERE wc_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS article_provisional ON article (source_table, article_id) WHERE kind IS NULL;
"""
INDEX_DDL = OLD_INDEX_DDL + NEW_INDEX_DDL
# the old index names on article_fact that a migrated table keeps under their new names (so a later DDL run finds them)
INDEX_RENAMES = {"article_fact_pkey": "article_pkey", "article_fact_day": "article_day", "article_fact_cluster": "article_cluster_id",
                 "article_fact_hash": "article_hash", "article_fact_pub": "article_pub", "article_fact_todo": "article_todo"}


def _select(cols: list, rename: Optional[dict] = None) -> str:
    rename = rename or {}
    return ", ".join(["source_table", "article_id"] + [(f"{c} AS {rename[c]}" if c in rename else c) for c in cols])


# the old table names, with the old columns and types
VIEWS_DDL = f"""
CREATE OR REPLACE VIEW article_fact AS SELECT {_select(FACT)} FROM article WHERE kind = 'fact';
CREATE OR REPLACE VIEW article_geo AS SELECT {_select(GEO)} FROM article WHERE has_geo;
CREATE OR REPLACE VIEW article_tone AS
  SELECT source_table, article_id, tone, positive, negative, goldstein, quad_class, tone_src AS src, tone_fetched_at AS fetched_at FROM article WHERE has_tone;
CREATE OR REPLACE VIEW window_cluster_member AS SELECT source_table, article_id, wc_id AS cluster_id, wc_sim AS sim FROM article WHERE wc_id IS NOT NULL;
CREATE OR REPLACE VIEW pending_label AS
  SELECT source_table, article_id, pending_first_seen_at AS first_seen_at, pending_checked_at AS last_checked_at, pending_attempts AS attempts, published_at
  FROM article WHERE is_pending;
CREATE OR REPLACE VIEW excluded_article AS
  SELECT source_table, article_id, exclude_reason AS reason, published_at, run_id, exclude_seen_at AS seen_at FROM article WHERE kind = 'excluded';
"""

# DELETE on a part view clears that part of the article (never the other parts); an excluded article has no other part, so its row goes
_TRIGGER_FN = """
CREATE OR REPLACE FUNCTION article_part_delete() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
  IF TG_ARGV[0] = 'geo' THEN
    UPDATE article SET has_geo = false, ev_country_iso = NULL, ev_adm1_code = NULL, ev_place = NULL, ev_lat = NULL, ev_lon = NULL, ev_precision = NULL,
      geo_source = NULL, geo_inconsistent = NULL, geo_snapped = NULL, loc_status = NULL, country_code_unmapped = NULL, mention_countries_iso = NULL, geo_scores = NULL
      WHERE source_table = OLD.source_table AND article_id = OLD.article_id;
  ELSIF TG_ARGV[0] = 'tone' THEN
    UPDATE article SET has_tone = false, tone = NULL, positive = NULL, negative = NULL, goldstein = NULL, quad_class = NULL, tone_src = NULL, tone_fetched_at = NULL
      WHERE source_table = OLD.source_table AND article_id = OLD.article_id;
  ELSIF TG_ARGV[0] = 'member' THEN
    UPDATE article SET wc_id = NULL, wc_sim = NULL WHERE source_table = OLD.source_table AND article_id = OLD.article_id;
  ELSIF TG_ARGV[0] = 'pending' THEN
    UPDATE article SET is_pending = false, pending_first_seen_at = NULL, pending_checked_at = NULL, pending_attempts = NULL
      WHERE source_table = OLD.source_table AND article_id = OLD.article_id;
  ELSIF TG_ARGV[0] = 'excluded' THEN
    DELETE FROM article WHERE source_table = OLD.source_table AND article_id = OLD.article_id AND kind = 'excluded';
    RETURN OLD;
  END IF;
  DELETE FROM article WHERE source_table = OLD.source_table AND article_id = OLD.article_id AND kind IS NULL
    AND NOT has_geo AND NOT has_tone AND wc_id IS NULL AND NOT is_pending;
  RETURN OLD;
END
$fn$;
"""
TRIGGER_DDL = _TRIGGER_FN + "\n".join(
    f"CREATE OR REPLACE TRIGGER {v}_delete INSTEAD OF DELETE ON {v} FOR EACH ROW EXECUTE FUNCTION article_part_delete('{arg}');"
    for v, arg in (("article_geo", "geo"), ("article_tone", "tone"), ("window_cluster_member", "member"), ("pending_label", "pending"),
                   ("excluded_article", "excluded"))) + "\n"

DDL = TABLE_DDL + INDEX_DDL + VIEWS_DDL + TRIGGER_DDL

# views that read the part views; created after window_cluster exists (and re-created by the migration, which re-points them)
CLUSTER_VIEW = """
CREATE OR REPLACE VIEW article_cluster AS
  SELECT source_table, article_id, cluster_id AS event_id, published_at, day, is_duplicate, has_label, processed_at AS synced_at
  FROM article_fact;
"""
CHAIN_VIEW = """
CREATE OR REPLACE VIEW article_chain AS
  SELECT f.source_table, f.article_id, f.os_id, f.os_index, f.published_at, f.day, f.ingested_at, f.lag_hours, f.date_confidence, f.date_source,
         f.date_precision, f.has_label, f.domain_id, f.topic_id, f.category_id, f.subtopic_id, f.category_conf, f.subtopic_conf, f.taxonomy_version,
         f.content_hash, f.is_duplicate, f.dup_of, f.source_domain, f.url, f.title, f.gdelt_event_id,
         w.chain_id AS cluster_id, m.sim AS cluster_sim, f.cluster_note, f.run_id, f.processed_at
  FROM window_cluster_member m
  JOIN window_cluster w ON w.cluster_id = m.cluster_id
  JOIN article_fact f ON f.source_table = m.source_table AND f.article_id = m.article_id
  WHERE w.chain_id IS NOT NULL;
"""


# ---------------------------------------------------------------------------------------------------------------------------------
# writes: a DataFrame of the OLD shape -> a change of the right columns of `article`
# ---------------------------------------------------------------------------------------------------------------------------------
# part -> (old column -> article column, article columns the part owns, flag column, shared columns (only written when given))
_PARTS = {
    "article_fact": ({c: c for c in FACT}, FACT, None, ()),
    "article_geo": ({c: c for c in GEO}, GEO, "has_geo", ()),
    "article_tone": (TONE_MAP, list(TONE_MAP.values()), "has_tone", ()),
    "window_cluster_member": (MEMBER_MAP, list(MEMBER_MAP.values()), None, ()),
    "pending_label": (PENDING_MAP, ["pending_first_seen_at", "pending_checked_at", "pending_attempts"], "is_pending", ("published_at",)),
    "excluded_article": (EXCL_MAP, ["exclude_reason", "exclude_seen_at"], None, ("published_at", "run_id")),
}
PARTS = tuple(_PARTS)


def upsert(st, table: str, df: pd.DataFrame, replace_all: bool = True) -> int:
    """INSERT .. ON CONFLICT on the key. replace_all=True: the part's columns the frame omits are set to NULL (the old `INSERT OR REPLACE`);
    False: only the frame's columns change. Other parts of the article are never touched; a row that does not exist yet is created."""
    mp, own, flag, shared = _PARTS[table]
    unknown = set(df.columns) - set(mp) - set(PK)
    if unknown:
        raise KeyError(f"{table}: unknown columns {sorted(unknown)}")
    if df.duplicated(subset=PK).sum():
        raise ValueError(f"{table}: {int(df.duplicated(subset=PK).sum())} duplicate primary keys in the batch")
    new = df.rename(columns=mp).copy().astype(object)
    new = new.where(new.notna(), None)
    cols = list(new.columns)
    kind = {"article_fact": "fact", "excluded_article": "excluded"}.get(table)
    ins_cols = cols + ([flag] if flag else []) + ["kind"]
    if flag:
        new[flag] = True
    new["kind"] = kind
    q = lambda c: '"' + c + '"'
    sets = []
    for c in own:
        if c in cols:
            sets.append(f"{q(c)} = EXCLUDED.{q(c)}")
        elif replace_all:
            sets.append(f"{q(c)} = NULL")
    sets += [f"{q(c)} = EXCLUDED.{q(c)}" for c in shared if c in cols]
    if flag:
        sets.append(f"{q(flag)} = true")
    if table == "article_fact":
        sets += ["kind = 'fact'", "exclude_reason = NULL", "exclude_seen_at = NULL"]
    elif table == "excluded_article":
        sets.append("kind = COALESCE(article.kind, 'excluded')")
    sql = (f"INSERT INTO article ({', '.join(q(c) for c in ins_cols)}) VALUES %s ON CONFLICT (source_table, article_id) DO "
           + (f"UPDATE SET {', '.join(sets)}" if sets else "NOTHING"))
    return st.con.executemany_values(sql, new[ins_cols].itertuples(index=False, name=None))


def delete_part(st, table: str, where: str, params: Optional[list] = None) -> None:
    """DELETE FROM <part> WHERE .. as a set-based change of `article` (same effect as the INSTEAD OF trigger, in one statement)."""
    keys = f"SELECT source_table, article_id FROM {table} WHERE {where}"
    if table == "excluded_article":
        st.con.execute(f"DELETE FROM article WHERE kind = 'excluded' AND (source_table, article_id) IN ({keys})", params)
        return
    mp, own, flag, shared = _PARTS[table]
    sets = [f"{c} = NULL" for c in own] + ([f"{flag} = false"] if flag else [])
    st.con.execute(f"UPDATE article SET {', '.join(sets)} WHERE (source_table, article_id) IN ({keys})", params)
    st.con.execute("DELETE FROM article WHERE kind IS NULL AND NOT has_geo AND NOT has_tone AND wc_id IS NULL AND NOT is_pending")


# ---------------------------------------------------------------------------------------------------------------------------------
# moving an existing database over, in place
# ---------------------------------------------------------------------------------------------------------------------------------
def needs_migration(st) -> bool:
    return st._is_table("article_fact")


# (part, old table, [(old column, article column)], filter on article for "this part's rows")
def _specs():
    return [
        ("geo", "article_geo", [(c, c) for c in GEO], "{a}has_geo"),
        ("tone", "article_tone", [(o, n) for o, n in TONE_MAP.items()], "{a}has_tone"),
        ("member", "window_cluster_member", [(o, n) for o, n in MEMBER_MAP.items()], "{a}wc_id IS NOT NULL"),
        ("pending", "pending_label", [("first_seen_at", "pending_first_seen_at"), ("last_checked_at", "pending_checked_at"),
                                      ("attempts", "pending_attempts"), ("published_at", "published_at")], "{a}is_pending"),
        ("excluded", "excluded_article", [("reason", "exclude_reason"), ("published_at", "published_at"), ("run_id", "run_id"),
                                          ("seen_at", "exclude_seen_at")], "{a}kind = 'excluded'"),
    ]


def _fp(st, rel: str, cols: list, where: str = "") -> tuple:
    """count + order-independent hash of the part's rows (key and every column): equal on both sides = identical rows."""
    r = st.con.execute(f"SELECT count(*), COALESCE(sum(hashtextextended(row({', '.join(cols)})::text, 0)::numeric), 0) FROM {rel}" + (f" WHERE {where}" if where else "")).fetchone()
    return int(r[0]), str(r[1])


def _dump_small(st, directory: Optional[Path], log) -> Optional[Path]:
    """The small old tables as JSON (the way back for them); the two big ones are verified by hash fingerprints instead."""
    if directory is None:
        return None
    out = {}
    for t in ("pending_label", "excluded_article", "window_cluster_member"):
        if st._is_table(t):
            out[t] = json.loads(st.df(f"SELECT * FROM {t}").to_json(orient="records", date_format="iso"))
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"article_rollback_{dt.datetime.now(dt.timezone.utc):%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps(out))
    return path


def migrate(st, rollback_dir: Optional[Path] = None, batch: int = 50000, vacuum_every: int = 8, max_growth_mb: int = 2500, log=print,
            stop_after_batches: Optional[int] = None) -> dict:
    """Old tables -> `article`. Resumable (re-run it after an interruption). The engine must not be running."""
    if not needs_migration(st):
        return {"migrated": False}
    t0 = time.time()
    for t in LEGACY:
        if not st._is_table(t):
            raise RuntimeError(f"article migration: table {t} is missing; expected the old layout")
    n_fact = st.scalar("SELECT count(*) FROM article_fact")
    both = st.scalar("SELECT count(*) FROM excluded_article e JOIN article_fact f USING (source_table, article_id)")
    if both:
        raise RuntimeError(f"article migration: {both} articles are both processed and excluded; they must be resolved first")
    log(f"[article] {n_fact} facts to carry over; adding the new columns to article_fact (metadata only)")
    st.con.execute(f"ALTER TABLE article_fact {_add_columns(True)}")
    size0 = st.scalar("SELECT pg_total_relation_size('article_fact')")
    path = _dump_small(st, rollback_dir, log)

    # ---- fill: one pass over the facts, one batch per statement (a batch is one short transaction) -----------------------------------
    last = st.con.execute("SELECT source_table, article_id FROM article_fact WHERE has_geo ORDER BY source_table DESC, article_id DESC LIMIT 1").fetchone()
    cursor = (last[0], int(last[1])) if last else ("", -1)
    done_rows, nb = 0, 0
    geo_set = ", ".join(f"{c} = g.{c}" for c in GEO)
    tone_set = ", ".join(f"{n} = t.{o}" for o, n in TONE_MAP.items())
    fill = (f"UPDATE article_fact a SET has_geo = true, {geo_set}, has_tone = (t.article_id IS NOT NULL), {tone_set}, wc_id = m.cluster_id, wc_sim = m.sim, "
            "is_pending = (p.article_id IS NOT NULL), pending_first_seen_at = p.first_seen_at, pending_checked_at = p.last_checked_at, pending_attempts = p.attempts "
            "FROM article_geo g LEFT JOIN article_tone t USING (source_table, article_id) LEFT JOIN window_cluster_member m USING (source_table, article_id) "
            "LEFT JOIN pending_label p USING (source_table, article_id) "
            "WHERE a.source_table = g.source_table AND a.article_id = g.article_id AND (g.source_table, g.article_id) > (?, ?) AND (g.source_table, g.article_id) <= (?, ?)")
    while True:
        rows = st.con.execute("SELECT source_table, article_id FROM article_fact WHERE (source_table, article_id) > (?, ?) ORDER BY source_table, article_id OFFSET ? LIMIT 1",
                              [cursor[0], cursor[1], batch - 1]).fetchone()
        if rows is None:                                              # fewer than a batch left: the rest in one go
            hi = st.con.execute("SELECT source_table, article_id FROM article_fact ORDER BY source_table DESC, article_id DESC LIMIT 1").fetchone()
            final = True
        else:
            hi, final = rows, False
        hi = (hi[0], int(hi[1]))
        if hi > cursor:
            st.con.execute(fill, [cursor[0], cursor[1], hi[0], hi[1]])
            done_rows = done_rows + batch if not final else st.scalar("SELECT count(*) FROM article_fact WHERE has_geo")
            cursor, nb = hi, nb + 1
            if nb % vacuum_every == 0 or final:
                st.con.execute("VACUUM article_fact")
                grown = (st.scalar("SELECT pg_total_relation_size('article_fact')") - size0) / 1048576
                log(f"[article] {done_rows} rows filled ({nb} batches, {time.time() - t0:.0f}s); article_fact grew {grown:.0f} MB")
                if grown > max_growth_mb:
                    raise RuntimeError(f"article migration stopped: the table grew {grown:.0f} MB (limit {max_growth_mb}); nothing is lost, re-run to continue")
        if final:
            break
        if stop_after_batches and nb >= stop_after_batches:
            return {"migrated": False, "paused": True, "batches": nb}

    # ---- excluded articles become rows of their own kind ---------------------------------------------------------------------------------
    st.con.execute("INSERT INTO article_fact (source_table, article_id, kind, published_at, run_id, exclude_reason, exclude_seen_at) "
                   "SELECT source_table, article_id, 'excluded', published_at, run_id, reason, seen_at FROM excluded_article "
                   "ON CONFLICT (source_table, article_id) DO NOTHING")
    log(f"[article] excluded articles added; building indexes ({time.time() - t0:.0f}s)")
    for stmt in NEW_INDEX_DDL.strip().split(";\n"):             # the five old indexes of article_fact stay; only the new ones are built
        stmt = stmt.strip().rstrip(";")
        if stmt:
            st.con.execute(stmt.replace(" ON article ", " ON article_fact "))

    # ---- verify every part against the old tables BEFORE anything is swapped ------------------------------------------------------------
    problems = []
    fp_fact_old = _fp(st, "article_fact", ["source_table", "article_id"] + FACT, "kind = 'fact'")
    log(f"[article] verifying ({time.time() - t0:.0f}s)")
    # facts: the old columns of the same table were not changed by the fill, so compare the key set and the row count
    if fp_fact_old[0] != n_fact:
        problems.append(f"fact rows {fp_fact_old[0]} != {n_fact}")
    for part, old, mp, flt in _specs():
        o_cols = ["source_table", "article_id"] + [c for c, _ in mp]
        n_cols = ["source_table", "article_id"] + [n for _, n in mp]
        a = _fp(st, old, o_cols)
        b = _fp(st, "article_fact", n_cols, flt.format(a=""))
        missing = st.scalar(f"SELECT count(*) FROM {old} o WHERE NOT EXISTS (SELECT 1 FROM article_fact a WHERE a.source_table = o.source_table AND a.article_id = o.article_id AND {flt.format(a='a.')})")
        log(f"[article]   {part:<9} old {a[0]:>8} rows | new {b[0]:>8} rows | keys missing {missing} | hash {'equal' if a == b else 'DIFFERENT'}")
        if a != b or missing:
            problems.append(f"{part}: old {a} new {b} missing {missing}")
    if problems:
        raise RuntimeError("article migration check failed, nothing was swapped: " + "; ".join(problems))

    # ---- swap names in one short transaction, then drop the old tables ------------------------------------------------------------------
    log(f"[article] swapping ({time.time() - t0:.0f}s)")
    with st.tx():
        for t in ("article_geo", "article_tone", "window_cluster_member", "pending_label", "excluded_article"):
            st.con.execute(f"ALTER TABLE {t} RENAME TO _art_old_{t}")
        st.con.execute("ALTER TABLE article_fact RENAME TO article")
        if st.scalar("SELECT 1 FROM pg_constraint WHERE conname = 'article_fact_pkey' AND connamespace = current_schema()::regnamespace"):
            st.con.execute("ALTER TABLE article RENAME CONSTRAINT article_fact_pkey TO article_pkey")
        for old, new in INDEX_RENAMES.items():
            if old != "article_fact_pkey" and st.scalar("SELECT 1 FROM pg_indexes WHERE schemaname = current_schema() AND indexname = ?", [old]):
                st.con.execute(f"ALTER INDEX {old} RENAME TO {new}")
        st.con.execute(VIEWS_DDL)
        st.con.execute(TRIGGER_DDL)
        st.con.execute(CHAIN_VIEW)
        if st._is_view("article_cluster"):
            st.con.execute(CLUSTER_VIEW)
        for t in ("article_geo", "article_tone", "window_cluster_member", "pending_label", "excluded_article"):
            st.con.execute(f"DROP TABLE _art_old_{t}")
    st.con.execute("VACUUM ANALYZE article")
    out = {"migrated": True, "seconds": round(time.time() - t0), "rollback": str(path) if path else None,
           "size_mb": round(st.scalar("SELECT pg_total_relation_size('article')") / 1048576)}
    log(f"[article] done in {out['seconds']}s; article is {out['size_mb']} MB; old rows of the small tables kept in {path}")
    return out
