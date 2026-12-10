# Access (login) for a customer module

What each role means and who sees what: **[ROLES.md](ROLES.md)**.

Each customer module gets its **own** Access Engine instance and its **own** data. GeoInt core never stores users.

## Where the data lives
* **Default: DuckDB.** The access tables live in the `access` schema of the customer's DuckDB database. For Fortress_SICD
  that is the Fortress operations/master DuckDB (`FORTRESS_OPS_DB_PATH`, which defaults to the master file), next to the
  catalog (which stays in `main`). The engine uses the process-wide shared DuckDB connection and lock that the rest of the
  app already uses, so there is still exactly one writer. Override the file with `GEOINT_ACCESS_DB_PATH`.
* **Later: PostgreSQL.** Set `"store": {"engine": "postgres"}` in the module's `access.json`, put the DSN in
  `GEOINT_ACCESS_DSN`, stop the service and copy the data:
  `python -m geoint.access.cli migrate-store --to postgres --yes`.
  Password hashes, sessions and the hash-chained audit log are copied byte-for-byte, so the same
  `ACCESS_PEPPER` keeps working and `verify-audit` still passes. The whole access test-suite passes on
  DuckDB, SQLite and PostgreSQL.
* **Operations with DuckDB:** DuckDB allows one process per file, so the access CLI cannot run while the backend is up.
  Stop the service and use a one-off container (`docker compose stop backend && docker compose run --rm --no-deps --entrypoint python backend -m
  geoint.access.cli <command>`), or use the admin console for everyday work. (PostgreSQL has no such limit.)
* Backup/restore: `cli backup` (DuckDB: a directory of Parquet files; SQLite: a file) and `cli restore <path> --yes`.

## Who can do what (Fortress_SICD)
| | **User** (`watchstander`) | **Admin** (`customer_admin`) / **Super admin** (`platform_admin`) |
|---|---|---|
| Mosaic timeline, imagery, trend, assistant, alerts | assigned places, plus places the person adds | every place |
| Add places | yes; a new place is added to that person's access | yes, all monitored places |
| Start scans | no by default; an administrator can add the scan permission to a custom User role for the person's visible places | yes, all monitored places |
| Alerts (bell, list, detail, export) | assigned places and places the person adds; read-state is per user | all; alert e-mail settings |
| Scan assigned places: start and view its scoped progress | only when the scan permission is added to the person's role; never other users' place details | yes, all monitored places |
| Scan settings, run history, pause/cancel/resume, automatic schedule | never (403, UI not shown) | yes (the automatic scan itself is OFF) |
| GIS workstation, processing, SQL, change-detection runs | no | yes (Super admin also PostGIS / ML) |
| Users, sector assignments, roles, audit, system | no | yes |
| Locations: add / edit / disable / remove (Admin console -> Locations) | Users can add; only the creator receives the new place. Editing, disabling and removing are admin-only. | yes |
| Place & scan activity: who added or changed a place, started a scan, or controlled it | no | yes |
| Border or region scans, scan schedule, pause/cancel/resume | no | yes |
Sign-in is a **username** (or an e-mail address) + password for everyone; people without an e-mail address use a username, and an administrator can rename a person's username in Users -> Details. There is no authenticator app and no repeated confirmation; the engine can still
ask for the password again before sensitive actions (`step_up_minutes` in the module's `access.json`; 0 = never). There is no two-step (MFA) sign-in. The old `analyst` and `regional_operator` roles no longer exist: on start-up anyone who still held it becomes a User (`retired_roles` in the module's access policy). A person holding a higher standard role and a lower one keeps only the higher at start-up (`implied_roles` in the same policy). Everything is enforced by the server on every request (deny-by-default route
table, region checks on every id-addressed resource including change-detection outputs); the UI only mirrors it.

## Modes (`GEOINT_ACCESS_MODE`, overrides `access.json`)
* `off` – no login. Use only for isolated development or a deliberately open GeoInt-only deployment; the supplied `.env.example` selects `enforce` for Fortress.
* `shadow` – evaluates every request, logs `WOULD_DENY`, never blocks. Run ≥ 3 days and review.
* `enforce` – deny-by-default route policy, login required.
Roll back by setting `off` and restarting.

## Required secrets (shadow/enforce)
`ACCESS_PEPPER` (≥ 32 chars); the `*_FILE` variant is supported; rotate with
`*_PREVIOUS`. It is never stored in the database or git.

## First administrator
`GEOINT_BOOTSTRAP_ADMIN_EMAIL/PASSWORD` (consumed only while there are no users — remove afterwards) or
`python -m geoint.access.cli create-admin --email you@example.org`.
The first sign-in forces a new password.

## What is enforced
scrypt + peppered passwords with a policy (length 10+, an uppercase letter, a lowercase letter, a number and a symbol, blocklist, "contains your name/e-mail", history), opaque
server-side sessions, CSRF header + Origin check, login throttling/lockout, step-up for sensitive actions, RBAC
(`geoint.*` and `<module>.*`), region ACL on `location_id` (alerts, mosaics, trend, assistant, runs, artifacts),
service accounts, hash-chained audit with verification, baseline response headers (`nosniff`, `no-referrer`), admin API
and console (`/admin/`). The module's own URL prefix is always inside the guard, whatever its manifest says.

## Daily scan: admin-only and OFF by default
* The automatic daily scan is **off**, strictly. The only switch is the stored scan setting: it starts off, it can be turned on only by a
  signed-in administrator who **re-enters their own password** (`POST /fortress/scan/auto`; throttled and audited as `auth.confirm` and
  `scan.auto_enable`), and turning it off never asks. There is no environment variable that turns it on, and an "on" that no administrator
  ever confirmed (left over from the old environment switch) is switched off at startup. With it off the scheduler claims no scheduled or
  retry runs and never starts stale queued rows; the background alert scanner idles; only a run an administrator has just queued by hand
  (within 30 minutes) is honoured.
* A User needs `geoint.scan.run` to start standard scans and see only their visible places' progress. Admin and Super admin can
  see all scan progress and control runs. Scan settings, run history, scheduling, pause/cancel/resume and border or region
  operations remain administrator-only; Users without scan permission receive 403 and do not see scan controls.
* A fresh install now seeds a disabled default scan configuration (before, the settings API answered 503 until one existed).

## Production state and routine operations
* Live mode is `enforce` (`.env`: `GEOINT_ACCESS_MODE=enforce`, `ACCESS_PEPPER`; the secret is copied into every
  backup as `env.backup`, mode 600 — without it the stored passwords cannot be used).
* The automatic daily scan is OFF (turned on only from the admin console with a password): no scheduler work, the background alert scanner idles. Admins and Users with
  the custom scan permission can start standard scans within their access scope. NAS imagery is mounted read-only; a manual scan only adds new output folders.
* Add a user: Admin console -> Users -> Add user. Either set a temporary password now (the person must choose their own at the first sign-in) or send a one-time invitation link; the User role is preselected. Then Regions -> User access -> pick their sectors (places, groups, places along a border).
* Add a monitored location: Admin console -> Places -> Add place: a name and `lat, lon` pasted from a map (radius defaults to 3 km).
  It shows up in the timeline, trend and Regions immediately, ready to assign to users; imagery follows with the next scan/ingest. A location
  added by mistake (no imagery yet) can be removed; the original 89 can only be disabled for scans.
* The assistant is limited to the account's sectors: totals and rankings are over those sectors only, and a question naming any other sector
  gets a fixed reply listing the user's own sectors (no model call, no data).
  Remove access: disable the user (their sessions end at once). Forgot password: the public reset form sends a single-use link to the account's e-mail; an administrator can issue a reset link for username-only accounts.
* The Origin check is enforced and the session cookie is HttpOnly + SameSite=Lax. Over plain HTTP the cookie cannot be `Secure`: put TLS
  in front (reverse proxy) when the site leaves the trusted network, and set `GEOINT_PUBLIC_BASE_URL` to the https URL.

## Rollout checklist
1. Set secrets, run in `shadow`, review the log. 2. Create the admin via CLI. 3. Switch to `enforce` and restart.
4. Remove bootstrap variables. 5. Back up the database (the `access` schema is inside it) and the data dir.

## Known limits
Persona mode switcher (one account acting in several UI personas) is not built; the module's `locked` list currently
protects settings that are not editable anywhere (there is no settings-edit endpoint), so M7 is vacuous; no request rate
limit beyond login throttling (put one at the reverse proxy); the mosaic-timeline plugin source still lives in
`frontend/geoint/packages/plugins` (the customer activates it).
