# Crawler service: the daily NASA download. Needs the internet and write access to the NAS raw folder. Build context = repository root (see deploy/).
FROM python:3.12-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends util-linux procps curl tzdata tini libexpat1 libgomp1 \
 && rm -rf /var/lib/apt/lists/*

# Same user id as the host user, so files written to the NAS keep the right owner (never root).
ARG APP_UID=1002
ARG APP_GID=1003
RUN groupadd -g ${APP_GID} app && useradd -u ${APP_UID} -g ${APP_GID} -m app

# The project lives at the same absolute path as in the original image: config.yaml and the stored state hold absolute paths, which are not changed.
ARG APP_DIR=/home/keerthana/thrisha/NightLight_Live
WORKDIR ${APP_DIR}
RUN chown app:app ${APP_DIR}

COPY crawler/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=app:app crawler/service ./service
COPY --chown=app:app crawler/download ./download
COPY --chown=app:app crawler/crawler_service ./crawler_service
COPY --chown=app:app shared ./shared

ENV PYTHONPATH=service:shared:. \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Kolkata \
    MALLOC_ARENA_MAX=2

USER app
# healthy = the service wrote its heartbeat in the last 3 minutes
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
  CMD python -c "import sys; from nightlight_shared import handoff as h; a = h.heartbeat_age_s(h.read_state('crawler')); sys.exit(0 if a is not None and a < 180 else 1)"
ENTRYPOINT ["tini", "--"]
CMD ["python", "-m", "crawler_service.main"]
