# ShaktiDB 18.4.1.0 — Docker deployment

Self-contained, production-oriented container image for **ShaktiDB 18.4.1.0**
(PostgreSQL 18) with **pgvector 0.8.2**.

Everything needed is in this folder, including the `.deb`. Nothing is
downloaded from a ShaktiDB server at build time — hand someone this directory
and a Docker host and they can bring the database up.

---

## Quick start

```bash
cp .env.example .env          # or: make env   (generates a password)
$EDITOR .env                  # set POSTGRES_PASSWORD

docker compose build
docker compose up -d
docker compose logs -f shaktidb
```

Connect:

```bash
docker compose exec shaktidb psql -U shakti -d shaktidb
# from the host:
psql "postgresql://shakti:<password>@127.0.0.1:5432/shaktidb"
```

Verify the build:

```bash
make verify
```

```
                                    version
 PostgreSQL 18.4 ... ShaktiDB 18.4.1.0
 extname  | extversion
----------+------------
 plpgsql  | 1.0
 vector   | 0.8.2
```

> `POSTGRES_PASSWORD` has no default. `docker compose` will refuse to run —
> including `build` — until `.env` exists with a password set. That is
> deliberate: it is not possible to accidentally ship a passwordless database.

---

## Why Ubuntu 22.04

**Do not change the base image to 24.04.** The shipped binaries link against
libraries that only jammy provides:

| Symbol required | Provided by | On Ubuntu 24.04 |
|---|---|---|
| `libicuuc.so.70`, `libicui18n.so.70` | `libicu70` (jammy) | ICU **74** — not found |
| `libldap-2.5.so.0` | `libldap-2.5-0` (jammy) | OpenLDAP **2.6** — not found |
| `libpython3.10.so.1.0` | `libpython3.10` (jammy) | Python **3.12** — not found |

A 24.04 build succeeds and then fails at container start with
`libicuuc.so.70: cannot open shared object file`. The `apt` list in the
Dockerfile was derived from `objdump -p` on the shipped binaries, not guessed.

---

## What is in the package

pgvector is **already inside the `.deb`** (`vector.so`, `default_version = 0.8.2`).
Nothing is compiled. Also bundled and available via `CREATE EXTENSION`:

`amcheck` `bloom` `btree_gin` `btree_gist` `citext` `cube` `dblink`
`earthdistance` `file_fdw` `fuzzystrmatch` `hstore` `intarray` `isn` `ltree`
`pageinspect` `pg_buffercache` `pg_freespacemap` `pg_prewarm` `pg_stat_kcache`
`pg_stat_statements` `pg_trgm` `pg_visibility` `pg_walinspect` `pgcrypto`
`pgrowlocks` `pgstattuple` `plpgsql` `plpython3u` `pltcl` `postgres_fdw`
`seg` `sslinfo` `tablefunc` `tsm_system_rows` `unaccent` `uuid-ossp` `xml2`

ShaktiDB-specific: **`sdbaudit`** (auditing), **`sdb_cron`** (job scheduler),
**`sdb_immutable`** (immutable tables), **`passwd_change`**.

`sdbaudit` and `sdb_cron` need `shared_preload_libraries` — see the commented
block in [`conf/postgresql.conf`](conf/postgresql.conf).

There is **no PostGIS** in this package.

---

## Layout

```
shaktidb-docker/
├── Dockerfile                  # ubuntu:22.04 + runtime libs + the .deb
├── docker-compose.yml
├── .env.example                # copy to .env
├── Makefile                    # make help
├── packages/
│   └── shaktidb_18.4.1.0_amd64.deb
├── scripts/
│   └── docker-entrypoint.sh    # initdb, config, bootstrap, exec
├── conf/
│   ├── postgresql.conf         # managed drop-in, rewritten every boot
│   └── pg_hba.conf             # installed on first init only
└── initdb.d/                   # your first-boot .sql / .sh
```

---

## Configuration

Three layers, later wins:

| Layer | Where | When it applies |
|---|---|---|
| Managed defaults | `conf/postgresql.conf` → `$PGDATA/conf.d/00-managed.conf` | **Rewritten every boot.** Edit here + rebuild to change it for everyone. |
| Host-local | `$PGDATA/conf.d/99-local.conf` | Never touched by the image. Edit in the volume for one deployment. |
| Per-run | `command: postgres -c key=value` | That container only. |

`pg_hba.conf` is installed **only on first init**, then belongs to the volume.
After editing it:

```bash
docker compose exec shaktidb psql -U shakti -c 'SELECT pg_reload_conf();'
```

### Environment

| Variable | Default | Notes |
|---|---|---|
| `POSTGRES_PASSWORD` | — | **Required.** Or `POSTGRES_PASSWORD_FILE` for Docker secrets. |
| `POSTGRES_USER` | `shakti` | Superuser, created by `initdb`. |
| `POSTGRES_DB` | `shaktidb` | Created on first init. |
| `SHAKTIDB_EXTENSIONS` | `vector` | Space-separated, created on first init. |
| `SHAKTIDB_PORT` / `SHAKTIDB_BIND` | `5432` / `127.0.0.1` | Host publishing. |
| `POSTGRES_HOST_AUTH_METHOD` | `scram-sha-256` | `trust` disables auth — throwaway boxes only. |
| `SHAKTIDB_SSL_CERT` / `SHAKTIDB_SSL_KEY` | — | Both set ⇒ `initdb --ssl-*`. First init only. |
| `SHAKTIDB_MEM_LIMIT` | `2g` | Keep `shared_buffers` at ~25% of this. |

Every `POSTGRES_*` variable also accepts a `_FILE` suffix pointing at a file,
for Docker/Swarm secrets.

### Tuning

Defaults assume a **2 GB** container. Before real load, set in
`conf/postgresql.conf`:

| Setting | Rule of thumb |
|---|---|
| `shared_buffers` | 25% of container memory |
| `effective_cache_size` | 75% of container memory |
| `work_mem` | Per sort/hash node — a query may use several |
| `random_page_cost` / `effective_io_concurrency` | `1.1` / `200` for SSD; `4.0` / `2` for spinning disks |

For pgvector HNSW index builds, raise `maintenance_work_mem` **for that
session** rather than globally:

```sql
SET maintenance_work_mem = '2GB';
CREATE INDEX ON items USING hnsw (embedding vector_cosine_ops);
```

---

## Operations

```bash
make help          # list targets
make up / down     # start / stop (down keeps data)
make logs
make verify        # version + installed extensions
make psql
make backup        # -> backup-<timestamp>.sql.gz
make restore FILE=backup-20260727-1030.sql.gz
make destroy       # DELETES THE DATA VOLUME (prompts)
```

Data lives in the named volume `shaktidb-data`. `docker compose down` keeps
it; only `down -v` / `make destroy` removes it.

`make backup` is a logical `pg_dump`. For point-in-time recovery you want
`pg_basebackup` plus WAL archiving — `wal_level = replica` is already set.

---

## Production notes

Things this image already does:

- **Non-root.** Server runs as `postgres` (uid/gid 999, fixed so bind mounts
  stay readable across hosts). Entrypoint drops privileges with `setpriv`.
- **`STOPSIGNAL SIGINT`.** PostgreSQL treats SIGINT as *fast shutdown*.
  Docker's default SIGTERM is *smart shutdown*, which waits for every client
  to disconnect and typically ends in SIGKILL — i.e. crash recovery on next
  boot. With `stop_grace_period: 2m` shutdown is clean.
- **`shm_size: 256mb`.** Docker's 64 MB default causes
  `could not resize shared memory segment` under parallel query.
- **Bootstrap is not network-reachable.** Roles, databases and `initdb.d`
  scripts are applied to a server started with `listen_addresses=''`, so no
  client can connect mid-initialisation.
- **Fail-fast init.** `psql -v ON_ERROR_STOP=1`; a bad `initdb.d` script aborts
  startup rather than leaving a half-applied schema.
- **`no-new-privileges`**, log rotation, healthcheck, `restart: unless-stopped`.

Before exposing this outside a trusted network:

1. **Enable TLS.** `scram-sha-256` protects the password during handshake; it
   does **not** encrypt the session. Set `SHAKTIDB_SSL_CERT`/`_KEY` *before*
   first init and switch `pg_hba.conf` entries to `hostssl`.
2. **Keep `SHAKTIDB_BIND=127.0.0.1`** unless a firewall fronts the host.
3. **Use secrets, not `.env`,** on a real orchestrator —
   `POSTGRES_PASSWORD_FILE=/run/secrets/shaktidb_password`.
4. **Set up real backups.** `make backup` is a starting point, not a policy.

---

## Troubleshooting

**`libicuuc.so.70: cannot open shared object file`** — the image was built on a
base other than Ubuntu 22.04. See *Why Ubuntu 22.04*.

**`POSTGRES_PASSWORD is required`** on `docker compose build` — expected;
create `.env` first (`make env`).

**Config edit did nothing** — you probably edited
`$PGDATA/conf.d/00-managed.conf`, which is overwritten every boot. Use
`99-local.conf`, or edit `conf/postgresql.conf` and rebuild.

**`initdb.d` script did not run** — those run on first init only. Check with
`docker volume ls`; a pre-existing volume means initialisation was skipped.

**Check what actually applied:**

```bash
docker compose exec shaktidb psql -U shakti -c \
  "SELECT name, setting, source, sourcefile FROM pg_settings WHERE source NOT IN ('default','session');"
```

---

Upstream documentation: <https://shaktidb.iitmpravartak.net/documentation>
