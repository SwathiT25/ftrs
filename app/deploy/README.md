# Deploy Fortress V.2 on another server (M3, or the GPU server)

**New production server from a git repo + a private hand-off zip: read [`PROD_DEPLOY.md`](PROD_DEPLOY.md) (10/12/2026).**
**M3: read [`M3_DEPLOY.md`](M3_DEPLOY.md) first** (the settings file it gets, FR24 flight recovery on, checks).

Everything that runs on Chaisvr today, moved as it is: same images, same settings, same databases, same wiring.
External services stay where they are (embeddings 192.168.200.22, GeoInt 192.168.200.26, LAN services on
10.10.180.241, NAS); only what lived on Chaisvr itself moves.

## What you get

| Item | How it travels | Secret? |
|---|---|---|
| Code, compose files, scripts | this git repo | no |
| **All settings: 85 files** (env files, DB passwords, API tokens) | **one file `fortress.env`**, by hand, privately | **yes** |
| Images (24, exactly what runs) | `deploy/images.sh save/load` (~15-20 GB) | no |
| Folders the stack mounts (live crawler copies incl. session state, Night Light, weather, tiles, GTM pipeline + models, GeoInt code + data) | `deploy/move_data.sh folders` (~45 GB) | **yes** (sessions) |
| Our landing databases (6 DBs, roles, access rules) | `deploy/move_data.sh dbdump/dbrestore` (~2 GB) | **yes** |

`fortress.env.example` (this folder) lists every file and key name, without values.

## Server needs

Ubuntu 22.04/24.04, Docker 27+ with compose 2.30+, Python 3.10+, `rsync`. 16+ cores, 64+ GB RAM (Chaisvr uses
~75 GB with Pazil's own stack), ~150 GB free disk. GPU work (EVG) also needs the NVIDIA driver + container toolkit.
From the server: the LAN services above, and the internet **only for the egress gateway** (squid/warp).
Ports used on the host: 8301 (the app), 8199 (Night Light UI), 8091 (tiles), 8396/8743 (GeoInt), 127.0.0.1:5432 (landing DB), 127.0.0.1:19200 (OpenSearch).

## Steps

On the **old** server (Chaisvr), from `~/fortress-v2/teamrepo`:

```bash
python3 deploy/env_collect.py --root ~/fortress-v2 --out ~/fortress-v2/_move/fortress.env   # the ONE settings file
bash deploy/images.sh save  ~/fortress-v2/_move/images
bash deploy/move_data.sh dbdump ~/fortress-v2/_move/db
bash deploy/move_data.sh folders user@NEW:/srv/fortress-v2        # or a USB path
rsync -a ~/fortress-v2/_move/ user@NEW:/srv/fortress-v2/_move/      # settings file + images + DB dump
```

On the **new** server:

```bash
cd /srv/fortress-v2 && git clone -b <branch> <repo> teamrepo && cd teamrepo
nano ../_move/fortress.env                       # change ONLY FORTRESS_ROOT=/srv/fortress-v2 and HOST_IP=<new IP>
python3 deploy/env_split.py --in ../_move/fortress.env --dry-run   # look first
python3 deploy/env_split.py --in ../_move/fortress.env             # writes all 85 files (mode 600)
bash deploy/images.sh load ../_move/images
bash deploy/stack.sh up net landing
bash deploy/move_data.sh dbrestore ../_move/db  # data + roles + access rules
bash deploy/stack.sh up                          # the rest, in order
bash deploy/stack.sh up factcheck scheduler      # by name only (scheduler: ONE server only)
bash deploy/stack.sh verify                      # isolation 6/6, internet proof 12/12, every DB growing
```

**First test without crawlers** (while Chaisvr still runs them - two copies log the accounts out and pay twice):

```bash
bash deploy/stack.sh up net landing egress app wire relays processing preproc gtm tiles nightlight
bash deploy/stack.sh verify      # isolation 6/6 + internet proof 12/12; "growing" shows NOT growing - expected, no crawlers yet
```

Only after the switchover (old stack stopped): `bash deploy/stack.sh up crawlers`, then `verify` again (now every DB grows).
`stack.sh up` with no parts starts **everything, crawlers and weather included**.

**Map tiles need the NAS**: the `tiles` step needs the read-only docker volume `fc-nas-medsat-ro`
(`python3 collectors/deploy/server/make_nas_volume.py <nas.env> fc-nas-medsat-ro`; the NAS account file is not in
`fortress.env`, ask the team). Without it the step is skipped and the map has no base layer.

Then open `http://<new IP>:8301` (app) and `http://<new IP>:8199` (Night Light) and click through every page.
EVG (GPU): `bash deploy/stack.sh up evg` once the models are in `/srv/evg-models` and the team says go
(`collectors/deploy/server/PRODUCTION_GPU_SERVER.md`).

`DRY_RUN=1 bash deploy/stack.sh up` shows what would be created/recreated and changes nothing.

## Before you switch over (important)

1. **Run only one copy of the crawlers.** Sessions (Telegram, X, WhatsApp/Discord/Pinterest profiles, Instagram) used
   from two servers at once get logged out, and the paid APIs (FR24 token, provider keys) are charged twice.
   Stop the old stack first: `bash deploy/stack.sh down` on Chaisvr (data stays; start it again to roll back).
2. **Night Light / GeoInt ports**: production already runs Thrisha's Night Light on :8099 and GeoInt on :8096; ours use
   8199, and the app frames `VITE_NIGHTLIGHT_URL` / `VITE_SATELLITE_IMAGERY_URL` (in the root `.env`, baked into the
   frontend image at build time). If the new host's IP differs, rebuild the frontend (`docker compose --profile app build frontend`).
3. **Weather** was approved as a 4-day test; its scheduler stops by itself. Restart it on the new server only when wanted.
4. Nothing here touches the production databases (10.10.180.241:13355/13366, 10.10.116.215:13388).

## Rollback

Old server: `bash deploy/stack.sh up` (everything is still there). New server: `bash deploy/stack.sh down`.
Images are tagged before every rebuild (`pre-<change>-<ddmm>`).

## Files here

| File | What |
|---|---|
| `env_collect.py` / `env_split.py` | settings -> one file -> settings (round trip tested byte-identical; skips `_move/` and earlier bundles) |
| `fortress.env.example` | names only: which file needs which keys (regenerated 09/12 from Chaisvr, 85 files) |
| `M3_DEPLOY.md` | the M3 deployment: settings to check, FR24 recovery, order, known issues |
| `stack.sh` | up / down / status / verify, in order, incl. the network wiring that was done by hand on Chaisvr; gives the control relay the root `.env` (`WRITE_MODE`, `FR24_RECOVERY_ENABLED`) |
| `images.sh` | list / save / load the exact images (or build from source) |
| `move_data.sh` | folders, DB dump/restore (incl. hand-added `pg_hba` rules, which `pg_dump` does not carry) |
