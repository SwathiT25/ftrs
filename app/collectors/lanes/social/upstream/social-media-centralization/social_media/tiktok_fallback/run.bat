@echo off
cd /d "%~dp0"
if not exist venv (python -m venv venv)
call venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
if not exist data\browser_profile (
  echo First run: log in to TikTok in the browser window.
  python login.py
)
python scraper_browser.py %*
