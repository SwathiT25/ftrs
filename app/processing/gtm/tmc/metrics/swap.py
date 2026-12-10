"""Atomic shadow-table swap for the metrics tables (pattern of Gdelt/build_filtered_metrics.py's swap_in).

Every metrics stage writes tmc.<name>__build. swap_in() replaces each live tmc.<name> with its build table in ONE
transaction: DROP the live table (no CASCADE: a dependent view makes the swap fail loudly instead of being dropped),
RENAME the build table, and rename its indexes / primary key from *__build to the final names. Readers therefore see
either the previous complete build or the new complete build, never an empty or partial table.
"""

from tmc.metrics.hybrid.hsettings import BUILD_SUFFIX, HYBRID_SCHEMA, NAMES, SWAPPED

EXTRA = ("m_event_base", "m_geo_taxonomy_metrics", "m_event_map")


def swap_names():
    return [NAMES[k] for k in SWAPPED] + list(EXTRA)


def swap_in(conn, schema=HYBRID_SCHEMA):
    """Caller commits. -> list of swapped final table names"""
    done = []
    with conn.cursor() as cur:
        for final in swap_names():
            build = final + BUILD_SUFFIX
            cur.execute("SELECT to_regclass(%s)", (f"{schema}.{build}",))
            if cur.fetchone()[0] is None:
                raise RuntimeError(f"build table {schema}.{build} missing; refusing a partial swap")
        for final in swap_names():
            build = final + BUILD_SUFFIX
            cur.execute(f"DROP TABLE IF EXISTS {schema}.{final}")
            cur.execute(f"ALTER TABLE {schema}.{build} RENAME TO {final}")
            cur.execute("SELECT indexname FROM pg_indexes WHERE schemaname = %s AND tablename = %s", (schema, final))
            for (ix,) in cur.fetchall():
                if BUILD_SUFFIX in ix:
                    cur.execute(f"ALTER INDEX {schema}.{ix} RENAME TO {ix.replace(BUILD_SUFFIX, '')}")
            done.append(final)
    return done
