# GeoInt · Fortress Documentation

Clean index of active documentation for the **GeoInt** platform and **Fortress_SICD** customer module.

## Operations & Deployment
- [DEPLOY.md](DEPLOY.md) — Single-file (`.env`) deployment, `tools/geoint.sh` CLI, container layout (`geoint-backend-mrs`, `geoint-backend-nl`, `geoint-frontend`, `geoint-ingest`, `phoenix`), backups, upgrades, and troubleshooting.
- [EXTERNAL_SERVICES.md](EXTERNAL_SERVICES.md) — External integrations (SNSF SSO, Planet, OSM Overpass, NASA Earthdata, SMTP, LLM/Phoenix).
- [SICD_ACCESS_VIA_SNSF.md](SICD_ACCESS_VIA_SNSF.md) — Embedded SSO flow and origin/iframe trust with SNSF.

## Architecture & Access
- [GEOINT_AND_CUSTOMER_GUIDE.md](GEOINT_AND_CUSTOMER_GUIDE.md) — Separation between the neutral `geoint` platform and `fortress` customer module.
- [CUSTOMER_MODULES.md](CUSTOMER_MODULES.md) — Customer module SDK, manifests, and route registration.
- [ACCESS.md](ACCESS.md) — Access engine, session cookies, CSRF origin guards, and place/region scoping.
- [ROLES.md](ROLES.md) — Built-in roles (`platform_admin`, `customer_admin`, `analyst`, `viewer`, etc.) and permissions.

## Capabilities
- [MRS_HELP_KNOWLEDGE_BASE.md](MRS_HELP_KNOWLEDGE_BASE.md) — Complete step-by-step Medium-Resolution (MRS) user, admin, and role-based help guide (chatbot-ready).
- [MRS_DATA_SCIENTIST_ASSESSMENT.md](MRS_DATA_SCIENTIST_ASSESSMENT.md) — Satellite Data Scientist evaluation of MRS capabilities, known bugs/tech debt, and user/admin feature roadmap.
- [BORDERS.md](BORDERS.md) — Border monitoring blocks, daily scans, and border target management.
- [OSM_MONITOR.md](OSM_MONITOR.md) — OpenStreetMap area monitoring, diffs, and analytics.
- [FLIGHT_DETECTION.md](FLIGHT_DETECTION.md) — Aircraft detection models and upload/scan counting.
- [NIGHTLIGHT.md](NIGHTLIGHT.md) — Night-light (VIIRS DNB) workspace, intensity/trend/RGB/maritime workflows, and data hub.
- [NIGHTLIGHT_ALGORITHMS.md](NIGHTLIGHT_ALGORITHMS.md) — Pixel filtering, 3×3 median filter, temporal RGB (`B=T-2, G=T-1, R=T`), manual trends, and water-mask boat detection.
- [NIGHTLIGHT_PIPELINES_AND_COMPARISON.md](NIGHTLIGHT_PIPELINES_AND_COMPARISON.md) — End-to-end walkthrough of `2026-11-19` (`geoint_snsf`) and `NightLight_JPSS_Live`, plus a full side-by-side pipeline comparison.
- [JPSS_VS_SNSF_NIGHTLIGHT.md](JPSS_VS_SNSF_NIGHTLIGHT.md) — Feature-gap summary between standalone JPSS tooling and GeoInt Night-Light.
