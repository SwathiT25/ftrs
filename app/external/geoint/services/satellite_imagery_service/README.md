# satellite_imagery_service

One big service (the SNSF `satellite_service` slot). Two sibling packages, each laid out like an SNSF service
(`platform`, `api`, `capabilities`, `workers`, `infrastructure`, `models`, `modules/<m>`):

| Package | Role |
|---|---|
| `geoint/` | MAIN. Customer-neutral engine: rastering, mosaics, stitching, GPU change detection, GIS, alerts, trend, chat, SDK, access. |
| `fortress/` | Customer add-ons for Fortress (the `fortress_sicd` customer id). Imports only `geoint.sdk`; enforced by `geoint/tests/unit/test_import_boundaries.py`. |

Python packages: `geoint` (was `satellite_imagery_service`) and `fortress` (was `fortress_sicd`). The customer **id** `fortress_sicd`
(manifest, cookies, permission ids, `GEOINT_CUSTOMER`) is unchanged on purpose.

Roles from one image: `GEOINT_ROLE=all` (default, today's behaviour), `web` (API only), `worker` (background jobs only).
Run `web` and `worker` as two containers only after the store moves to a server database (see `docs/RESTRUCTURE_PLAN.md`, phase 1b).

Tests (host has no pytest; use the test image, source mounted read-only, never the prod stack):
`docs/REVAMP_PROGRESS.md` has the exact command.
