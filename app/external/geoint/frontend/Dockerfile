# syntax=docker/dockerfile:1
# Frontend container: builds the static web app and serves it via nginx.
FROM --platform=$BUILDPLATFORM node:22-alpine AS build

WORKDIR /app

COPY package.json package-lock.json ./
COPY frontend/geoint/package.json frontend/geoint/package.json
COPY frontend/geoint/packages/core/package.json frontend/geoint/packages/core/package.json
COPY frontend/geoint/packages/map/package.json frontend/geoint/packages/map/package.json
COPY frontend/geoint/packages/plugins/package.json frontend/geoint/packages/plugins/package.json
COPY frontend/geoint/packages/processing/package.json frontend/geoint/packages/processing/package.json
COPY frontend/geoint/packages/ui/package.json frontend/geoint/packages/ui/package.json
COPY frontend/geoint/tiles-worker/package.json frontend/geoint/tiles-worker/package.json

RUN npm ci

COPY . .

ARG GEOINT_APP_BASE=/
ARG VITE_GEE_OAUTH_CLIENT_ID=
ARG VITE_MAPILLARY_ACCESS_TOKEN=
ARG VITE_WELCOME_DISABLED=
ARG VITE_GEOINT_EMBED_ORIGINS=
ARG VITE_ASSISTANT_RAG_API_URL=
ARG VITE_FORTRESS_DAILY_SCAN_UI_ENABLED=false
ARG VITE_FORTRESS_ALERT_EMAIL_UI_ENABLED=false
ARG VITE_OSM_LIVE_SERVER_BASE_URL=
ARG VITE_GEOCODING_BASE_URL=
ARG VITE_OSM_LIVE_SERVER_STYLE_URL=
ARG VITE_GEOCODING_FORWARD_URL=
ARG VITE_GEOCODING_REVERSE_URL=
# The customer UI package compiled into THIS bundle (frontend/<name>). `none` = GeoInt-only workstation (no
# customer code at all). Must match the backend image's customer (GEOINT_CUSTOMER_BUILD); at run time the UI also checks
# the server's /sidecar/customer and stays open if they disagree.
ARG VITE_CUSTOMER=fortress
ENV GEOINT_APP_BASE=${GEOINT_APP_BASE}
ENV VITE_GEE_OAUTH_CLIENT_ID=${VITE_GEE_OAUTH_CLIENT_ID}
ENV VITE_MAPILLARY_ACCESS_TOKEN=${VITE_MAPILLARY_ACCESS_TOKEN}
ENV VITE_WELCOME_DISABLED=${VITE_WELCOME_DISABLED}
ENV VITE_GEOINT_EMBED_ORIGINS=${VITE_GEOINT_EMBED_ORIGINS}
ENV VITE_ASSISTANT_RAG_API_URL=${VITE_ASSISTANT_RAG_API_URL}
ENV VITE_FORTRESS_DAILY_SCAN_UI_ENABLED=${VITE_FORTRESS_DAILY_SCAN_UI_ENABLED}
ENV VITE_FORTRESS_ALERT_EMAIL_UI_ENABLED=${VITE_FORTRESS_ALERT_EMAIL_UI_ENABLED}
ENV VITE_OSM_LIVE_SERVER_BASE_URL=${VITE_OSM_LIVE_SERVER_BASE_URL}
ENV VITE_GEOCODING_BASE_URL=${VITE_GEOCODING_BASE_URL}
ENV VITE_OSM_LIVE_SERVER_STYLE_URL=${VITE_OSM_LIVE_SERVER_STYLE_URL}
ENV VITE_GEOCODING_FORWARD_URL=${VITE_GEOCODING_FORWARD_URL}
ENV VITE_GEOCODING_REVERSE_URL=${VITE_GEOCODING_REVERSE_URL}
ENV VITE_CUSTOMER=${VITE_CUSTOMER}

RUN npm run build

# The customer's locked UI profile (frontend/<customer>/admin-profile.json) travels with the build; a GeoInt-only
# build (VITE_CUSTOMER=none) simply has none and stays open.
RUN mkdir -p /out/profile && { [ -f "frontend/${VITE_CUSTOMER}/admin-profile.json" ] && cp "frontend/${VITE_CUSTOMER}/admin-profile.json" /out/profile/ || true; }

FROM python:3.12-slim-bookworm AS runtime
ARG GEOINT_CUSTOMER_REV=unversioned
LABEL geoint.component="frontend" geoint.rev="${GEOINT_CUSTOMER_REV}"

# nginx's default is one worker per CPU core (~100 on a large host); this app needs a handful (worker_processes 4 below).
RUN apt-get update \
  && apt-get install -y --no-install-recommends nginx openssl \
  && rm -rf /var/lib/apt/lists/* \
  && rm -f /etc/nginx/sites-enabled/default \
  && sed -i '/^[[:space:]]*access_log[[:space:]]/d' /etc/nginx/nginx.conf \
  && sed -i 's/^worker_processes .*/worker_processes 4;/' /etc/nginx/nginx.conf

COPY frontend/geoint/docker/nginx.conf /etc/nginx/conf.d/default.conf
COPY frontend/geoint/docker/frontend-entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh \
  && printf '# Basic Auth disabled (GEOINT_AUTH_USER/GEOINT_AUTH_PASSWORD not set).\n' > /etc/nginx/geoint-auth.conf \
  && printf '# TLS disabled until the entrypoint decides.\n' > /etc/nginx/geoint-tls.conf \
  && printf '# No forced HTTPS redirect.\n' > /etc/nginx/geoint-https-redirect.conf \
  && printf '# AI proxy disabled (GEOINT_AI_URL not set).\n' > /etc/nginx/geoint-ai-proxy.conf \
  && printf '# No extra module proxy (GEOINT_MODULE_API_PREFIX not set).\n' > /etc/nginx/geoint-module-proxy.conf
COPY --from=build /out/profile/ /etc/geoint/
COPY --from=build /app/frontend/geoint/dist /usr/share/nginx/html

EXPOSE 80 443

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1/healthz', timeout=4).status==200 else 1)" || exit 1

CMD ["/usr/local/bin/entrypoint.sh"]
