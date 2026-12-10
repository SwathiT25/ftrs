# First-boot scripts

Files here run **once**, against an empty cluster, in filename order — and
only on first initialisation. They are ignored on every later start, because
`$PGDATA` is no longer empty. To re-run them you must delete the volume.

Handled by the entrypoint:

| Extension | Action |
|---|---|
| `*.sql` | piped to `psql -v ON_ERROR_STOP=1` against `POSTGRES_DB` |
| `*.sql.gz` | gunzipped, then as above |
| `*.sh` | executed with `bash` |
| `*.md` | ignored |

Any failure aborts startup — the container will not come up with a
half-applied schema.

The `vector` extension is already created by the entrypoint via
`SHAKTIDB_EXTENSIONS`; you do not need a script for it.

Example — `10-roles.sql`:

```sql
CREATE ROLE app_readonly LOGIN PASSWORD 'set-me';
GRANT CONNECT ON DATABASE shaktidb TO app_readonly;
GRANT USAGE ON SCHEMA public TO app_readonly;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT ON TABLES TO app_readonly;
ALTER ROLE app_readonly SET statement_timeout = '30s';
```
