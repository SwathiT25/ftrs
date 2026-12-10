# Build context = the repo root:  docker build -f processing/translate/Dockerfile -t fortress/translate:dev .
FROM python:3.12-slim
WORKDIR /app
COPY processing/translate/service/requirements.txt /tmp/req.txt
RUN pip install --no-cache-dir -r /tmp/req.txt
COPY backend/translator_backend /app/translator_backend
COPY processing/translate/service/app.py /app/app.py
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 TRANSLATE_CACHE_ENABLED=false
USER 10002
EXPOSE 8048
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8048"]
