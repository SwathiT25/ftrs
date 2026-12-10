"""Runs one of the vendored social stage-5 scripts with its table list limited to tables that exist in this database.

The team's scripts list every platform table and stop at the first one missing (e.g. wechat_posts is in their list
but in no catalog we have read, production included). This drops missing tables from their own list, in process,
and says which ones; the scripts themselves are not changed.
usage (cwd = the workdir copy):  python _embed_runner.py app.ingestion.embed_ingest | app.ingestion.update_faiss_index
"""
import importlib
import sys


def existing(conn) -> set:
    with conn.cursor() as cur:
        cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()")
        return {r[0] for r in cur.fetchall()}


def main(mod_name: str) -> int:
    mod = importlib.import_module(mod_name)
    import psycopg2
    from app.config import PG
    conn = psycopg2.connect(**PG.as_dsn_kwargs())          # the same settings the scripts use
    have = existing(conn)
    conn.close()
    for attr in ("TABLE_SPECS", "TABLES"):
        if hasattr(mod, attr):
            full = getattr(mod, attr)
            kept = [t for t in full if t[0] in have]
            skipped = [t[0] for t in full if t[0] not in have]
            setattr(mod, attr, kept)
            if skipped:
                print(f"[runner] {mod_name}: skipping tables not in this database: {', '.join(skipped)}", flush=True)
    mod.main()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
