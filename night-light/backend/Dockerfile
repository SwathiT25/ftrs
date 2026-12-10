# Backend: the FastAPI application + the hand-off bridge. No internet, no NASA download, no scheduler. Build context = repository root (see deploy/).
FROM python:3.12-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends util-linux procps curl tzdata tini libexpat1 libgomp1 \
 && rm -rf /var/lib/apt/lists/*

ARG APP_UID=1002
ARG APP_GID=1003
RUN groupadd -g ${APP_GID} app && useradd -u ${APP_UID} -g ${APP_GID} -m app

ARG APP_DIR=/home/keerthana/thrisha/NightLight_Live
WORKDIR ${APP_DIR}
RUN chown app:app ${APP_DIR}

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=app:app backend/service ./service
COPY --chown=app:app backend/tools ./tools
COPY --chown=app:app backend/download ./download
COPY --chown=app:app backend/backend_service ./backend_service
COPY --chown=app:app backend/README.md ./README.md
COPY --chown=app:app shared ./shared

ENV PYTHONPATH=service:shared:. \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Kolkata \
    MALLOC_ARENA_MAX=2 \
    OMP_NUM_THREADS=4 \
    OPENBLAS_NUM_THREADS=4 \
    POLARS_MAX_THREADS=4 \
    JPSS_HEAVY_CONCURRENCY=1 \
    JPSS_NO_SCHEDULER=1

USER app
EXPOSE 8099
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8099/health || exit 1
ENTRYPOINT ["tini", "--"]
CMD ["uvicorn", "backend_service.main:app", "--host", "0.0.0.0", "--port", "8099"]
