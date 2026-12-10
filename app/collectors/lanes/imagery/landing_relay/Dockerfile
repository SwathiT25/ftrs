# Imagery landing relay (crawler zone). Stdlib HTTP server + psycopg2; no internet use at all.
FROM python:3.12-slim
RUN pip install --no-cache-dir psycopg2-binary==2.9.10 && useradd -u 10003 -m relay
COPY relay.py /opt/relay/relay.py
USER 10003
ENV PYTHONUNBUFFERED=1 RELAY_PORT=8790
EXPOSE 8790
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8790/health/live', timeout=3)"
CMD ["python", "/opt/relay/relay.py"]
