# syntax=docker/dockerfile:1.7
# Base for http / stream / bulk feeds. Python 3.10 matches the frozen upstream requirements.
FROM python:3.10-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends tini ca-certificates curl bash libpq5 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 fc && useradd -u 10001 -g fc -m -s /usr/sbin/nologin fc \
    && mkdir -p /data/ledger /app && chown -R fc:fc /data /app
COPY kit /opt/kit
RUN pip install --no-cache-dir /opt/kit
ENV PYTHONUNBUFFERED=1 FC_SECRETS_DIR=/run/secrets FC_PORT=8780
EXPOSE 8780
ENTRYPOINT ["tini", "--", "python", "-m", "fortress_collect", "run"]
