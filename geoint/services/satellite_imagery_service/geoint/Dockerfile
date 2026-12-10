# syntax=docker/dockerfile:1.10
# Customer module build context. Compose overrides this stage with `additional_contexts: customer: ./services/<customer>` (e.g. services/satellite_imagery_service/fortress)
# so ONLY this deployment's customer module is built into the image. The default is an empty context
# (a GeoInt-only image: open workstation, no customer module).
FROM scratch AS customer

# Optional local copy of the Yukta model package (see below). Empty by default: the package is then fetched from the private repository.
FROM scratch AS yukta_src

# Satellite Intelligence Service container (FastAPI + DuckDB + GDAL + Rasterio + Yukta)
FROM pytorch/pytorch:2.11.0-cuda12.8-cudnn9-runtime

ARG TARGETARCH

# The private model package: who may read it (GITHUB_USER + the GITHUB_TOKEN build secret) and which repository it is.
ARG GITHUB_USER
ARG YUKTA_REPO=Kavin-kavi/yukta
# A branch, a tag or an exact commit id (pin a commit for reproducible production builds).
ARG YUKTA_REF=main

RUN apt-get update \
  && apt-get install -y --no-install-recommends libexpat1 tini gosu git \
  && rm -rf /var/lib/apt/lists/*

# -m creates /home/geoint: duckdb's `INSTALL spatial` needs it to exist.
RUN (userdel -r ubuntu 2>/dev/null || true) \
    && groupadd -g 1000 geoint \
    && useradd -u 1000 -g geoint -m -d /home/geoint -s /usr/sbin/nologin geoint

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src \
    # pytorch/pytorch's runtime interpreter is available on the stable system
    # path in both the CUDA image and its CPU fallbacks. Do not point conversion
    # jobs at /usr/local/bin/python, which is absent in this base image.
    GEOINT_CONVERSION_PYTHON=/usr/bin/python \
    WBW_EXTERNAL_PYTHON=/usr/bin/python \
    GEOINT_CONVERSION_ROOTS=/data \
    LOG_DIR=/app/logs/backend \
    CHATBOT_LOG_DIR=/app/logs/backend \
    CD_LOG_DIR=/app/logs/backend \
    PIP_BREAK_SYSTEM_PACKAGES=1

# Install Yukta (the private model package). Two ways, same result:
#   * default: fetched from the private repository with a BuildKit secret (GITHUB_USER + the GITHUB_TOKEN secret, never copied into the image);
#   * local:   when the build context `yukta_src` holds a copy of the package (compose: YUKTA_SRC_DIR), it is installed from there and no token is needed.
COPY --from=yukta_src / /opt/yukta-local/
RUN --mount=type=secret,id=github_token,required=false \
  set -eu; \
  if [ -f /opt/yukta-local/pyproject.toml ] || [ -f /opt/yukta-local/setup.py ]; then \
    echo "yukta: installed from the local build context"; \
    cp -a /opt/yukta-local /opt/yukta-forked-1; \
  else \
    token="$(cat /run/secrets/github_token 2>/dev/null || true)"; \
    test -n "$GITHUB_USER" || { echo "ERROR: GITHUB_USER is not set (needed to fetch Yukta)" >&2; exit 1; }; \
    test -n "$token" || { echo "ERROR: no GITHUB_TOKEN secret and no local yukta_src context: cannot fetch Yukta" >&2; exit 1; }; \
    auth="$(printf "%s:%s" "$GITHUB_USER" "$token" | base64 -w 0)"; \
    git init -q /opt/yukta-forked-1; \
    git -C /opt/yukta-forked-1 -c "http.extraheader=Authorization: Basic $auth" \
      fetch -q --depth 1 "https://github.com/${YUKTA_REPO}.git" "$YUKTA_REF"; \
    git -C /opt/yukta-forked-1 checkout -q --detach FETCH_HEAD; \
    echo "yukta @ $(git -C /opt/yukta-forked-1 rev-parse HEAD)"; \
    unset token auth; \
  fi; \
  pip install --no-cache-dir -e /opt/yukta-forked-1; \
  pip install --no-cache-dir -r /opt/yukta-forked-1/requirements.txt; \
  rm -rf /opt/yukta-forked-1/.git /opt/yukta-local; \
  chmod -R a+rX /opt/yukta-forked-1

# Install service dependencies
COPY pyproject.toml README.md ./
COPY src/ /app/src/
RUN pip install --no-cache-dir ".[gpu]" \
  && pip install --no-cache-dir "segmentation-models-pytorch>=0.3.3"

# Aircraft detection: the runtime for the model file you put in weights/aircraft/. Empty (the default) changes nothing in this image; a TorchScript model needs nothing extra.
#   --build-arg AIRCRAFT_PIP="onnxruntime-gpu"   for a model.onnx          --build-arg AIRCRAFT_PIP="ultralytics"   for a YOLO .pt (AGPL-3.0: check the licence first)
ARG AIRCRAFT_PIP=""
RUN if [ -n "$AIRCRAFT_PIP" ]; then pip install --no-cache-dir $AIRCRAFT_PIP; fi

# Customer module (backend package + its packaged config/assets), built into THIS customer's image only.
# The customer name is part of the COPY destination on purpose: it makes the build-cache key differ per
# customer, so a GeoInt-only build can never reuse a layer that contains another customer's code.
# `none` (or empty) means a GeoInt-only image. The build FAILS if the context does not match that claim.
# GEOINT_CUSTOMER_REV is a content hash of the customer module tree (set GEOINT_CUSTOMER_REV, or leave the default); it keys
# the layer so edits to the module are never masked by a stale cached COPY.
ARG GEOINT_CUSTOMER_BUILD=fortress
ARG GEOINT_CUSTOMER_REV=unversioned
COPY --from=customer / /opt/customer-${GEOINT_CUSTOMER_BUILD}-${GEOINT_CUSTOMER_REV}/
RUN set -eu; \
    d="/opt/customer-${GEOINT_CUSTOMER_BUILD}-${GEOINT_CUSTOMER_REV}"; \
    if [ -z "${GEOINT_CUSTOMER_BUILD}" ] || [ "${GEOINT_CUSTOMER_BUILD}" = "none" ] || [ "${GEOINT_CUSTOMER_BUILD}" = "_none" ]; then \
      if [ -f "$d/pyproject.toml" ]; then echo "ERROR: GeoInt-only build but the customer context contains a module" >&2; exit 1; fi; \
      echo "GeoInt-only image (no customer module)"; \
    else \
      test -f "$d/pyproject.toml" || { echo "ERROR: customer ${GEOINT_CUSTOMER_BUILD} requested but its backend package is missing from the build context" >&2; exit 1; }; \
      pip install --no-cache-dir "$d"; \
    fi
LABEL geoint.customer="${GEOINT_CUSTOMER_BUILD}" geoint.customer.rev="${GEOINT_CUSTOMER_REV}"

# The PyTorch base image includes the unrelated ``spin`` CLI, whose pinned
# click requirement conflicts with the application dependency set.  It is not
# used by GeoInt; remove it so the production image has a clean dependency
# graph instead of masking a packaging error at startup.
RUN pip uninstall -y spin || true

# Bake DuckDB's spatial extension into the image. A new deployment may have
# an empty database and no internet access when the container starts; schema
# bootstrap must be able to LOAD spatial without downloading it at runtime.
# The runtime entrypoint uses HOME=/home/geoint, so install into that user's
# DuckDB extension cache.
RUN HOME=/home/geoint python3 -c "import duckdb; c=duckdb.connect(':memory:'); c.execute('INSTALL spatial'); c.execute('LOAD spatial'); c.close()"

# Optional tools for amd64
RUN if [ "$TARGETARCH" = "amd64" ]; then \
      pip install --no-cache-dir "freestiler>=0.1.0" "whitebox-workflows>=2.0.2" || true; \
    fi

COPY migrations/ /app/migrations/

COPY gunicorn.conf.py /app/gunicorn.conf.py

RUN mkdir -p /data /app/logs/backend /var/cache/geoint-mosaics /app/db /app/outputs /app/weights \
  && chown -R geoint:geoint /data /app/logs /var/cache/geoint-mosaics /app/db /app/outputs /home/geoint

COPY --chown=root:root <<'EOF' /usr/local/bin/entrypoint.sh
#!/bin/sh
set -eu

# The backend container owns both HTTP applications. Change detection listens
# only on the container loopback interface; nginx exposes the public API via
# the backend's /sidecar/ routes, so browsers never call port 8000 directly.
BACKEND_LOG_DIR="${LOG_DIR:-/app/logs/backend}"
CHATBOT_LOG_DIR="${CHATBOT_LOG_DIR:-$BACKEND_LOG_DIR}"
CD_LOG_DIR="${CD_LOG_DIR:-$BACKEND_LOG_DIR}"
BACKEND_PORT="${PORT:-8765}"
mkdir -p "$BACKEND_LOG_DIR" "$CHATBOT_LOG_DIR" "$CD_LOG_DIR"

FORTRESS_LIVE_ROOT="${FORTRESS_LIVE_IMAGE_ROOT:-/mnt/fortress-live-images}"
FORTRESS_CHANGE_ROOT="${FORTRESS_CHANGE_OUTPUT_ROOT:-/mnt/fortress-change-outputs}"
CATALOG_LOCK_ROOT="${GEOINT_CATALOG_LOCK_DIR:-/tmp/geoint-catalog-locks}"
FORTRESS_LOCK_ROOT="${FORTRESS_LOCK_DIR:-/tmp/geoint-fortress-locks}"
mkdir -p "$FORTRESS_LIVE_ROOT" "$FORTRESS_CHANGE_ROOT"
# Nightly backups (platform/backup.py): ./data/backups on the host, writable by the runtime user.
BACKUP_DIR="${GEOINT_BACKUP_DIR:-/data/backups}"
mkdir -p "$BACKUP_DIR"
mkdir -p "$CATALOG_LOCK_ROOT" "$FORTRESS_LOCK_ROOT"

RUNTIME_UID="${GEOINT_RUNTIME_UID:-geoint}"
RUNTIME_GID="${GEOINT_RUNTIME_GID:-}"
if [ -n "$RUNTIME_UID" ] && [ "$RUNTIME_UID" != "geoint" ]; then
  if ! id -u "$RUNTIME_UID" >/dev/null 2>&1; then
    TARGET_GID="${RUNTIME_GID:-$RUNTIME_UID}"
    getent group "$TARGET_GID" >/dev/null 2>&1 || groupadd -g "$TARGET_GID" geoint-runtime 2>/dev/null || true
    useradd -u "$RUNTIME_UID" -g "$TARGET_GID" -m -d /home/geoint -s /bin/bash geoint-runtime 2>/dev/null || true
  fi
fi
if [ -n "$RUNTIME_GID" ]; then
  RUNTIME_USER="$RUNTIME_UID:$RUNTIME_GID"
else
  RUNTIME_USER="$RUNTIME_UID"
fi

# The mounted Fortress NAS is a host-level CIFS mount.  Its owner identity is
# deployment-specific, so production can set GEOINT_RUNTIME_UID/GID to the
# NAS mount's uid/gid while development keeps the image's geoint user.
chown -R "$RUNTIME_USER" "$BACKEND_LOG_DIR" "$CHATBOT_LOG_DIR" "$CD_LOG_DIR" /var/cache/geoint-mosaics /app/db /app/outputs "$CATALOG_LOCK_ROOT" "$FORTRESS_LOCK_ROOT" 2>/dev/null || true
find /data -xdev -exec chown "$RUNTIME_USER" {} + 2>/dev/null || true
chown -R "$RUNTIME_USER" "$BACKUP_DIR" 2>/dev/null || true
mkdir -p /home/geoint/.cache /home/geoint/.duckdb /tmp/torchinductor
YUKTA_HOME_DIR="${YUKTA_HOME:-/home/geoint/.yukta}"
YUKTA_CHAT_DIR_VALUE="${YUKTA_CHAT_DIR:-$YUKTA_HOME_DIR/agent_chats}"
mkdir -p "$YUKTA_HOME_DIR" "$YUKTA_CHAT_DIR_VALUE"
chmod 755 /home/geoint
chown -R "$RUNTIME_USER" /home/geoint/.cache /home/geoint/.duckdb "$YUKTA_HOME_DIR" /tmp/torchinductor 2>/dev/null || true

# Numeric host-mount identities do not necessarily have a passwd entry inside
# this image.  Keep Python/DuckDB/Torch from falling back to the unwritable
# container root for HOME, extension caches, and TorchInductor caches.
RUNTIME_ENV="HOME=/home/geoint USER=geoint LOGNAME=geoint XDG_CACHE_HOME=/home/geoint/.cache YUKTA_HOME=$YUKTA_HOME_DIR YUKTA_CHAT_DIR=$YUKTA_CHAT_DIR_VALUE TORCHINDUCTOR_CACHE_DIR=/tmp/torchinductor"

# Pre-flight gate (ops/gate.py): read-only, sees what this backend sees. A FAIL stops the container (read it with `docker compose logs backend`).
if ! gosu "$RUNTIME_USER" env $RUNTIME_ENV python -B -m geoint.ops.gate; then
  sleep 30
  exit 1
fi

# Self-healing DuckDB schema migration (skipped for dedicated nightlight/osm backends which own their own DuckDB files)
if [ "${GEOINT_SERVICE_SCOPE:-all}" != "nightlight" ] && [ "${GEOINT_SERVICE_SCOPE:-all}" != "osm" ] && [ -f /app/migrations/ensure_schema.py ]; then
  # A failed schema migration must fail the container rather than advertise a
  # healthy API against a partially initialized database.
  gosu "$RUNTIME_USER" env $RUNTIME_ENV python3 /app/migrations/ensure_schema.py /app/db
fi

if [ "${GEOINT_SERVICE_SCOPE:-all}" = "nightlight" ] || [ "${GEOINT_SERVICE_SCOPE:-all}" = "osm" ]; then
  gosu "$RUNTIME_USER" env $RUNTIME_ENV PORT="$BACKEND_PORT" LOG_DIR="$BACKEND_LOG_DIR" CHATBOT_LOG_DIR="" \
    gunicorn -c /app/gunicorn.conf.py \
    geoint.main:app &
  backend_pid=$!

  stop_children() {
    trap - TERM INT EXIT
    kill "$backend_pid" 2>/dev/null || true
    wait "$backend_pid" 2>/dev/null || true
  }
  trap stop_children TERM INT EXIT

  while kill -0 "$backend_pid" 2>/dev/null; do
    sleep 2
  done
  exit 1
fi

# Keep a separate process and log namespace for the model server so its model
# lifecycle remains isolated while Docker still manages one backend container.
gosu "$RUNTIME_USER" env $RUNTIME_ENV PORT=8000 LOG_DIR="$CD_LOG_DIR" LOG_FILE=change-detection.log CHATBOT_LOG_DIR="" \
  gunicorn -c /app/gunicorn.conf.py \
  geoint.modules.medium_resolution.change_detection.gpu.runner:app &
cd_pid=$!

gosu "$RUNTIME_USER" env $RUNTIME_ENV PORT="$BACKEND_PORT" LOG_DIR="$BACKEND_LOG_DIR" CHATBOT_LOG_DIR="$CHATBOT_LOG_DIR" \
  gunicorn -c /app/gunicorn.conf.py \
  geoint.main:app &
backend_pid=$!

# Post-start end-to-end test (ops/verify.py): waits for the frontend and the API, then walks the browser's path to each trusted SNSF. Report only; never stops anything.
# Result: `docker compose logs backend | grep -A40 "post-start test"` or data/logs/backend/verify.log.
if [ "${GEOINT_VERIFY:-enforce}" != "off" ]; then
  ( n=0
    # the web server AND the API behind it (a backend restarted alone finds the frontend already up, while the API still answers 503)
    until python -c "import urllib.request as u; u.urlopen('http://frontend/healthz', timeout=3); u.urlopen('http://frontend/sidecar/health', timeout=3)" 2>/dev/null; do
      n=$((n + 1)); [ "$n" -ge 60 ] && exit 0; sleep 3
    done
    gosu "$RUNTIME_USER" env $RUNTIME_ENV sh -c 'python -B -m geoint.ops.verify 2>&1 | tee "$1/verify.log"' sh "$BACKEND_LOG_DIR" || true ) &
fi

stop_children() {
  trap - TERM INT EXIT
  kill "$backend_pid" "$cd_pid" 2>/dev/null || true
  wait "$backend_pid" 2>/dev/null || true
  wait "$cd_pid" 2>/dev/null || true
}
trap stop_children TERM INT EXIT

# If either API process exits, fail the container so Compose restarts both
# together instead of leaving a partially working deployment running.
while kill -0 "$backend_pid" 2>/dev/null && kill -0 "$cd_pid" 2>/dev/null; do
  sleep 2
done
exit 1
EOF
RUN chmod +x /usr/local/bin/entrypoint.sh

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; urls=('http://127.0.0.1:8765/health','http://127.0.0.1:8000/health'); sys.exit(0 if all(urllib.request.urlopen(u, timeout=4).status==200 for u in urls) else 1)" || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]
