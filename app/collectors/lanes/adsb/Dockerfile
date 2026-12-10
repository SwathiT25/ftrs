# syntax=docker/dockerfile:1.7
ARG BASE=fortress/collector-base-http:dev
FROM ${BASE}
# WITH_TORCH=1 keeps today's behaviour (the ingestor writes tactical_flight_predictions with the trajectory model).
ARG WITH_TORCH=1
COPY lanes/adsb/upstream/adsb-backend/backend/ /app/backend/
# Q-X19: exact versions of the tested image (locks/); cleared again after the installs
COPY lanes/adsb/locks/ /tmp/locks/
ENV PIP_CONSTRAINT=/tmp/locks/system.txt
# The ingestor's own requirements.txt is incomplete (pandas, dotenv, shapely, curl_cffi, psycopg 3 are missing);
# pins come from backend/requirements.txt (frozen on Python 3.10). Without python-dotenv, alert delivery v2 silently turns off.
RUN pip install --no-cache-dir -r /app/backend/adsb_backend/ingestor/requirements.txt \
    && pip install --no-cache-dir "pandas==2.3.3" "numpy==2.2.6" "python-dotenv==1.2.2" "openpyxl==3.1.5" "twilio==9.11.0" \
         "httpx==0.28.1" "aiohttp==3.14.3" "apscheduler==3.11.3" "pydantic==2.13.4" "PyJWT==2.13.0" "psycopg2-binary==2.9.12" \
         asyncpg shapely "psycopg[binary]" curl_cffi \
    && if [ "$WITH_TORCH" = "1" ]; then pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu; fi \
    && chown -R fc:fc /app
# the kit again as the last layers: a kit change rebuilds seconds here, not the lane's dependencies
ENV PIP_CONSTRAINT=
COPY kit /opt/kit
RUN pip install --no-cache-dir --no-deps --force-reinstall /opt/kit
COPY lanes/adsb/feeds.yaml /etc/fortress/feeds.yaml
USER fc
CMD ["/etc/fortress/feeds.yaml"]
