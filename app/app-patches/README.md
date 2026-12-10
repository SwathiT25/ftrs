> **On branch `dev-crawler` these fixes are already applied** (as the commits 172f837, c1a9522, d2bb298 on top of `60e8a84`).
> This folder is kept for reference and for applying them to another checkout.

# fortress-app: the v1.0 air-gap fixes (final files, no history)

The fortress-app repository cannot be pushed here: its **history** contains credentials. This folder carries only our
three commits on top of the team's `Dev` at `60e8a84` (branch `sep/v1.0-airgap` in the local fork), as the final
versions of the files they touch. A patch would not do: commit 2 *removes* hard-coded superuser DSNs, so its removed
lines are the secrets. Every file here was scanned (pattern scan + exact vault values): no credential.

| Commit (local fork) | What |
|---|---|
| `172f837` | ADS-B air-gap fixes: free/public proxies removed, superuser DSN defaults removed, `application_name` on connections, registry-sync flag (`ADSB_REGISTRY_SYNC_IN_API`) |
| `c1a9522` | the remaining ADS-B superuser DSNs removed (ingestor default, tests, FR24 script, test compose); `start_ingestor.sh` now fails when the password is not set (G-54) |
| `d2bb298` | ADS-B scrapers honour `HTTPS_PROXY` (aiohttp `trust_env=True`): without it FR24 and the ADS-B feeds got 0 flights behind the gateway |

Files (`files/` mirrors the repository layout):

```
backend/adsb_backend/ingestor/ingest_shakti.py
backend/adsb_backend/ingestor/scrapers/adsb_scraper.py
backend/adsb_backend/ingestor/scrapers/fr24_scraper.py
backend/adsb_backend/ingestor/start_ingestor.sh
backend/adsb_backend/main_v3.py
backend/adsb_backend/scripts/ingest_fr24_historical_tracks.py
backend/adsb_backend/test_custom_rules_and_watchlist.py
backend/adsb_backend/test_new_user_requests.py
backend/adsb_backend/test_registry_overrides_and_anomalies.py
docker-compose.test.adsb.yml
```

To apply on a clean checkout of the team's `Dev` at `60e8a84` (or later, reviewing conflicts): copy `files/` over the
repository root and review `git diff`. The ADS-B lane image (`collectors/lanes/adsb`) already contains these changes.
Once the team rewrites the fortress-app history (or rotates every credential in it), the commits themselves can be
pushed instead and this folder deleted.
