"""tmc.taxonomy_node: the taxonomy v4.1 hierarchy as reference data (domain > topic > category > sub-topic).

Source: assets/taxonomy_v41.json (via tmc.assets.load_taxonomy, which already verifies the 10/38/105/297 tier counts).
Pure functions (rows_from_nodes, check_hierarchy) carry the integrity rules so they are testable without a database;
the same rules are enforced in the database by CHECK constraints and a trigger (tmc/sql/schema.sql).
"""

import re

from config.settings import TAXONOMY_VERSION

TIERS = ("domain", "topic", "category", "subtopic")
PARENT_TIER = {"topic": "domain", "category": "topic", "subtopic": "category"}
CODE_RE = {"domain": r"^D\d{2}$", "topic": r"^D\d{2}\.T\d{2}$", "category": r"^D\d{2}\.T\d{2}\.C\d{2}$", "subtopic": r"^D\d{2}\.T\d{2}\.C\d{2}\.S\d{2}$"}
COLS = ("code", "tier", "name", "parent", "sort_order", "is_catch_all", "in_scope", "taxonomy_version")


def check_hierarchy(rows):
    """-> list of problem strings ([] when the hierarchy is sound). rows: dicts with code, tier, name, parent, in_scope."""
    by = {r["code"]: r for r in rows}
    bad = []
    if len(by) != len(rows):
        bad.append("duplicate codes")
    for r in rows:
        c, t, p = r["code"], r["tier"], r["parent"]
        if t not in TIERS:
            bad.append(f"{c}: unknown tier {t!r}")
            continue
        if not re.match(CODE_RE[t], c):
            bad.append(f"{c}: code does not match the {t} pattern")
        if not (r.get("name") or "").strip():
            bad.append(f"{c}: empty name")
        if t == "domain":
            if p is not None:
                bad.append(f"{c}: a domain has no parent")
        else:
            if p is None or p not in by:
                bad.append(f"{c}: missing parent {p!r}")
            elif by[p]["tier"] != PARENT_TIER[t]:
                bad.append(f"{c}: parent {p} is a {by[p]['tier']}, expected a {PARENT_TIER[t]}")
            elif not c.startswith(p + "."):
                bad.append(f"{c}: code is not under parent {p}")
        if bool(r["in_scope"]) != (not c.startswith("D00")):
            bad.append(f"{c}: in_scope must be false exactly for the D00 branch")
    return bad


def rows_from_nodes(nodes, version=TAXONOMY_VERSION):
    """taxonomy_v41.json nodes ({code: {id, name, parent, tier, catch_all?}}) -> rows, parents before children,
    sort_order = position in the code-sorted order (deterministic, so a reload reproduces identical rows)."""
    order = {t: i for i, t in enumerate(TIERS)}
    rows = []
    for code in sorted(nodes, key=lambda k: (order[nodes[k]["tier"]], k)):
        n = nodes[code]
        rows.append(dict(code=code, tier=n["tier"], name=n["name"].strip(), parent=n["parent"], is_catch_all=bool(n.get("catch_all", False)),
                         in_scope=not code.startswith("D00"), taxonomy_version=version))
    for i, r in enumerate(sorted(rows, key=lambda r: r["code"])):
        r["sort_order"] = i
    return rows


def load(conn, schema, rows):
    """Upsert in parent-first order inside the caller's transaction. Nodes absent from `rows` are never deleted
    (labels may still reference them). -> number of rows written"""
    problems = check_hierarchy(rows)
    if problems:
        raise ValueError(f"taxonomy hierarchy is not sound: {problems[:5]}")
    sql = (f"INSERT INTO {schema}.taxonomy_node ({', '.join(COLS)}) VALUES ({', '.join('%(' + c + ')s' for c in COLS)}) "
           f"ON CONFLICT (code) DO UPDATE SET tier = EXCLUDED.tier, name = EXCLUDED.name, parent = EXCLUDED.parent, sort_order = EXCLUDED.sort_order, "
           f"is_catch_all = EXCLUDED.is_catch_all, in_scope = EXCLUDED.in_scope, taxonomy_version = EXCLUDED.taxonomy_version, loaded_at = now()")
    with conn.cursor() as cur:
        for r in rows:
            cur.execute(sql, r)
    return len(rows)


def verify(conn, schema, expected_counts):
    """Read the table back. -> dict(counts by tier, orphans, problems) ; problems == [] means it matches the source"""
    with conn.cursor() as cur:
        cur.execute(f"SELECT code, tier, name, parent, in_scope FROM {schema}.taxonomy_node")
        got = [dict(zip(("code", "tier", "name", "parent", "in_scope"), r)) if not isinstance(r, dict) else r for r in cur.fetchall()]
    counts = {t: sum(1 for r in got if r["tier"] == t) for t in TIERS}
    problems = check_hierarchy(got)
    if counts != dict(expected_counts):
        problems.append(f"tier counts {counts} != expected {dict(expected_counts)}")
    return dict(counts=counts, problems=problems)
