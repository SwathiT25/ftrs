# End-to-end checks

These Playwright checks exercise GeoInt and Fortress through the browser and
HTTP API. Tests that create users, roles, places, service accounts or audit
events must run against a disposable database. Deleting a test account does not
erase its append-only audit history. Do not run mutating E2E checks on the live
deployment.

## Browser and API tests

`ux-qa.mjs` is the account and admin-console regression suite. It checks user
creation and removal, role assignment, password changes and reset, access
limits, region groups, service accounts, page loading, responsive layouts and
accessibility. It creates temporary records and requires the explicit
`/sidecar/__qa__` marker before making any changes. The marker is available only
when `GEOINT_QA_SANDBOX=true` is set in a disposable backend.

`qa.override.yml` supplies empty, temporary mounts and keeps the QA frontend on
loopback. It never mounts the production database, imagery, annotations,
weights, logs or backups. Start with a private `.env` and an unused test port:

```bash
QA_DIR=/tmp/geoint-qa
mkdir -p "$QA_DIR"/{db,logs,backups,workspace,cd-outputs,change-outputs,cache,weights,mosaics,annotations,live-images,frontend-logs}
cp frontend/geoint/e2e/qa.env.example "$QA_DIR/.env"
chmod 600 "$QA_DIR/.env"
# Edit the temporary file: set QA_DIR, GEOINT_ENV_FILE, and strong disposable
# bootstrap-admin credentials. Never copy production values into it.
```

BuildKit still needs the read-only `GITHUB_TOKEN` from the repository's `.env`
to build the private Yukta dependency. Compose uses the temporary file for the
QA container environment and the repository `.env` only for build-time
interpolation:

```bash
docker compose --env-file .env --env-file "$QA_DIR/.env" \
  --project-name geoint-qa \
  -f docker-compose.yml -f frontend/geoint/e2e/qa.override.yml \
  build backend frontend
docker compose --env-file .env --env-file "$QA_DIR/.env" \
  --project-name geoint-qa \
  -f docker-compose.yml -f frontend/geoint/e2e/qa.override.yml \
  up -d backend frontend
```

Set `E2E_BASE=http://127.0.0.1:18096`, the temporary admin username and initial
password from the QA file, a new admin password for the forced first-login
change, `E2E_REPORT_DIR="$QA_DIR/report"`, and `E2E_BROWSER_PATH` to the local
Chromium executable. Install the browser if needed with
`npx playwright install chromium`, then run:

```bash
node frontend/geoint/e2e/ux-qa.mjs
```

The harness blocks browser requests to non-local hosts and any non-read HTTP
operation outside the access API. It does not start scans or call satellite,
mail, map, LLM or other providers. It writes its report under `QA_DIR`.

After the test, remove only the disposable stack and directory:

```bash
docker compose --env-file .env --env-file "$QA_DIR/.env" \
  --project-name geoint-qa \
  -f docker-compose.yml -f frontend/geoint/e2e/qa.override.yml \
  down --volumes --remove-orphans
rm -rf -- "$QA_DIR"
```

The `access.mjs` and `ui.mjs` suites also create users, places or operations;
run them only against a disposable deployment. `data.mjs` reads real mosaics,
alerts, assistant answers and exports; it does not mutate the database unless
`E2E_DRY_SCAN=1` is set. Never set that option for this project's no-scan QA.

## SNSF sign-in checks

The `snsf-flow.mjs`, `snsf-ui.mjs`, `snsf-dev.mjs`, `snsf-admin.mjs` and
`snsf-admin-download.mjs` scripts use a real SNSF account supplied through
`E2E_SNSF_USER`, `E2E_SNSF_PASSWORD`, `E2E_BASE` and `E2E_SNSF_BASE`. Login and
logout add ordinary SNSF history rows; the download script also creates a
download. Use a dedicated test SNSF account and a non-production SNSF/GeoInt
deployment when the history must remain clean.

The scripts use `.state/` only for temporary browser session state. That
directory and Playwright reports are ignored by Git.
