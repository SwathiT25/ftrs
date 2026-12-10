# Dockerized botasaurus-driver fetch service -- see server.py's docstring
# for what this is for. Verified working 2026-08-25 against
# mizzima.com/bdnews24.com's real Cloudflare Turnstile challenge.
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    wget gnupg curl unzip ca-certificates \
    xvfb x11-utils python3-tk python3-dev \
    fonts-liberation libnss3 libatk-bridge2.0-0 libgtk-3-0 libgbm1 libasound2 \
    && wget -q -O /tmp/chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb \
    && apt-get install -y --no-install-recommends /tmp/chrome.deb \
    && rm /tmp/chrome.deb \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir botasaurus-driver botasaurus-humancursor fastapi "uvicorn[standard]"

WORKDIR /app
COPY botasaurus_service/server.py /app/server.py

EXPOSE 8802

# Botasaurus's own headless=True is instantly detected by Cloudflare on
# these domains (confirmed 4/4 in testing) -- Xvfb gives Chrome a real
# display to render "headed" against without ever showing a window on the
# host. Started manually (not via botasaurus's own
# enable_xvfb_virtual_display flag) at a fixed, sane resolution.
ENV DISPLAY=:99
CMD bash -c "Xvfb :99 -screen 0 1920x1080x24 -ac +extension GLX +render -noreset & sleep 2 && uvicorn server:app --host 0.0.0.0 --port 8802"
