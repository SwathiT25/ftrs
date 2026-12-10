# News crawlers that live only on the crawler server (ACLED, factcheck), run from COPIES of their live folders.
# Base = the social-live image (Chromium/Playwright, Selenium, Telethon + the Telegram SOCKS sitecustomize), plus the
# few packages those two import that the social tree does not.
FROM fortress/collector-social-live:dev
USER root
RUN pip install --no-cache-dir openpyxl pandas langdetect apscheduler lxml webdriver-manager botasaurus-driver python-dateutil
USER fc
