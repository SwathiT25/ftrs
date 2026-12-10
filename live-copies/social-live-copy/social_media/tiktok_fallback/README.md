# TikTok Keyword Scraper (headless, logged-in browser profile)

Main script: `scraper_browser.py` (Playwright, persistent logged-in profile).
`scraper.py` holds shared settings/helpers (and an older TikTok-Api based runner that TikTok often blocks).

## Features
- Keywords/groups from `keywords.json`
- 24h filter (`hours_back` in config.json, or `--hours N`)
- Deduplication within a run and across runs (`data/seen_ids.json`)
- JSON output: `output/tiktok_<date>_<time>.json`
- Monthly logs: `logs/scraper_YYYY-MM.log`
- Headless after one-time login

## Setup (Windows, VS Code)
Open THIS folder (the one containing scraper.py) in VS Code, then in the terminal:
```
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
```
1. Connect ExpressVPN to a specific city (Singapore / London / US) and confirm tiktok.com loads in Chrome.
2. Log in once (use a spare account):  `.\venv\Scripts\python.exe login.py`
3. Test:  `.\venv\Scripts\python.exe scraper_browser.py --limit-keywords 2 --show`
4. Full headless run:  `.\venv\Scripts\python.exe scraper_browser.py`

Options: `--group "balochistan insurgency"`, `--hours 48`, `--show` (visible browser).
VS Code: Run and Debug panel has ready configs for each step.

## Troubleshooting
- "no API responses captured": login expired or captcha -> rerun login.py, or use --show.
- Timeouts / ERR_CONNECTION_CLOSED: VPN server blocked; pick another city.
- Full run of ~430 keywords takes an hour or more. Tune delay_between_keywords / scroll_rounds.
- Unofficial scraping violates TikTok ToS and may break anytime; public data only, moderate rates.
