# DB changes for the separation (NOT applied; each needs the user's explicit "yes" and the DBA)

| File | What | Verified |
|---|---|---|
| `lane_roles.sql` | ADDITIVE: one non-superuser role per lane with rights only on its own schema, and the lane's `search_path` (SATP needs `raw, public`, G-62); no existing account touched | (1) on a copy of the real `raw` schema: can insert into raw, refused on tmc / app_users, cannot create roles. (2) 01/12 shadow run: news and ADS-B lanes ran as `collector_news` / `collector_adsb` on the live-catalog schemas and wrote normally. Two non-fatal start-up DDLs fail as non-owner: GDELT's `CREATE SCHEMA IF NOT EXISTS raw` (pipeline DB log stays queued locally) and ADS-B's start-up `ALTER TABLE` migrations (columns already exist in prod). Fix upstream / run migrations as a deploy step |

Order: create roles -> set passwords with `\password` -> put them in the lane's SOPS secrets -> switch one lane at
cutover (its old job stops) -> after all lanes run on their own roles: rotate `news-media` / `social-media` / `adsb_admin`
and revoke SUPERUSER (G-51), which affects the app too, so it is planned with the app deploy.
Flight DB (`collector_adsb`, schema `flight_tracking_adsb`): same script. The DB already sets `search_path = flight_tracking_adsb, public`
at database level. Today every flight client (4 hosts) uses the superuser `adsb_admin` (01/12 read-only check).
