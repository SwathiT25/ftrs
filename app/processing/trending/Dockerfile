# Trending (News Engine) ingest service. Build context = processing/trending.
#   docker build -t fortress/trending:dev processing/trending
# data/geo (Natural Earth) is fetched by fetch_data.sh and mounted read-only at /app/data/geo by processing/compose.yml.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 TZ=UTC
WORKDIR /app
COPY deploy/requirements-news.txt /tmp/requirements-news.txt
RUN pip install -r /tmp/requirements-news.txt
COPY scripts /app/scripts
COPY data/publisher_registry.csv /app/data/publisher_registry.csv
RUN useradd --system --uid 10001 --home /state engine && mkdir -p /state /app/data/geo && chown -R engine /state
USER engine
ENV NEWS_STATE_DIR=/state
VOLUME ["/state"]
CMD ["python", "scripts/news_service.py", "run"]
