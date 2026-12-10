# Preprocessing service: raw granules -> processed layers. Needs write access to the NAS (data/, outputs/, raw/), no internet. Build context = repository root (see deploy/).
FROM python:3.12-slim-bookworm

# ionice / nice (processing runs at low priority), tzdata, tini (clean signal handling, reaps child processes), libexpat1 + libgomp1 (needed by the rasterio / numeric wheels)
RUN apt-get update \
 && apt-get install -y --no-install-recommends util-linux procps curl tzdata tini libexpat1 libgomp1 \
 && rm -rf /var/lib/apt/lists/*

ARG APP_UID=1002
ARG APP_GID=1003
RUN groupadd -g ${APP_GID} app && useradd -u ${APP_UID} -g ${APP_GID} -m app

ARG APP_DIR=/home/keerthana/thrisha/NightLight_Live
WORKDIR ${APP_DIR}
RUN chown app:app ${APP_DIR}

COPY preprocessing/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=app:app preprocessing/service ./service
COPY --chown=app:app preprocessing/tools ./tools
COPY --chown=app:app preprocessing/preprocessing_service ./preprocessing_service
COPY --chown=app:app shared ./shared

ENV PYTHONPATH=service:shared:. \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Kolkata \
    MALLOC_ARENA_MAX=2 \
    OMP_NUM_THREADS=4 \
    OPENBLAS_NUM_THREADS=4 \
    POLARS_MAX_THREADS=4 \
    JPSS_HEAVY_CONCURRENCY=1

USER app
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
  CMD python -c "import sys; from nightlight_shared import handoff as h; a = h.heartbeat_age_s(h.read_state('preprocessing')); sys.exit(0 if a is not None and a < 180 else 1)"
ENTRYPOINT ["tini", "--"]
CMD ["python", "-m", "preprocessing_service.main"]
