# Discord keyword scraper (Playwright)

Covers every channel, forum channel + forum post, thread and server your account has joined; last 24 h;
keyword match from `config/keywords.json` (68 groups / 431 phrases); dedup; monthly logs; JSON output.

## Setup
    pip install -r requirements.txt
    playwright install chromium
    python login.py            # log in once by hand (2FA/captcha OK); session saved to data/browser_profile
    python scrape.py --discover   # lists joined servers (compare with config/known_servers.json)
    python scrape.py              # one run
    python scrape.py --loop 60    # every 60 min (dedup makes overlaps harmless)
    python scrape.py --servers <id> <id> --hours 12 --headed --debug

## Outputs
- `output/YYYY-MM/run_<timestamp>.json` – each run: `meta` (stats, cutoff, servers) + `records`
- `output/YYYY-MM/all.jsonl` – monthly append-only record stream
- `logs/YYYY-MM.log` – monthly log, rotates automatically
- `data/seen.db` – dedup (message id + normalised-content hash, so crossposts aren't repeated)

Record: server/channel ids+names, `kind` (text | forum_post | thread), parent channel, message id/url,
author, timestamp, content, `matched` ({group: [phrases]}), attachment URLs, embed count.

## Config (`config/config.json`)
`window_hours`, `server_ids` ("all" or list), `exclude_server_ids`, `headless`, `delay_seconds`,
`max_scrolls_per_channel`, `max_channels_per_server`, `visit_threads`, `matched_only`
(false = save every message in the window), `dedup_*`.

## Important
- **Terms of Service:** Discord prohibits automating user accounts. The Playwright route can get the account
  rate-limited or banned. Use a dedicated account, keep the delays, don't run it aggressively.
  `bot_collect.py` is the compliant route (needs the server admin to add your bot) and shares the same
  keywords, dedup, logs and JSON format.
- You can only read servers the account has joined (and channels it can see). Joining is manual.
- Discord's web UI changes. The scraper relies on stable attributes (`href=/channels/..`,
  `aria-label`, `data-list-item-id`) and the client's own API responses, but selectors may need
  tweaks; run with `--headed --debug` to watch. Hidden spots: collapsed/virtualized sidebar sections,
  and the "Threads" button label for text-channel threads.
- Matching is whole-word/phrase, case-insensitive, hyphen = space. Short acronyms in your list
  (bra, nap, nab, tip, ncp, bei...) will produce false positives.
- Not tested against live Discord from this build environment (no network); matcher, dedup, logging and output were tested offline.
