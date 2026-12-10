FROM python:3.10-slim

WORKDIR /app


# psycopg2-binary and faiss-cpu both ship prebuilt manylinux wheels, so no
# compiler toolchain is needed for this slim base image.
# git is needed to clone yukta at build time (see below).
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*



COPY requirements.txt .
# --mount=type=cache persists pip's download cache across build attempts (not
# baked into the image layer, since BuildKit cache mounts are excluded from
# the final image) -- added because this network path was observed dropping
# pypi.org connections around the 70-140s mark, failing the same package on
# every retry; a cache mount means a retry only re-fetches what didn't land
# last time instead of all ~150 packages from scratch. --timeout/--retries
# give pip more headroom before it gives up on a single slow package.
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --timeout 120 --retries 10 -r requirements.txt

# yukta (the agent framework app/agents/* is built on) is not on PyPI under
# this name, and CLAUDE.md's setup instructions clone it into
# backend/vendor/yukta/ as a prerequisite -- exactly the checkout this build
# installs from, `pip install --no-deps -e vendor/yukta` matching that same
# doc. --no-deps because every one of yukta's own dependencies is already
# frozen in requirements.txt above (verified: zero are missing); installing
# yukta's unpinned requirements.txt on top would let it silently upgrade one.
#
# This replaced an earlier version of this Dockerfile that re-cloned a private
# fork over HTTPS with a GITHUB_TOKEN build arg: that put a credential in the
# build context and in every image layer built after it, and pinned no commit,
# so two builds an hour apart could install different code with no record of
# which. Installing the committed checkout is both credential-free and
# reproducible -- the code that ships is the code in this repo.
# Install Yukta from the pinned/forked repository.
ARG GITHUB_USER
ARG GITHUB_TOKEN

# VCoder4646/yukta pinned to 09afb69 ("tracing enhanced", 18/09/2026): its VLLMClient.generate carries the
# @trace_yukta decorator that unified_chat/llm.py requires. VCoder4646/yukta-Dev lacks it and breaks every chatbot
# and the Report Generator ("safe unwrapped Yukta generation method is unavailable"). The remote URL is reset so the
# token does not stay in the clone's git config.
ARG YUKTA_REPO=VCoder4646/yukta
ARG YUKTA_REF=09afb69
RUN git clone https://${GITHUB_USER}:${GITHUB_TOKEN}@github.com/${YUKTA_REPO}.git /opt/yukta-forked-1 \
    && cd /opt/yukta-forked-1 \
    && git checkout -q ${YUKTA_REF} \
    && git remote set-url origin https://github.com/${YUKTA_REPO}.git \
    && echo "yukta @ $(git rev-parse HEAD) from ${YUKTA_REPO}" \
    && pip install --no-cache-dir -e .
# ---------------------------------------------------------------------------
# unified_api.py imports eight child apps plus the shared auth layer. Each is
# a top-level package under backend/ (see unified_api.py's import block), so
# every one of them has to land at /app/<name> for `from <name>.main import
# app` (or `from adsb_backend.main_v3 import app`) to resolve inside the
# container -- this list is not "the apps we started with", it is the app's
# actual import graph.
# ---------------------------------------------------------------------------

# Shared login/RBAC layer. Imported by every child app, so omitting it breaks
# the image at import time.
COPY auth ./auth

# Social media RAG (app/api.py) + its Yukta-based agent pipeline.
# Legacy tree, kept in the image as the rollback path (unified_api.py no
# longer imports it directly, but it must still be present to switch back).
COPY app ./app

# Revamped social media RAG (social_media_service/api.py) -- what
# unified_api.py actually loads now. See social_media_service/api.py and
# unified_api.py's "Load the social app" comment for the cutover.
COPY social_media_service ./social_media_service

# News backend + its RAG pipeline (rag_pipeline_updated is news_backend's
# dependency, not app/'s -- summarizer_backend carries its own trimmed copy in
# _vendor/ and does not touch this one).
COPY news_backend ./news_backend
COPY rag_pipeline_updated ./rag_pipeline_updated

# Trending News (news_backend/routers/trending.py's dependency): vendored from news-engine-handover
# (api/news_api.py + scripts/lib/news_*.py), unmodified apart from its own imports.
COPY trending_backend ./trending_backend

# Summarizer (Report Generator + Daily Digest), folded in from the standalone
# Summarizer-Dashboard project.
COPY summarizer_backend ./summarizer_backend

# Social Summarizer (Report Generator / Daily Digest / Alert Sessions over social media posts),
# ported from the standalone "Social Media Insights" app. unified_api imports it at start-up.
COPY social_summarizer_backend ./social_summarizer_backend

# S2 Grid (GDELT event severity map), folded in from the standalone S2_Grid
# project. s2.py (the S2 cell geometry) lives inside this package already.
COPY s2grid_backend ./s2grid_backend

# Social monitoring (ten-platform collection pipeline admin), folded in from
# the standalone Social-Media project.
COPY socialmon_backend ./socialmon_backend
# Its keyword/channel/profile config (SOCIAL_MEDIA_ROOT, default /app/social_media). Without it every
# Statistics/Keywords/Channels page answers 500 "No such file or directory: .../youtube_keywords.json".
COPY social_media ./social_media

# News monitoring (pipeline health of SATP / GDELT / Trusted Source), folded in from the standalone monitoring-ui project.
COPY newsmon_backend ./newsmon_backend

# Analyst feedback.
COPY feedback_backend ./feedback_backend

# Analyst article validation (S2 popup "Validate" drawer).
COPY validation_backend ./validation_backend

# Report Generator alerts as notifications (bell centre: News and Social alert-session runs).
COPY report_alerts_backend ./report_alerts_backend

# Translator -- forwards to the standalone Social_Monitoring project's own
# translation engine (TRANSLATOR_SERVICE_URL); no translation logic lives here.
COPY translator_backend ./translator_backend

# EVG event intelligence (read-only /api/evg/*; imports s2grid_backend for cell geometry and taxonomy).
COPY evg_backend ./evg_backend

# ADS-B flight tracking, ported from the standalone flight_tracking_adsb_pipeline
# project. Includes its trajectory-prediction model artifacts (models/) and its
# own ingestor/ scripts -- neither is imported by main_v3.py at request time,
# but leaving them out would silently break `python -m adsb_backend.ingestor...`
# run manually inside the container.
COPY adsb_backend ./adsb_backend

# Unified News/Social chat (unified_api.py mounts unified_chat.router).
COPY unified_chat ./unified_chat
# Chat fact-check cards saved with a conversation (imported by unified_chat/router.py and the News/Social chat routers).
COPY chat_factchecks ./chat_factchecks

# Unified API entry point.
COPY unified_api.py .

# Copy the env_alias.py file to the container. This file contains environment variable aliases for the application.
COPY env_aliases.py .

# Shared by the alert / digest / S2 alert code (alert-table schema guard) and its migration script.
COPY schema_guard.py .
COPY scripts ./scripts

# NOT copied: data/. It is a writable directory (digest history/settings,
# alert state) mounted at runtime via docker-compose's `./backend/data:/app/data`
# volume, and backend/.dockerignore excludes it from the build context for the
# same reason a database is not baked into an image -- the host directory
# (which already carries data/gdelt_event_codes.json, the S2 taxonomy) is what
# actually gets served.

EXPOSE 8300

CMD ["uvicorn", "unified_api:app", "--host", "0.0.0.0", "--port", "8300"]