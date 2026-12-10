# If collector.py is getting blocked by Cloudflare

## 0. One-time setup

You need Docker Desktop installed and running (docker.com/products/docker-desktop).

```bash
copy .env.example .env
```
Then open `.env` and fill in `TRUTHSOCIAL_TOKEN` (preferred) or
`TRUTHSOCIAL_USERNAME` / `TRUTHSOCIAL_PASSWORD` (a throwaway account, not
your main one -- same warning as in README.md).

## Method 1 -- Cloudflare WARP

From this folder, run:
```bash
docker compose --profile warp up --build
```

What this does: starts a `warp` container (Cloudflare's own VPN client,
running headless) that exposes a SOCKS5 proxy, then runs `collector.py`
through that proxy so your traffic exits from a Cloudflare IP instead of
your own. First run downloads Docker images and can take a few minutes.

You'll see logs from both containers interleaved in your terminal. Watch
for `warp=on` type messages and normal `collector.py` logging (topic
searches, page counts, and now also `circuit_breaker_tripped` / run
`status` if the leg gets blocked systemically -- see the README's
"Run status" section). When it finishes, check:
```bash
type logs\collector.log
```
and look inside `data\truth_social_<mode>_<timestamp>.json`, or the
`status` field in `logs\run_summary_<timestamp>.json` -- `"status": "ok"`
means it actually got posts; `"blocked"` or `"empty"` means it didn't.

**To stop it:** `Ctrl+C`, then `docker compose --profile warp down`

## Method 2 -- browser-driven fallback (Botasaurus + Xvfb)

**Not currently implemented in this repo.** An earlier version of this
project referenced a `botasaurus` Docker Compose profile and a
`truth_social_botasaurus.py` script here, but neither exists in the
current codebase -- `docker-compose.yml` only defines the `warp` profile,
so `docker compose --profile botasaurus up --build` starts nothing (Compose
doesn't error on an unmatched profile filter, it just silently does
nothing). If you need this fallback, it needs to be built/restored as a
new script before this doc can point to it -- don't rely on this section
until then.

## If Method 1 fails

That likely means the block isn't purely IP-based but tied to the
truthbrush-authenticated account/token itself (rate limit / ban / expired
token), since a fresh session token bypasses the login-challenge step
specifically -- see `TRUTHSOCIAL_TOKEN` in `.env.example`. Options, in
order:

1. Extract a fresh browser session token and set `TRUTHSOCIAL_TOKEN`.
2. Try a different throwaway account.
3. Widen the sleep/retry settings via env vars (no code edit needed anymore
   -- see `.env.example`): `SLEEP_BETWEEN_PAGES`, `SLEEP_BETWEEN_VARIANTS`,
   and `CIRCUIT_BREAKER_THRESHOLD` (raise this if the run is aborting early
   on transient errors rather than a genuine block).
4. Run with `--mode rss` only while you sort out live auth -- the RSS leg
   doesn't need WARP or an authenticated account at all.
