"""Guard and executor for LLM-written analytics SQL.

Defense in depth, each layer independent of the others:

1. Parse with DuckDB's own parser (`json_serialize_sql`). It only serialises
   SELECT statements, so DDL/DML/PRAGMA/ATTACH/COPY/SET fail here. Exactly one
   statement is allowed.
2. Walk the AST: every base table must be an allowed semantic table or a CTE
   defined in the same query; table functions (read_csv, glob, duckdb_tables,
   query, ...) are rejected outright; a deny-list blocks system/introspection
   scalar functions.
3. Execute on the locked-down in-memory snapshot (semantic_layer.py) with a
   wall-clock timeout (connection interrupt) and a row cap.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set

import duckdb

logger = logging.getLogger(__name__)

SQL_TIMEOUT_S = float(os.environ.get("ASSISTANT_SQL_TIMEOUT_S", "5"))
SQL_MAX_ROWS = int(os.environ.get("ASSISTANT_SQL_MAX_ROWS", "200"))
MAX_SQL_CHARS = 4000

# Scalar functions that expose process/system state or are otherwise pointless
# for analytics. Table functions are rejected wholesale in the AST walk.
_DENY_FUNCTIONS = frozenset({
    "getenv", "current_setting", "current_database", "current_schema", "current_schemas",
    "pg_typeof", "version", "sql_auto_complete", "which_secret", "duckdb_extensions",
    "duckdb_settings", "duckdb_tables", "duckdb_columns", "duckdb_databases",
    "duckdb_functions", "duckdb_secrets", "read_text", "read_blob", "read_csv",
    "read_csv_auto", "read_parquet", "read_json", "read_json_auto", "glob", "query",
    "query_table", "setseed", "nextval", "currval", "txid_current", "sleep_ms",
})


class SQLGuardError(ValueError):
    """The SQL was rejected before execution; message is safe to show the model."""


@dataclass
class SQLResult:
    sql: str
    columns: List[str]
    rows: List[Dict[str, Any]]
    row_count: int
    truncated: bool
    elapsed_ms: int
    tables: List[str] = field(default_factory=list)


def _walk(node: Any):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def _cte_names(ast: Any) -> Set[str]:
    names: Set[str] = set()
    for node in _walk(ast):
        cte_map = node.get("cte_map") if isinstance(node, dict) else None
        if isinstance(cte_map, dict):
            for entry in cte_map.get("map") or []:
                key = entry.get("key") if isinstance(entry, dict) else None
                if key:
                    names.add(str(key).lower())
    return names


def validate_sql(sql: str, allowed_tables: Iterable[str]) -> List[str]:
    """Raise SQLGuardError unless `sql` is one safe SELECT over allowed tables.
    Returns the referenced base tables."""
    text = (sql or "").strip().rstrip(";").strip()
    if not text:
        raise SQLGuardError("Empty SQL.")
    if len(text) > MAX_SQL_CHARS:
        raise SQLGuardError(f"SQL is too long ({len(text)} chars; limit {MAX_SQL_CHARS}).")

    parser = duckdb.connect(":memory:")
    try:
        try:
            statements = parser.extract_statements(text)
        except duckdb.Error as exc:
            raise SQLGuardError(f"SQL syntax error: {exc}") from exc
        if len(statements) != 1:
            raise SQLGuardError("Exactly one SQL statement is allowed.")
        if statements[0].type != duckdb.StatementType.SELECT:
            raise SQLGuardError("Only SELECT queries are allowed.")
        raw = parser.execute("SELECT json_serialize_sql(?::VARCHAR)", [text]).fetchone()[0]
    finally:
        parser.close()

    ast = json.loads(raw)
    if ast.get("error"):
        raise SQLGuardError(f"SQL rejected: {ast.get('error_message')}")

    allowed = {t.lower() for t in allowed_tables}
    ctes = _cte_names(ast)
    tables: List[str] = []
    for node in _walk(ast):
        ntype = node.get("type")
        if ntype == "TABLE_FUNCTION":
            fn = (node.get("function") or {}).get("function_name", "?")
            raise SQLGuardError(f"Table function {fn!r} is not allowed; query the provided tables only.")
        if ntype == "BASE_TABLE":
            name = str(node.get("table_name") or "").lower()
            if node.get("schema_name") or node.get("catalog_name"):
                raise SQLGuardError(f"Qualified table names are not allowed: {name!r}.")
            if name not in allowed and name not in ctes:
                raise SQLGuardError(
                    f"Unknown table {name!r}. Available tables: {', '.join(sorted(allowed))}."
                )
            if name in allowed:
                tables.append(name)
        if node.get("class") == "FUNCTION":
            fn = str(node.get("function_name") or "").lower()
            if fn in _DENY_FUNCTIONS or fn.startswith(("duckdb_", "pragma_", "read_")):
                raise SQLGuardError(f"Function {fn!r} is not allowed.")
    if not tables:
        raise SQLGuardError("The query must read from at least one of the provided tables.")
    return sorted(set(tables))


def execute_sql(
    cursor: duckdb.DuckDBPyConnection,
    sql: str,
    allowed_tables: Iterable[str],
    timeout_s: float = SQL_TIMEOUT_S,
    max_rows: int = SQL_MAX_ROWS,
) -> SQLResult:
    """Validate then run `sql` on a snapshot cursor. Raises SQLGuardError for a
    rejected query and duckdb.Error (with a model-readable message) for a
    runtime failure such as an unknown column."""
    tables = validate_sql(sql, allowed_tables)
    text = sql.strip().rstrip(";")
    timer = threading.Timer(timeout_s, cursor.interrupt)
    t0 = time.time()
    timer.start()
    try:
        result = cursor.execute(text)
        columns = [d[0] for d in result.description]
        raw_rows = result.fetchmany(max_rows + 1)
    except duckdb.InterruptException as exc:
        raise SQLGuardError(f"Query exceeded the {timeout_s:g}s time limit; simplify it.") from exc
    finally:
        timer.cancel()
    truncated = len(raw_rows) > max_rows
    raw_rows = raw_rows[:max_rows]
    from geoint.modules.assistant.domain.semantic_layer import as_jsonable

    rows = [{c: as_jsonable(v) for c, v in zip(columns, r)} for r in raw_rows]
    elapsed = int((time.time() - t0) * 1000)
    logger.info("SQL ok: %d row(s)%s in %dms: %s", len(rows), " (truncated)" if truncated else "",
                elapsed, " ".join(text.split())[:500])
    return SQLResult(sql=text, columns=columns, rows=rows, row_count=len(rows),
                     truncated=truncated, elapsed_ms=elapsed, tables=tables)
