"""Eight small bookkeeping / lookup tables folded into TWO tables of our own (nothing is lost: every column is kept, the old names stay as views).

  engine_meta  one row per (kind, k1, k2, k3)            replaces: state, checkpoint, data_quality, corpus_day, v2_window_done
  reference    one row per (kind, code)                  replaces: taxonomy_node, aoi_def, metric_meta

The old table names are views with exactly the old columns and types, so every SELECT (the dashboard, reports, tests) works unchanged. Writes
go through `Store` (set_kv, mark_stage, record_quality, upsert), which turns a row of the old shape into a row of the new table (`convert`).
`migrate` moves an existing database over in ONE transaction and checks, before it commits, that every old row is reproduced by its view
(row counts and EXCEPT both ways); any difference rolls everything back. The old rows are also written to a rollback file first.

engine_meta columns
  kind    state | checkpoint | quality | corpus_day | v2_window
  k1..k3  the key parts as text: state.key | checkpoint stage, scope, day | quality run_id, key | corpus_day.day | v2_window.window_start (ISO, UTC)
  status, run_id, updated_at   shared by checkpoint and v2_window (updated_at = checkpoint.updated_at / v2_window_done.finished_at; state, quality, corpus_day too)
  value   state.value | data_quality.value
  data    the remaining fields as JSON: checkpoint n_in / n_out / error, corpus_day counts and source, v2_window counts
reference columns: the union of the three old tables (code, name, parent are shared; the rest are typed columns of their own)
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Optional

import pandas as pd

LEGACY = ("state", "checkpoint", "data_quality", "corpus_day", "v2_window_done", "taxonomy_node", "aoi_def", "metric_meta")
NEW_TABLES = ("engine_meta", "reference")
PK = {"engine_meta": ["kind", "k1", "k2", "k3"], "reference": ["kind", "code"]}

TABLES_DDL = """
CREATE TABLE IF NOT EXISTS engine_meta (
  kind text NOT NULL, k1 text NOT NULL DEFAULT '', k2 text NOT NULL DEFAULT '', k3 text NOT NULL DEFAULT '',
  status text, run_id text, updated_at timestamptz, value text, data jsonb,
  PRIMARY KEY (kind, k1, k2, k3));
CREATE TABLE IF NOT EXISTS reference (
  kind text NOT NULL, code text NOT NULL, name text, parent text, tier text, sort_order integer, is_catch_all boolean, in_scope boolean, version text,
  aoi_kind text, aoi_key text, mode text, min_precision text, adhoc boolean, iso2 text, geometry_json text,
  family text, formula text, units text, grain text, direction text, caveats text, support_gate text, updated_at timestamptz,
  PRIMARY KEY (kind, code));
"""

# the old table names, with the old columns and types
VIEWS_DDL = """
CREATE OR REPLACE VIEW state AS
  SELECT k1 AS key, value, updated_at FROM engine_meta WHERE kind = 'state';
CREATE OR REPLACE VIEW checkpoint AS
  SELECT k1 AS stage, k2 AS scope, k3::date AS day, status, (data->>'n_in')::bigint AS n_in, (data->>'n_out')::bigint AS n_out, run_id, updated_at,
         data->>'error' AS error
  FROM engine_meta WHERE kind = 'checkpoint';
CREATE OR REPLACE VIEW data_quality AS
  SELECT k1 AS run_id, k2 AS key, value, updated_at AS recorded_at FROM engine_meta WHERE kind = 'quality';
CREATE OR REPLACE VIEW corpus_day AS
  SELECT k1::date AS day, (data->>'n_dated_total')::bigint AS n_dated_total, (data->>'n_action_country')::bigint AS n_action_country,
         (data->>'n_action_geo')::bigint AS n_action_geo, (data->>'n_mention_country')::bigint AS n_mention_country,
         data->>'source' AS source, updated_at AS measured_at
  FROM engine_meta WHERE kind = 'corpus_day';
CREATE OR REPLACE VIEW v2_window_done AS
  SELECT k1::timestamptz AS window_start, status, (data->>'n_articles')::integer AS n_articles, (data->>'n_clustered')::integer AS n_clustered,
         (data->>'n_clusters')::integer AS n_clusters, (data->>'n_no_vector')::integer AS n_no_vector, run_id, updated_at AS finished_at
  FROM engine_meta WHERE kind = 'v2_window';
CREATE OR REPLACE VIEW taxonomy_node AS
  SELECT code, tier, name, parent, sort_order, is_catch_all, in_scope, version AS taxonomy_version, updated_at AS loaded_at
  FROM reference WHERE kind = 'taxonomy';
CREATE OR REPLACE VIEW aoi_def AS
  SELECT code AS aoi_id, aoi_kind AS kind, aoi_key AS key, name, mode, min_precision, adhoc, iso2, parent AS parent_aoi, geometry_json,
         updated_at AS registered_at
  FROM reference WHERE kind = 'aoi';
CREATE OR REPLACE VIEW metric_meta AS
  SELECT code AS metric_key, name AS display_name, family, formula, units, grain, direction, caveats, support_gate
  FROM reference WHERE kind = 'metric';
"""
DDL = TABLES_DDL + VIEWS_DDL

# set-based copy of an old table into the new one (the old table is first renamed to _meta_old_<name>)
_COPY = {
    "state": "INSERT INTO engine_meta (kind, k1, value, updated_at) SELECT 'state', key, value, updated_at FROM _meta_old_state",
    "checkpoint": "INSERT INTO engine_meta (kind, k1, k2, k3, status, run_id, updated_at, data) SELECT 'checkpoint', stage, scope, day::text, status, run_id, updated_at, "
                  "jsonb_build_object('n_in', n_in, 'n_out', n_out, 'error', error) FROM _meta_old_checkpoint",
    "data_quality": "INSERT INTO engine_meta (kind, k1, k2, value, updated_at) SELECT 'quality', run_id, key, value, recorded_at FROM _meta_old_data_quality",
    "corpus_day": "INSERT INTO engine_meta (kind, k1, updated_at, data) SELECT 'corpus_day', day::text, measured_at, jsonb_build_object('n_dated_total', n_dated_total, "
                  "'n_action_country', n_action_country, 'n_action_geo', n_action_geo, 'n_mention_country', n_mention_country, 'source', source) FROM _meta_old_corpus_day",
    "v2_window_done": "INSERT INTO engine_meta (kind, k1, status, run_id, updated_at, data) SELECT 'v2_window', to_char(window_start AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"+00:00\"'), "
                      "status, run_id, finished_at, jsonb_build_object('n_articles', n_articles, 'n_clustered', n_clustered, 'n_clusters', n_clusters, 'n_no_vector', n_no_vector) "
                      "FROM _meta_old_v2_window_done",
    "taxonomy_node": "INSERT INTO reference (kind, code, tier, name, parent, sort_order, is_catch_all, in_scope, version, updated_at) "
                     "SELECT 'taxonomy', code, tier, name, parent, sort_order, is_catch_all, in_scope, taxonomy_version, loaded_at FROM _meta_old_taxonomy_node",
    "aoi_def": "INSERT INTO reference (kind, code, aoi_kind, aoi_key, name, mode, min_precision, adhoc, iso2, parent, geometry_json, updated_at) "
               "SELECT 'aoi', aoi_id, kind, key, name, mode, min_precision, adhoc, iso2, parent_aoi, geometry_json, registered_at FROM _meta_old_aoi_def",
    "metric_meta": "INSERT INTO reference (kind, code, name, family, formula, units, grain, direction, caveats, support_gate) "
                   "SELECT 'metric', metric_key, display_name, family, formula, units, grain, direction, caveats, support_gate FROM _meta_old_metric_meta",
}


# ---------------------------------------------------------------------------------------------------------------------------------
# writes: a DataFrame of the OLD shape -> (new table, DataFrame of the new shape)
# ---------------------------------------------------------------------------------------------------------------------------------
def _clean(v):
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(v, pd.Timestamp):
        return v.to_pydatetime()
    if hasattr(v, "item") and not isinstance(v, (str, bytes)):
        try:
            return v.item()
        except (ValueError, AttributeError):
            return v
    return v


def _iso_ts(v) -> str:
    t = pd.Timestamp(v)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    return t.isoformat()


def _day(v) -> str:
    return str(pd.Timestamp(v).date())


_REF_MAP = {   # old column -> reference column
    "taxonomy_node": ("taxonomy", {"code": "code", "tier": "tier", "name": "name", "parent": "parent", "sort_order": "sort_order", "is_catch_all": "is_catch_all",
                                   "in_scope": "in_scope", "taxonomy_version": "version", "loaded_at": "updated_at"}),
    "aoi_def": ("aoi", {"aoi_id": "code", "kind": "aoi_kind", "key": "aoi_key", "name": "name", "mode": "mode", "min_precision": "min_precision", "adhoc": "adhoc",
                        "iso2": "iso2", "parent_aoi": "parent", "geometry_json": "geometry_json", "registered_at": "updated_at"}),
    "metric_meta": ("metric", {"metric_key": "code", "display_name": "name", "family": "family", "formula": "formula", "units": "units", "grain": "grain",
                               "direction": "direction", "caveats": "caveats", "support_gate": "support_gate"}),
}
_ENG_COLS = ["kind", "k1", "k2", "k3", "status", "run_id", "updated_at", "value", "data"]


def _eng(rows: list) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=_ENG_COLS).astype(object)


def convert(table: str, df: pd.DataFrame) -> tuple:
    """-> (target table, frame in the target's columns). Columns the frame does not have are left NULL, as they were in the old table."""
    if table in _REF_MAP:
        kind, mp = _REF_MAP[table]
        unknown = set(df.columns) - set(mp)
        if unknown:
            raise KeyError(f"{table}: unknown columns {sorted(unknown)}")
        out = df.rename(columns=mp).copy().astype(object)
        out = out.where(out.notna(), None)
        out.insert(0, "kind", kind)
        return "reference", out
    rows = []
    cols = set(df.columns)
    allowed = {"state": {"key", "value", "updated_at"},
               "checkpoint": {"stage", "scope", "day", "status", "n_in", "n_out", "run_id", "updated_at", "error"},
               "data_quality": {"run_id", "key", "value", "recorded_at"},
               "corpus_day": {"day", "n_dated_total", "n_action_country", "n_action_geo", "n_mention_country", "source", "measured_at"},
               "v2_window_done": {"window_start", "status", "n_articles", "n_clustered", "n_clusters", "n_no_vector", "run_id", "finished_at"}}
    if table not in allowed:
        raise KeyError(f"{table}: not a folded table")
    if cols - allowed[table]:
        raise KeyError(f"{table}: unknown columns {sorted(cols - allowed[table])}")
    for r in df.to_dict("records"):
        g = lambda k: _clean(r.get(k))
        j = lambda keys: json.dumps({k: g(k) for k in keys if k in r}, default=str)
        if table == "state":
            rows.append(["state", g("key"), "", "", None, None, g("updated_at"), g("value"), None])
        elif table == "checkpoint":
            rows.append(["checkpoint", g("stage"), g("scope"), _day(r["day"]), g("status"), g("run_id"), g("updated_at"), None, j(["n_in", "n_out", "error"])])
        elif table == "data_quality":
            rows.append(["quality", g("run_id"), g("key"), "", None, None, g("recorded_at"), g("value"), None])
        elif table == "corpus_day":
            rows.append(["corpus_day", _day(r["day"]), "", "", None, None, g("measured_at"), None,
                         j(["n_dated_total", "n_action_country", "n_action_geo", "n_mention_country", "source"])])
        else:   # v2_window_done
            rows.append(["v2_window", _iso_ts(r["window_start"]), "", "", g("status"), g("run_id"), g("finished_at"), None,
                         j(["n_articles", "n_clustered", "n_clusters", "n_no_vector"])])
    return "engine_meta", _eng(rows)


# ---------------------------------------------------------------------------------------------------------------------------------
# moving an existing database over
# ---------------------------------------------------------------------------------------------------------------------------------
def needs_migration(st) -> bool:
    return any(st._is_table(t) for t in LEGACY)


def _dump(st, directory: Optional[Path]) -> Optional[Path]:
    """The old rows as JSON (a few hundred KB): the way back if anything is ever wrong."""
    if directory is None:
        return None
    out = {}
    for t in LEGACY:
        if st._is_table(t):
            out[t] = json.loads(st.df(f"SELECT * FROM {t}").to_json(orient="records", date_format="iso"))
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"meta_rollback_{dt.datetime.now(dt.timezone.utc):%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps(out))
    return path


def migrate(st, rollback_dir: Optional[Path] = None, log=print) -> dict:
    """Old tables -> engine_meta / reference, in one transaction; raises (and rolls back) if a single row differs. Safe to call again."""
    present = [t for t in LEGACY if st._is_table(t)]
    if not present:
        return {"moved": {}, "rollback": None}
    path = _dump(st, rollback_dir)
    moved = {}
    with st.tx():
        st.con.execute(TABLES_DDL)
        for t in present:
            st.con.execute(f"ALTER TABLE {t} RENAME TO _meta_old_{t}")
        for t in present:
            st.con.execute(_COPY[t])
        st.con.execute(VIEWS_DDL)
        for t in present:
            n_old = st.scalar(f"SELECT count(*) FROM _meta_old_{t}")
            n_new = st.scalar(f"SELECT count(*) FROM {t}")
            lost = st.scalar(f"SELECT count(*) FROM (SELECT * FROM _meta_old_{t} EXCEPT SELECT * FROM {t}) a")
            extra = st.scalar(f"SELECT count(*) FROM (SELECT * FROM {t} EXCEPT SELECT * FROM _meta_old_{t}) a")
            if n_old != n_new or lost or extra:
                raise RuntimeError(f"meta migration check failed for {t}: old {n_old} rows, new {n_new}, missing {lost}, different {extra}; nothing was changed")
            moved[t] = n_old
        for t in present:
            st.con.execute(f"DROP TABLE _meta_old_{t}")
    log(f"[meta] folded {len(present)} tables into engine_meta / reference: {moved}" + (f"; old rows kept in {path}" if path else ""))
    return {"moved": moved, "rollback": str(path) if path else None}
