# Night Light module — the embedded Nightlight app

Date: 02-12-2026

The **Night Light** module is the separately hosted Nightlight app, shown in an iframe inside the platform shell
(`AppLayout`) so the left nav rail stays visible. It replaced the mock-data "Night Light Satellite" page.

## Where it is

| | |
|---|---|
| Route | `/nightlight`; the old `/night-light-satellite` redirects there |
| Nav rail | **Nightlight**, directly after Satellite Imagery (`src/layout/SideNavBar.jsx`, icon `public/icon_1_orbit.png`) |
| Page | `src/pages/Nightlight/Nightlight.jsx` |
| Address | `VITE_NIGHTLIGHT_URL` in the root `.env` (baked in at build time; http(s) only, no credentials; quote the value, because unquoted dotenv drops everything from `#`, so `#layers` is lost). Unset: `http://10.10.180.241:8099/#layers`. An invalid value shows "Night Light unavailable" |
| Access | Module key **`night-light-satellite`**, the key the old page used, so existing module permissions carry over. The rail item and the route both check it (`RequireModuleAccess`) |

## Notes

- The iframe is plain `http://`. Browsers block it if the platform itself is served over https; serve the app
  over https or proxy it same-origin (as `/social-app/` is) before that happens.
- The Nightlight app does its own sign-in (if any); the platform passes it nothing.
- Deploy: rebuild the frontend image and replace the `social-media-frontend` container. Do not use
  `docker compose up` here — `docker-compose.yml` has drifted from the live deployment (see `CLAUDE.md`).
