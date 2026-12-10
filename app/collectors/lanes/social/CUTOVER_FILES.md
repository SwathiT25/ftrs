# Social lane: files that exist only on the social server (G-66)

Found by running the lane in shadow on 01/12/2026 with the code from git only. Every path below was reported missing
by the scrapers. Without them the lane starts, runs every stage, and **collects and ingests nothing**, with most
platforms reporting "OK". The worst one is `mapping/*.json`: ingest says `[SKIP] No mapping file` and moves on.

Since 24/08/2026 (upstream commit b173236, "Scope locally-tracked files to frontend/backend only") these files are
deliberately untracked on the server, so the server copy is the only copy.

## What to copy (with pazil, at cutover, from the social server's `social_media/` folder)

| Group | Paths (relative to `social_media/`) | Holds |
|---|---|---|
| Ingest field mappings | `mapping/*.json` (24 files), `unified_social_media_schema_v1_3.json` | how each platform's JSON becomes table columns |
| Platform configs (targets) | `facebook/config/config.json`, `facebook/config/facebook_profile.json`, `telegram/config/config.json`, `whatsapp/config.json`, `Mastodon_Social/config/hashtag.json`, `BaiduVideo/config/config.json`, `BaiduTieba/config/config.json`, `x-crawler/config/keywords.json`, `Official_Twitter/config/input.json`, `YOUTUBE1/config/youtube_channels.json`, `YOUTUBE1/config/youtube_keywords.json` | keywords, channels, profiles |
| Per-platform env files (secrets) | `.env`, `db_scripts/.env`, `facebook/.env`, `linkedIn/.env`, `BaiduImage/.env`, `ChirpWire/.env`, `RocketChat/.env`, `Weibo/.env`, `YOUTUBE1/.env` (+ any other `*/.env`) | API tokens, cookies, DB settings. **Do not copy as files**: move each key into `social-providers.env` (SOPS); DB keys are replaced by the lane role (`DB_*`, `env_alias`) |
| Logins (sessions) | `telegram/session.session`, `instagram/data/sessions/session.json`, `whatsapp/chrome_profile/`, `pinterest/profiles/`, `discord_scraper/discord_scraper/data/browser_profile/`, `data/browser_profile/`, `x-crawler/config/storage_state.json` | logged-in accounts; copy into the `social-state` volume (the image links these paths there) |
| Whole projects not in git | `kashmirfight/` (Element/Matrix collector) | code + config |
| App code copied in | `app/` (from the Fortress backend; used only by the embed stage; untracked on the server) | not needed in the crawler: embedding moves to the app side (G-68). **Done 02/12:** copied read-only into `fortress-appside/vendor/social_embed/`, run by `enrich.social_embed` |
| Services on the server | translate service on `localhost:8048` | translation moves to the app side with embedding (G-68) |

## Command (run by pazil on the social server, read-only)

```bash
cd "<social server path>/social_media"
tar czf /tmp/social-cutover-$(date +%Y%m%d).tgz \
  mapping unified_social_media_schema_v1_3.json \
  facebook/config telegram/config whatsapp/config.json Mastodon_Social/config BaiduVideo/config BaiduTieba/config \
  x-crawler/config Official_Twitter/config YOUTUBE1/config \
  telegram/session.session instagram/data/sessions whatsapp/chrome_profile pinterest/profiles \
  discord_scraper/discord_scraper/data/browser_profile data/browser_profile kashmirfight \
  $(find . -name .env -not -path './app/*')
```

The archive contains secrets and logins: move it only over the agreed channel, extract on the crawler host into the
`social-state` volume and the SOPS file, then delete it. Afterwards the lane must show non-zero rows per platform
(baseline doc 14 §7.2).

## v1.1 (owner)

Track every non-secret file above in git (mappings, configs, `kashmirfight/`), read every secret from the
environment, and every login path from one env var (`SOCIAL_STATE_DIR`).

## Checked on the server 02/12/2026 (read-only, over SSH as pazil; nothing written there)

- **Live path:** `/home/pazil/Social-Media-centralization/social_media`, `main12.py` from cron every 5 min under
  `flock` + `xvfb-run`, venv `.venv`. Git branch `Centralization` at `a9859c0` (same date as our import `cc8a3ae` from
  `main`: compare before cutover), **189 untracked/modified paths**. Three other copies exist (`Social Media/`,
  `Social_Media/`, `Social_media2.0/`); they are not what runs.
- **Present:** every path in the table above except `data/browser_profile` (probably created on first use).
  24 mapping files. Sizes: `whatsapp/chrome_profile` 2.4 GB, `pinterest/profiles` 1.8 GB,
  `discord_scraper/.../browser_profile` 562 MB.
- **`.env` files: 26, not 9:** `.env`, `BaiduImage`, `BaiduTieba`, `BaiduVideo`, `ChirpWire`, `db_scripts`, `facebook`,
  `gemma_Topic_labelling`, `instagram`, `linkedIn`, `Official_Twitter`, `pinterest`, `reddit`, `RocketChat`, `snapchat`,
  `telegram`, `tiktok`, `tiktok_fallback`, `translation`, `Truecaller`, `truth_social`, `WeChat`, `Weibo`, `whatsapp`,
  `x-crawler`, `YOUTUBE1`. All go into `social-providers.env` (SOPS), none into git.
- **Configs are not all secret-free:** `facebook/config/config.json`, `facebook_profile.json` and `whatsapp/config.json`
  hold cookie/token/session fields. Copied (configs + mappings + schema, 563 KB) into the gitignored
  `lanes/social/server-files/20261202/` only; split their secret fields into the secrets file before anything is tracked.
- **`kashmirfight`** is a link to `element/kashmirfight` (198 MB): a logged-in Element browser profile plus a data
  backup, not code. Treat it as a login (below).
- **Logins are NOT copied before cutover:** running the same Telegram/Instagram/WhatsApp/Element session from a second
  place while the server still uses it can log those accounts out or get them flagged. Copy them at cutover, after the
  server's cron is stopped, straight into the `social-state` volume.
