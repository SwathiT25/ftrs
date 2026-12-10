# syntax=docker/dockerfile:1.7
ARG BASE=fortress/collector-base-browser:dev
FROM ${BASE}
COPY lanes/social/upstream/social-media-centralization/ /app/
ENV PYTHONPATH=/app
WORKDIR /app/social_media
# Q-X19: exact versions of the tested image (locks/)
COPY lanes/social/locks/ /tmp/locks/
ENV PIP_CONSTRAINT=/tmp/locks/system.txt
# one venv for main.py and the scrapers it runs in-process + the separate Twitter venv main12.py expects
RUN pip install --no-cache-dir -r /app/requirements.txt aiotieba \
    && for r in */requirements.txt; do case "$r" in Official_Twitter/*|db_scripts/*) ;; *) pip install --no-cache-dir -r "$r" || echo "WARN: $r had conflicts";; esac; done \
    && python -m venv Official_Twitter/myenv && PIP_CONSTRAINT=/tmp/locks/twitter-venv.txt Official_Twitter/myenv/bin/pip install --no-cache-dir -r Official_Twitter/requirements.txt \
    && chown -R fc:fc /app
ENV PIP_CONSTRAINT=
# Runtime state the scrapers keep INSIDE their code tree (logins, browser profiles, logs). None of these paths exist in
# the repo; each becomes a link into the social-state volume so logins survive a redeploy. At cutover they are copied
# from the current social server (G-66). Anything else the scrapers write lands in the container layer (read_only is
# off for this lane only, exception E3, until v1.1 moves every path to an env var).
RUN set -e; S=/data/state;     for d in logs data pinterest/profiles whatsapp/chrome_profile instagram/data discord_scraper/discord_scraper/data C:; do       mkdir -p "$S/$d" "$(dirname "$d")"; rm -rf "$d"; ln -s "$S/$d" "$d"; done;     mkdir -p "$S/telegram" output && ln -sf "$S/telegram/session.session" telegram/session.session;     chown -R fc:fc "$S" output
# the kit again as the last layers: a kit change rebuilds seconds here, not the lane's dependencies
COPY kit /opt/kit
RUN pip install --no-cache-dir --no-deps --force-reinstall /opt/kit
COPY lanes/social/feeds.yaml /etc/fortress/feeds.yaml
USER fc
CMD ["/etc/fortress/feeds.yaml"]
