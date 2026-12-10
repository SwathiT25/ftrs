FROM python:3.12-slim

ARG APP_UID=1002
ARG APP_GID=1003

RUN apt-get update && apt-get install -y --no-install-recommends \
    libeccodes0 libeccodes-dev gdal-bin libgdal-dev gcc g++ \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g ${APP_GID} -o appuser \
    && useradd -u ${APP_UID} -g ${APP_GID} -o -m -d /home/appuser appuser

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config/ ./config/
COPY crawler/ ./crawler/
COPY server/ ./server/
COPY ops/ ./ops/

RUN mkdir -p /app/data && chown -R appuser:appuser /app

USER appuser

EXPOSE 8082

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8082/health', timeout=3)" || exit 1

CMD ["sh", "-c", "exec python -u -m uvicorn server.api_server:app --host 0.0.0.0 --port 8082 --workers ${UVICORN_WORKERS:-2}"]
