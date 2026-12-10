# syntax=docker/dockerfile:1.7
# One image for the news lane (GDELT needs a browser fallback; KeywordScout uses browsers).
ARG BASE=fortress/collector-base-browser:dev
FROM ${BASE}
COPY lanes/news/upstream/gdelt/ /app/news/gdelt/
COPY lanes/news/upstream/satp/ /app/news/satp/
COPY lanes/news/upstream/trusted/ /app/news/trusted/
COPY lanes/news/requirements-trusted-extra.txt lanes/news/constraints-trusted.txt /tmp/
# Q-X19: exact versions of the tested image (locks/); a rebuild installs these, not whatever resolves that day
COPY lanes/news/locks/ /tmp/locks/
# the GDELT run scripts expect $PROJECT_DIR/venv/bin/python
# (SATP has no requirements file: its deps below were read from its imports. No comments inside a continued RUN line:
#  Docker joins the lines first, and an inline # there swallowed the chown that followed it.)
RUN python -m venv /app/news/gdelt/gdelt_scraper/venv \
    && PIP_CONSTRAINT=/tmp/locks/gdelt-venv.txt /app/news/gdelt/gdelt_scraper/venv/bin/pip install --no-cache-dir -r /app/news/gdelt/gdelt_scraper/requirements.txt \
    && PIP_CONSTRAINT=/tmp/locks/system.txt pip install --no-cache-dir -c /tmp/constraints-trusted.txt -r /app/news/trusted/requirements.txt -r /tmp/requirements-trusted-extra.txt \
    && PIP_CONSTRAINT=/tmp/locks/system.txt pip install --no-cache-dir psycopg2-binary requests beautifulsoup4 lxml python-dotenv \
    && mkdir -p /app/news/work && rm -rf /app/news/gdelt/gdelt_scraper/logs \
    && ln -s /app/news/work /app/news/gdelt/gdelt_scraper/logs \
    && chown -R fc:fc /app
# GDELT keeps its logs, checkpoint (hourly_pipeline_state.ist), lock and DB-log spool in gdelt_scraper/logs: the root
# filesystem is read-only, so that path points at the news-work volume (the checkpoint survives restarts).
# the kit again as the last layers: a kit change rebuilds seconds here, not the lane's dependencies
COPY kit /opt/kit
RUN pip install --no-cache-dir --no-deps --force-reinstall /opt/kit
COPY lanes/news/feeds.yaml /etc/fortress/feeds.yaml
USER fc
CMD ["/etc/fortress/feeds.yaml"]
