"""Build the shadow-run DDL from the live catalogs (READ-ONLY), for schemas the crawlers write.

Why not pg_dump: the production server is "ShaktiDB 18.4.1.0"; libpq parses that 4-part version as a newer major
(1804) and every stock pg_dump aborts with "server version mismatch". The catalog functions below
(format_type, pg_get_expr, pg_get_constraintdef, pg_get_indexdef, pg_get_triggerdef, pg_get_functiondef,
pg_get_partkeydef) produce the same DDL pieces.

Included: schemas, sequences, tables (columns, defaults, NOT NULL), partitioned parents + partitions, primary key /
unique / check constraints (the crawlers' ON CONFLICT upserts need them), indexes, trigger functions + triggers
(the social pipeline cleans rows with triggers). Excluded: foreign keys (shadow is lenient), views, data, grants.

usage: python shadow_schema.py --targets targets.ini --section news --schemas raw --out news_raw.sql
"""
import argparse, configparser
import psycopg2

def q(cur, sql, args=()):
    cur.execute(sql, args)
    return cur.fetchall()

def build(cur, schemas):
    out = ["-- generated from live catalogs (read-only); shadow run only", "SET check_function_bodies = off;"]
    exts = q(cur, "select extname from pg_extension where extname <> 'plpgsql' order by 1")
    out += [f'CREATE EXTENSION IF NOT EXISTS "{e}";' for (e,) in exts]
    for s in schemas:
        out.append(f'CREATE SCHEMA IF NOT EXISTS "{s}";')
    # sequences
    for s, name in q(cur, "select sequence_schema, sequence_name from information_schema.sequences where sequence_schema = any(%s) order by 1,2", (schemas,)):
        out.append(f'CREATE SEQUENCE IF NOT EXISTS "{s}"."{name}";')
    # functions: those used by triggers in these schemas AND every other plain function defined in the schemas (not
    # extension members). Trigger functions call helpers (social: trg_clean_* -> clean_text_content); exporting only the
    # trigger functions left the helpers out and every insert failed (found 02/12 in the v2 landing run).
    for (fdef,) in q(cur, """select pg_get_functiondef(f.oid) from (
                                select t.tgfoid as oid from pg_trigger t join pg_class c on c.oid=t.tgrelid
                                  join pg_namespace n on n.oid=c.relnamespace where not t.tgisinternal and n.nspname = any(%s)
                                union
                                select p.oid from pg_proc p join pg_namespace n on n.oid=p.pronamespace
                                 where n.nspname = any(%s) and p.prokind = 'f'
                                   and not exists (select 1 from pg_depend d where d.classid='pg_proc'::regclass
                                                   and d.objid=p.oid and d.deptype='e')) f
                              order by 1""", (schemas, schemas)):
        out.append(fdef.rstrip() + ";")
    # tables: partitioned parents (p) and plain tables (r) first, partitions after their parent
    rels = q(cur, """select c.oid, n.nspname, c.relname, c.relkind, c.relispartition,
                            case when c.relkind='p' then pg_get_partkeydef(c.oid) end,
                            case when c.relispartition then pg_get_expr(c.relpartbound, c.oid) end,
                            (select pn.nspname||'.'||pc.relname from pg_inherits i join pg_class pc on pc.oid=i.inhparent
                               join pg_namespace pn on pn.oid=pc.relnamespace where i.inhrelid=c.oid limit 1)
                     from pg_class c join pg_namespace n on n.oid=c.relnamespace
                     where n.nspname = any(%s) and c.relkind in ('r','p') order by c.relispartition, n.nspname, c.relname""", (schemas,))
    for oid, s, name, kind, is_part, partkey, bound, parent in rels:
        if is_part and parent:
            ps, pn = parent.split(".", 1)
            out.append(f'CREATE TABLE IF NOT EXISTS "{s}"."{name}" PARTITION OF "{ps}"."{pn}" {bound};')
            continue
        cols = q(cur, """select a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, pg_get_expr(d.adbin, d.adrelid), a.attidentity, a.attgenerated
                         from pg_attribute a left join pg_attrdef d on d.adrelid=a.attrelid and d.adnum=a.attnum
                         where a.attrelid=%s and a.attnum>0 and not a.attisdropped order by a.attnum""", (oid,))
        lines = []
        for col, typ, notnull, default, ident, gen in cols:
            line = f'  "{col}" {typ}'
            if ident in ("a", "d"):
                line += " GENERATED " + ("ALWAYS" if ident == "a" else "BY DEFAULT") + " AS IDENTITY"
            elif gen in ("s", "v") and default is not None:   # generated column, not a default
                line += f" GENERATED ALWAYS AS ({default}) " + ("STORED" if gen == "s" else "VIRTUAL")
            elif default is not None:
                line += f" DEFAULT {default}"
            if notnull:
                line += " NOT NULL"
            lines.append(line)
        tail = f" PARTITION BY {partkey}" if kind == "p" else ""
        out.append(f'CREATE TABLE IF NOT EXISTS "{s}"."{name}" (\n' + ",\n".join(lines) + f"\n){tail};")
    # constraints (p, u, c) then indexes not backing a constraint, then triggers
    for s, name, cname, cdef in q(cur, """select n.nspname, c.relname, k.conname, pg_get_constraintdef(k.oid) from pg_constraint k
                                       join pg_class c on c.oid=k.conrelid join pg_namespace n on n.oid=c.relnamespace
                                       where n.nspname = any(%s) and k.contype in ('p','u','c') and not c.relispartition
                                       order by 1,2,3""", (schemas,)):
        out.append(f'ALTER TABLE "{s}"."{name}" ADD CONSTRAINT "{cname}" {cdef};')
    for (idef,) in q(cur, """select pg_get_indexdef(i.indexrelid) from pg_index i join pg_class c on c.oid=i.indrelid
                             join pg_namespace n on n.oid=c.relnamespace
                             where n.nspname = any(%s) and not exists (select 1 from pg_constraint k where k.conindid=i.indexrelid)
                               and not c.relispartition order by 1""", (schemas,)):
        out.append(idef.replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ").replace("CREATE UNIQUE INDEX ", "CREATE UNIQUE INDEX IF NOT EXISTS ") + ";")
    for (tdef,) in q(cur, """select pg_get_triggerdef(t.oid) from pg_trigger t join pg_class c on c.oid=t.tgrelid
                             join pg_namespace n on n.oid=c.relnamespace where not t.tgisinternal and n.nspname = any(%s)
                               and not c.relispartition order by 1""", (schemas,)):
        out.append(tdef + ";")
    return out, len(rels)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--targets", required=True); ap.add_argument("--section", required=True)
    ap.add_argument("--schemas", nargs="+", required=True); ap.add_argument("--out", required=True)
    a = ap.parse_args()
    cfg = configparser.ConfigParser(); cfg.read(a.targets); s = cfg[a.section]
    con = psycopg2.connect(host=s["host"], port=s["port"], dbname=s["dbname"], user=s["user"], password=s.get("password") or None,
                           connect_timeout=10, application_name="prodready_shadow_schema_readonly",
                           options="-c default_transaction_read_only=on -c statement_timeout=120000")
    con.set_session(readonly=True, autocommit=True)
    ddl, n = build(con.cursor(), a.schemas)
    open(a.out, "w", encoding="utf-8").write("\n".join(ddl) + "\n")
    print(f"{a.section}: {n} tables/partitions from {a.schemas} -> {a.out} ({len(ddl)} statements)")

if __name__ == "__main__":
    main()
