# NightLight JPSS Live: API + web UI + daily NASA download / processing scheduler.
# The code is baked into the image; data/, outputs/, .env and the NAS are mounted at run time (see docker-compose.yml).
FROM python:3.12-slim-bookworm

# ionice / nice (daily processing runs at low priority), curl (health check), tzdata, tini (clean signal handling, reaps child processes), libexpat1 + libgomp1 (needed by the rasterio / numeric wheels)
RUN apt-get update \
 && apt-get install -y --no-install-recommends util-linux procps curl tzdata tini libexpat1 libgomp1 \
 && rm -rf /var/lib/apt/lists/*

# Same user id as the host user, so files written to the mounted data/outputs/NAS keep the right owner (never root).
ARG APP_UID=1002
ARG APP_GID=1003
RUN groupadd -g ${APP_GID} app && useradd -u ${APP_UID} -g ${APP_GID} -m app

# The project lives at the same absolute path as on the host: config.yaml, the scheduler state and the NAS symlinks hold absolute paths.
ARG APP_DIR=/home/keerthana/thrisha/NightLight_JPSS_Live
WORKDIR ${APP_DIR}
RUN chown app:app ${APP_DIR}

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=app:app service ./service
COPY --chown=app:app tools ./tools
COPY --chown=app:app download ./download
COPY --chown=app:app README.md ./README.md

ENV PYTHONPATH=service \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Kolkata \
    MALLOC_ARENA_MAX=2 \
    OMP_NUM_THREADS=4 \
    OPENBLAS_NUM_THREADS=4 \
    POLARS_MAX_THREADS=4 \
    JPSS_HEAVY_CONCURRENCY=1

USER app
EXPOSE 8099
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8099/health || exit 1

ENTRYPOINT ["tini", "--"]
CMD ["uvicorn", "jpss_live.api:app", "--host", "0.0.0.0", "--port", "8099"]
