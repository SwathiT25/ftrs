# syntax=docker/dockerfile:1.7
# Base for browser / session feeds. Python 3.12 (Ubuntu 24.04): the social pipeline needs >= 3.11
# (Weibo's apify-client 3.x runs on the same interpreter as main.py). Playwright + Chromium from the base image;
# Chrome for Testing + matching chromedriver for the Selenium scrapers (WhatsApp Web); Xvfb for headful flows.
FROM mcr.microsoft.com/playwright/python:v1.49.1-noble
ARG CFT_CHANNEL=Stable
RUN apt-get update && apt-get install -y --no-install-recommends tini xvfb xauth fonts-noto-cjk python3.12-venv unzip curl jq \
    && rm -rf /var/lib/apt/lists/* \
    && url_json=https://googlechromelabs.github.io/chrome-for-testing/last-known-good-versions-with-downloads.json \
    && for p in chrome chromedriver; do \
         u=$(curl -fsSL $url_json | jq -r ".channels.${CFT_CHANNEL}.downloads.${p}[] | select(.platform==\"linux64\") | .url"); \
         curl -fsSL "$u" -o /tmp/$p.zip && unzip -q /tmp/$p.zip -d /opt && rm /tmp/$p.zip; done \
    && ln -sf /opt/chrome-linux64/chrome /usr/local/bin/google-chrome && ln -sf /opt/chromedriver-linux64/chromedriver /usr/local/bin/chromedriver \
    && (id -u 1000 >/dev/null 2>&1 && userdel -r "$(id -nu 1000)" || true) \
    && groupadd -g 10001 fc && useradd -u 10001 -g fc -m -s /usr/sbin/nologin fc \
    && python3 -m venv /opt/venv && mkdir -p /data/ledger /app /data/sessions && chown -R fc:fc /data /app
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 FC_SECRETS_DIR=/run/secrets FC_PORT=8780 DISPLAY=:99 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
COPY kit /opt/kit
RUN pip install --no-cache-dir /opt/kit playwright==1.49.1
EXPOSE 8780
ENTRYPOINT ["tini", "--", "sh", "-c", "Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp & exec python -m fortress_collect run \"$@\"", "--"]
