# Social Analytics offline/batch processing worker (air-gapped processing zone).
# Runs post_enrichment, comment_enrichment, metrics_daily/bursts, cross_platform,
# entity_rollup, and entity_risk_profiles against landing_social as role `preproc`.
FROM python:3.12-slim

RUN useradd -u 10002 -m socialanalytics
WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY social_analytics /app/social_analytics

USER 10002
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "-m", "social_analytics.runner"]
CMD ["--all"]
