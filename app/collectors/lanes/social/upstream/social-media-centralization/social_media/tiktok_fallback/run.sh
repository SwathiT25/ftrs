#!/usr/bin/env bash
cd "$(dirname "$0")"
[ -d venv ] || python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
[ -d data/browser_profile ] || python login.py
python scraper_browser.py "$@"
