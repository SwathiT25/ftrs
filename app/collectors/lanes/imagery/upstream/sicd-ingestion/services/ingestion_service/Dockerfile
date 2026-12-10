# ingestion_service: its OWN image (separate from satellite_imagery_service). No GPU, no system GDAL (the rasterio wheel carries its own): small and fast to rebuild.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# numpy (via shapely) starts one math thread per core by default; the container is small and its process count is capped. One is plenty here.
ENV OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
# rasterio (the night GeoTIFF of the processing stage) needs the XML library; everything else it needs ships in its wheel
RUN apt-get update && apt-get install -y --no-install-recommends libexpat1 && rm -rf /var/lib/apt/lists/*
RUN useradd -u 1000 -m ingest && mkdir -p /data/ingest && chmod 1777 /data/ingest
WORKDIR /app
COPY pyproject.toml ./
COPY src/ ./src/
# NightLight_Live's API code and the change-detection tools, so the crawler holds every night-light function itself
COPY service/ ./service/
COPY tools/ ./tools/
RUN pip install --no-cache-dir .
ARG GEOINT_CUSTOMER_REV=unversioned
LABEL geoint.component="ingestion_service" geoint.rev="${GEOINT_CUSTOMER_REV}"
USER ingest
ENV INGEST_LEDGER_PATH=/data/ingest/ledger.sqlite PYTHONPATH=/app/service
EXPOSE 8780
CMD ["python", "-B", "-m", "ingestion_service.main", "serve"]
