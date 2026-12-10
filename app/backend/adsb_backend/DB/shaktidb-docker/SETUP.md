# adsb_backend ShaktiDB — setup notes

This is your own working copy of the ShaktiDB Docker template
(originally set up at `/home/keerthana/ShaktiDB/Flight-Movement/`, copied
here so you can run and manage it yourself under
`adsb_backend/DB/shaktidb-docker/`). It is a **separate** instance from
that reference copy and from the existing `FLIGHT_DB_DEV` container (plain
Postgres, port 5433) your pipeline currently uses — starting this does not
touch either of those.

Full generic reference docs (extension list, `pg_hba`/config layering,
backup/restore, troubleshooting) are in `README.md` in this same folder —
read that once. This file is only the "what to check before you start it,
and what to tune for your own workload" layer.

---

## 1. Before you start it — safety checklist

Run these from `adsb_backend/DB/shaktidb-docker/`:

1. **Nothing else is already using this container name or port.**
   ```bash
   docker ps -a --format '{{.Names}}' | grep -i adsb-flight-movement
   ss -tln | grep 13388
   ```
   Both should come back empty. `SHAKTIDB_CONTAINER` is already set to
   `adsb-flight-movement` and `SHAKTIDB_PORT` to `13388` specifically so
   this doesn't collide with the reference copy at
   `/home/keerthana/ShaktiDB/Flight-Movement` (which uses `flight-movement`
   / `13377`) or with News-media/Social-Media/Satellite-Imagery
   (`13355`/`13366`/`13344`). **Do not reuse those names/ports** — if you
   ever run both this copy and the reference copy on the same host at the
   same time, whichever starts second will fail to bind.

2. **Set a real password.** `.env` currently ships with
   `POSTGRES_PASSWORD=flight-movement` — a placeholder, not a secret. Change
   it before first start (it only takes effect on first init, i.e. before
   the data directory has anything in it):
   ```bash
   sed -i "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$(openssl rand -base64 24 | tr -d '/=+')|" .env
   ```

3. **Check disk space** where the data will actually live:
   ```bash
   df -h /data/shreya/Fotress_Backup/backend/adsb_backend/DB/pgdata
   ```
   This bind-mounts to `./pgdata` next to this compose file (already
   created, owned by you). It is currently empty — first `up` runs
   `initdb` here.

4. **Decide if this should be reachable from the network or just this
   host.** `SHAKTIDB_BIND=0.0.0.0` right now (open on the LAN, same as
   news-media). If only your own backend on this same machine needs it,
   change to `127.0.0.1` — safer default, and one less thing to firewall.

5. **`.env` is gitignored already** (check `.gitignore` in this folder) —
   don't hand-copy it into a commit or a Slack message once the password is
   real.

---

## 2. Parameters to update based on your usage

Everything lives in `.env` unless noted. Current values shown, with what to
change them to depending on how `adsb_backend` actually uses this DB:

| Variable | Current | Change if... |
|---|---|---|
| `POSTGRES_PASSWORD` | `flight-movement` (placeholder) | Always — see checklist above. |
| `POSTGRES_USER` | `flight-movement` | Fine as-is unless you want it to match an existing app role name your code already expects. |
| `POSTGRES_DB` | `shaktidb_flight` | Rename if `adsb_backend`'s code/connection string expects a specific DB name — check `main_v3.py` / wherever it builds its DSN. |
| `SHAKTIDB_EXTENSIONS` | `vector` | Add more (space-separated) if you'll store embeddings alongside relational ADS-B data and need e.g. `pg_trgm` for fuzzy text search, or `earthdistance`/`cube` for lat/lon proximity queries — both common for flight-track data. |
| `SHAKTIDB_PORT` | `13388` | Only change if this exact port is already in use on the host — check with `ss -tln` first. |
| `SHAKTIDB_BIND` | `0.0.0.0` | `127.0.0.1` if nothing outside this host needs to connect directly. |
| `SHAKTIDB_MEM_LIMIT` | `2g` | **This is the one most likely to need changing.** ADS-B ingestion is typically high write-volume, low query-complexity (lots of small inserts/upserts of position reports) — if you're ingesting continuously, start higher (e.g. `4g`–`8g`) rather than tuning up later under load. Compare: `news-media` (heavy analytical queries) runs `16g`; the other three lighter instances run `2g`. |

### `conf/postgresql.conf` — only touch if you raised `SHAKTIDB_MEM_LIMIT`

Any edit here needs `docker compose build` to take effect (it's baked into
`$PGDATA/conf.d/00-managed.conf`, rewritten every boot):

| Setting | Rule of thumb |
|---|---|
| `shared_buffers` | ~25% of `SHAKTIDB_MEM_LIMIT` |
| `effective_cache_size` | ~75% of `SHAKTIDB_MEM_LIMIT` |
| `work_mem` | Per sort/hash node in a query — keep modest if you expect many concurrent ingestion connections, since each can use several multiples of this |
| `random_page_cost` / `effective_io_concurrency` | `1.1` / `200` if this host's disk is SSD/NVMe (typical), `4.0` / `2` if spinning |

If ADS-B ingestion is high-frequency (many small transactions/sec), also
worth considering (in `postgresql.conf`):
- `synchronous_commit = off` — trades a small durability window for much
  higher insert throughput; reasonable for telemetry-style data you can
  re-ingest, risky if you can't.
- `checkpoint_timeout` / `max_wal_size` raised — reduces checkpoint
  frequency under sustained write load.

### `initdb.d/` — first-boot only

Drop `.sql` files here for anything that should exist automatically the
first time the container starts against an empty `pgdata`:
- your ADS-B schema (tables for tracks/positions/alerts)
- any read-only role for other services that need to query this DB
- indexes you already know you'll want (e.g. a spatial/earthdistance index
  on lat/lon, or a `(icao24, timestamp)` index for track lookups)

These run once, in filename order, and never again — see
`initdb.d/README.md` for the exact mechanics and an example.

---

## 3. Bringing it up

```bash
cd /data/shreya/Fotress_Backup/backend/adsb_backend/DB/shaktidb-docker
docker compose build
docker compose up -d
docker compose logs -f shaktidb     # watch first-init complete
make verify                          # confirms version + pgvector installed
```

Connect:
```bash
make psql
# or from your backend code / from the host:
psql "postgresql://flight-movement:<password>@127.0.0.1:13388/shaktidb_flight"
```

Point `adsb_backend`'s own DB connection settings (wherever it currently
points at `FLIGHT_DB_DEV` on port `5433`, if you intend to migrate it here)
at `127.0.0.1:13388` / `shaktidb_flight` instead — that's a separate,
deliberate step on your side, not something starting this container does
automatically.

---

## 4. Stopping / removing

```bash
docker compose down        # stops container, keeps ./pgdata
docker compose down -v     # ⚠ also removes any *named* volume — you're on
                            #   a bind mount (./pgdata), so this won't touch
                            #   your data either way, but the flag exists
make destroy                # prompts, then deletes the data volume
```

Since data is a bind mount at `./pgdata`, the safest way to actually wipe it
is simply to stop the container and `rm -rf pgdata` yourself when you're
sure you want to.
