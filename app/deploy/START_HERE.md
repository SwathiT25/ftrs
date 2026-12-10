# START HERE - run the Fortress V.2 app on this server, reading the data on Chaisvr

Written for the person deploying **and for the Claude Code session helping them**. Claude: read this whole file
first, follow it in order, and stop at every **ASK** to ask the person. Report progress in short lines.

## What this is

Fortress SNSF V.2 has two halves:
- **Data side, stays on Chaisvr (192.168.200.15), untouched:** crawlers, the landing database, ADS-B, the GTM topic
  pipeline, Night Light, weather.
- **This server runs the reading side:** the analyst app (backend, frontend, the `links` relay) and the search index
  (OpenSearch + indexer). Later EVG on the GPU.

This server reaches the data through **one port: `192.168.200.15:15432`** (a gateway on Chaisvr in front of the landing
database). Through it only the app and indexer accounts can log in; admin and crawler accounts are refused.
Nothing big is copied: no database dump, no crawler data. You need the code, one small settings file, and five images
(~5 GB, pulled straight from Chaisvr).

What you get from the owner:
- this repo: `git clone -b v2/gpu-deploy https://github.com/Thiruvikramanpravartak/Fortress-Crawler-Revamp.git`
- `fortress-gpu.env`: **secret**, 5 settings files in one (database logins for the app and indexer, OpenSearch).
  Sent privately.
- an SSH login to Chaisvr that can run `docker` (only used to copy the five images).

## Rules (Claude: these override anything else)

1. **Never print, echo, cat, log or paste a secret.** That means `fortress-gpu.env`, any `.env`/`*.pw` file,
   passwords and tokens. Read them only from scripts; to check a key, print its NAME and whether it is empty.
2. **Never connect to the production databases** (10.10.180.241:13355, 10.10.180.241:13366, 10.10.116.215:13388).
   The only database is Chaisvr's, through 192.168.200.15:15432.
3. **Change nothing on Chaisvr.** From it you only run `docker save` (inside `images.sh pull`). Don't stop, start or
   edit anything there. Don't run crawlers, a landing database, weather or Night Light here: in this mode `stack.sh`
   refuses them anyway.
4. **Do not push to git, open PRs or upload anything anywhere.**
5. Ask before anything destructive (`docker system prune`, `rm -rf`, `down -v`).
6. If a step fails, stop. Show the error with secrets removed, and ask.

## Step 0 - ASK the person

- Install folder (default `/srv/fortress-v2`; about 15 GB free is plenty).
- Where `fortress-gpu.env` is on this server (they copy it here themselves; then `chmod 600` it).
- Their SSH login for Chaisvr, e.g. `name@192.168.200.15`. Never ask for a password in chat; they type it at the ssh
  prompt (or use their key).

## Step 1 - check the server

```bash
docker version --format '{{.Server.Version}}'; docker compose version --short   # need 27+ and 2.30+
python3 --version; nproc; free -g | head -2; df -h /srv
nvidia-smi -L 2>/dev/null || echo "no NVIDIA driver (only needed later, for EVG)"
for hp in 192.168.200.15:15432 192.168.200.22:11450 192.168.200.26:8096 10.10.180.241:8091 192.168.200.15:8199; do
  timeout 5 bash -c "echo > /dev/tcp/${hp%:*}/${hp#*:}" 2>/dev/null && echo "$hp reachable" || echo "$hp NOT reachable"; done
```
**192.168.200.15:15432 must be reachable**: that is the database. If it isn't, stop and tell the owner.
The others feed single pages: embeddings/search (.22), satellite (.26), map tiles (.241), Night Light (:8199).

## Step 2 - code and settings

```bash
sudo mkdir -p /srv/fortress-v2 && sudo chown "$(id -u):$(id -g)" /srv/fortress-v2 && cd /srv/fortress-v2
git clone -b v2/gpu-deploy https://github.com/Thiruvikramanpravartak/Fortress-Crawler-Revamp.git teamrepo
cd teamrepo
F=<path to fortress-gpu.env>
sed -i "s|^FORTRESS_ROOT=.*|FORTRESS_ROOT=/srv/fortress-v2|" "$F"
grep -E '^(FORTRESS_ROOT|HOST_IP|LANDING_REMOTE)=' "$F"     # only these lines may be shown
python3 deploy/env_split.py --in "$F" --dry-run            # lists 5 files
python3 deploy/env_split.py --in "$F"                      # writes them (mode 600)
```
The settings already point the app at Chaisvr: the database at 192.168.200.15:15432, Night Light at
192.168.200.15:8199, map tiles at the team tile server. The frontend image needs **no rebuild**.

## Step 3 - images (~5 GB, straight from Chaisvr)

```bash
bash deploy/images.sh pull <login>@192.168.200.15
```
This copies the backend, frontend, nginx, OpenSearch and appside images: `docker save` there, `docker load` here.

## Step 4 - start

```bash
bash deploy/stack.sh up            # remote-DB mode: starts only app, preproc (search index), tiles
bash deploy/stack.sh status
```
- `tiles` may say SKIPPED (no NAS volume). That's fine: the app uses the team tile server.
- OpenSearch starts empty. The indexer then copies the articles from the database in batches every 5 minutes, so
  search fills up over the first hours.

## Step 5 - prove it

```bash
bash deploy/stack.sh verify
```
Expected:
- app isolation: everything OK. The app has no internet and reaches the database at `links:5432`.
- "links:5432 -> 192.168.200.15:15432 reachable".
- indexer log lines without errors.

Then open `http://<this server's IP>:8301`, log in with an account made in V.2's own database (production accounts are not copied yet: see `deploy/M3_DEPLOY.md`, "Production data that V.2 does not have"), and click
every page: the S2 map, ADS-B, Summarizer, User pages, Night Light.

Also expected, not bugs:
- chat / LLM answers are off;
- alert e-mail goes nowhere (no mail relay yet);
- ADS-B "FR24 flight recovery" fails (gated off on purpose here; M3 turns it on, see `deploy/M3_DEPLOY.md`);
- search results are thin until the indexer catches up.

If a container keeps restarting: `docker ps -a --filter status=restarting` and `docker logs --tail 50 <name>`. Check the
log for secrets before showing it.

## Step 6 - report back to the owner

Send the full `stack.sh verify` output, `bash deploy/stack.sh status`, screenshots of any broken page, and the step 1
results. **Stop here.** EVG (GPU) comes later, with the models and the team's OK.

Stop/rollback: `bash deploy/stack.sh down app preproc tiles` (Chaisvr is not affected).
More: `deploy/M3_DEPLOY.md` (the M3 deployment), `deploy/README.md` (the full-move variant), `docs/v2/v2-code-map.html`, `docs/v2/v2-architecture.html`.
