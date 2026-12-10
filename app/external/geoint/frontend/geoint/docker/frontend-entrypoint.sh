#!/bin/sh
# Entrypoint for the frontend container (see ../Dockerfile.frontend). Runs
# nginx in the foreground as PID 1; the backend sidecar lives in its own
# container (see backend/geoint_server's Dockerfile), reached over the
# Compose network by service name (docker/nginx.conf's `upstream`) -- no
# shared secret between them, the private network alone is the boundary
# (matching GIAS_Annotator/MRSICD's frontend->backend proxy).
set -e

# Optional AI proxy. All three values are required together so merely setting a
# model never embeds or enables ai.geolibre.app. GEOINT_AI_URL is deliberately
# restricted to the same-origin /ai route; the remote Worker URL and instance
# token remain server-side in nginx.
AI_PROXY_CONF=/etc/nginx/geoint-ai-proxy.conf
if [ -n "${GEOINT_AI_URL:-}" ] || [ -n "${GEOINT_AI_PROXY_URL:-}" ] || [ -n "${GEOINT_AI_PROXY_TOKEN:-}" ]; then
  if [ -z "${GEOINT_AI_URL:-}" ] || [ -z "${GEOINT_AI_PROXY_URL:-}" ] || [ -z "${GEOINT_AI_PROXY_TOKEN:-}" ]; then
    echo "ERROR: GEOINT_AI_URL, GEOINT_AI_PROXY_URL, and GEOINT_AI_PROXY_TOKEN must be set together." >&2
    exit 1
  fi
  case "$GEOINT_AI_URL" in
    /ai|/ai/) GEOINT_AI_URL=/ai ;;
    *)
      echo "ERROR: Docker GEOINT_AI_URL must be the same-origin path /ai." >&2
      exit 1
      ;;
  esac
  case "$GEOINT_AI_PROXY_TOKEN" in
    "" | *[!A-Za-z0-9._-]*)
      echo "ERROR: GEOINT_AI_PROXY_TOKEN must contain only [A-Za-z0-9._-]." >&2
      exit 1
      ;;
  esac
  export GEOINT_AI_URL
  export GEOINT_AI_MODEL="${GEOINT_AI_MODEL:-openai/gpt-5.5}"
  export GEOINT_AI_PROXY_URL GEOINT_AI_PROXY_TOKEN

  python -c '
import ipaddress
import os
from urllib.parse import urlsplit

upstream = os.environ["GEOINT_AI_PROXY_URL"].rstrip("/")
parsed = urlsplit(upstream)
if (
    parsed.scheme != "https"
    or not parsed.hostname
    or parsed.username
    or parsed.password
    or parsed.path not in ("", "/")
    or parsed.query
    or parsed.fragment
):
    raise SystemExit(
        "ERROR: GEOINT_AI_PROXY_URL must be an HTTPS origin without credentials, path, query, or fragment."
    )

host = parsed.hostname
# urlsplit strips the brackets from an IPv6 literal; Host and SNI need them back
# or the generated header is ambiguous and nginx rejects the config.
authority = f"[{host}]" if ":" in host else host
host_header = authority if parsed.port is None else f"{authority}:{parsed.port}"

# Behind a fronting TLS proxy $remote_addr is that proxy, which would collapse
# every user into a single rate-limit bucket upstream. Trust X-Forwarded-For
# only from explicitly listed proxy CIDRs; unset means trust nobody. Each entry
# is parsed as a network before it reaches the config, so nothing else can be
# smuggled into the generated directives.
trusted = []
for entry in os.environ.get("GEOINT_TRUSTED_PROXIES", "").split(","):
    entry = entry.strip()
    if not entry:
        continue
    try:
        trusted.append(str(ipaddress.ip_network(entry, strict=False)))
    except ValueError:
        raise SystemExit(
            f"ERROR: GEOINT_TRUSTED_PROXIES entry {entry!r} is not an IP address or CIDR."
        )
real_ip = "".join(f"    set_real_ip_from {entry};\n" for entry in trusted)
if real_ip:
    real_ip += "    real_ip_header X-Forwarded-For;\n    real_ip_recursive on;\n"

token = os.environ["GEOINT_AI_PROXY_TOKEN"]
config = f"""
location /ai/ {{
{real_ip}
    proxy_pass {upstream}/;
    proxy_http_version 1.1;
    proxy_ssl_server_name on;
    proxy_ssl_name {host};
    proxy_set_header Host {host_header};
    proxy_set_header Authorization "";
    proxy_set_header Origin "";
    proxy_set_header X-GeoInt-Instance-Token "{token}";
    proxy_set_header X-GeoInt-Client-IP $remote_addr;
    proxy_set_header X-Forwarded-For "";
    proxy_buffering off;
    proxy_request_buffering off;
    proxy_read_timeout 600s;
}}
"""
open("/etc/nginx/geoint-ai-proxy.conf", "w").write(config)
'
  chmod 640 "$AI_PROXY_CONF"
  echo "Authenticated AI proxy enabled at /ai."
else
  printf '# AI proxy disabled (GEOINT_AI_URL not set).\n' > "$AI_PROXY_CONF"
fi

# Customer module API prefix other than /fortress: proxy it to the backend like /fortress/.
MODULE_PROXY_CONF=/etc/nginx/geoint-module-proxy.conf
if [ -n "${GEOINT_MODULE_API_PREFIX:-}" ]; then
  case "$GEOINT_MODULE_API_PREFIX" in
    /fortress|/sidecar|/trend|/alerts|/change-runs|/mosaics|/rag|/ai|/osm-tiles|/geocode|/plugins|/assets|/healthz)
      echo "ERROR: GEOINT_MODULE_API_PREFIX ${GEOINT_MODULE_API_PREFIX} is reserved." >&2
      exit 1
      ;;
    /[a-z0-9_-]*[a-z0-9_]) ;;
    *)
      echo "ERROR: GEOINT_MODULE_API_PREFIX must look like /name (lowercase letters, digits, - or _)." >&2
      exit 1
      ;;
  esac
  cat > "$MODULE_PROXY_CONF" <<EOF
location ^~ ${GEOINT_MODULE_API_PREFIX}/ {
    proxy_pass http://geoint_backend${GEOINT_MODULE_API_PREFIX}/;
    proxy_http_version 1.1;
    proxy_set_header Host 127.0.0.1;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    proxy_set_header X-Forwarded-Host \$http_host;
    proxy_connect_timeout 5s;
    proxy_send_timeout 3600s;
    proxy_read_timeout 3600s;
    proxy_request_buffering off;
}
EOF
  echo "Customer module API proxied at ${GEOINT_MODULE_API_PREFIX}/."
else
  printf '# No extra module proxy (GEOINT_MODULE_API_PREFIX not set).\n' > "$MODULE_PROXY_CONF"
fi

# Optional OSM Live Server proxy (self-hosted OSM tiles + offline geocoding --
# see ../../OSM_liveserver, a separate standalone project reached over this
# host's own network, not the Compose network -- it isn't a service in this
# docker-compose.yml). Proxying it same-origin at /osm-tiles/ and /geocode/
# means the browser only ever talks to this already-open port, never
# GEOINT_OSM_TILESERVER_URL/GEOINT_OSM_GEOCODING_URL directly -- avoiding both
# CORS and needing a firewall rule opened for those ports too. Either var set
# alone enables just that one route; the frontend build's
# VITE_OSM_LIVE_SERVER_STYLE_URL / VITE_GEOCODING_FORWARD_URL /
# VITE_GEOCODING_REVERSE_URL should point at the matching /osm-tiles//geocode
# relative path when this is enabled (see docker-compose.yml/.env).
OSM_PROXY_CONF=/etc/nginx/geoint-osm-proxy.conf
python -c '
import os
from urllib.parse import urlsplit

def validated_origin(name):
    value = os.environ.get(name, "").strip()
    if not value:
        return None
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.path not in ("", "/"):
        raise SystemExit(
            f"ERROR: {name} must be an http(s) origin with no path, e.g. http://10.0.0.5:8091."
        )
    return value.rstrip("/")

tiles = validated_origin("GEOINT_OSM_TILESERVER_URL")
geocoding = validated_origin("GEOINT_OSM_GEOCODING_URL")

blocks = []
if tiles:
    blocks.append(f"""
location /osm-tiles/ {{
    proxy_pass {tiles}/;
    proxy_http_version 1.1;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    # tileserver-gl has no fixed public URL (see OSM_liveserver docker-
    # compose.yml comment): it builds every absolute tile/glyph/sprite URL
    # dynamically per request, from the Host header it receives. The default
    # nginx behavior (with no proxy_set_header Host override) sends the
    # proxy_pass target host, NOT the original client Host header -- so this
    # MUST be set explicitly to http_host (the exact host:port the browser
    # sent, correct even behind a Docker port mapping) or every generated
    # URL would point at the upstream tileserver itself instead of back
    # through this proxy. X-Forwarded-Path is the other addition genuinely
    # needed: without it tileserver-gl cannot know it is mounted under
    # /osm-tiles/ and would build URLs missing that prefix, breaking every
    # follow-up request.
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Path osm-tiles;
    proxy_connect_timeout 5s;
    proxy_read_timeout 30s;
}}
""")
if geocoding:
    blocks.append(f"""
location /geocode/ {{
    proxy_pass {geocoding}/;
    proxy_http_version 1.1;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_connect_timeout 5s;
    proxy_read_timeout 10s;
}}
""")

with open("/etc/nginx/geoint-osm-proxy.conf", "w") as f:
    if blocks:
        f.write("".join(blocks))
    else:
        f.write("# OSM Live Server proxy disabled (GEOINT_OSM_TILESERVER_URL/GEOINT_OSM_GEOCODING_URL not set).\n")
'
if [ -n "${GEOINT_OSM_TILESERVER_URL:-}" ]; then
  echo "OSM Live Server tiles proxied at /osm-tiles/ -> $GEOINT_OSM_TILESERVER_URL"
fi
if [ -n "${GEOINT_OSM_GEOCODING_URL:-}" ]; then
  echo "OSM Live Server geocoding proxied at /geocode/ -> $GEOINT_OSM_GEOCODING_URL"
fi

# Content-Security-Policy: base policy generated fresh every boot (nginx.conf
# includes this file rather than hardcoding the header) so a plain-http,
# non-loopback OSM Live Server address in VITE_OSM_LIVE_SERVER_STYLE_URL/
# VITE_GEOCODING_FORWARD_URL/VITE_GEOCODING_REVERSE_URL (the browser talking
# to it directly, not through the same-origin proxy above) gets its origin
# added to connect-src. Without this, the browser blocks that fetch itself
# before it ever leaves the machine -- reported as a bare "Failed to fetch"
# with status 0, indistinguishable at a glance from a real network/firewall
# failure, even though curl from the very same machine succeeds (CSP is
# enforced by the browser, never by curl). A same-origin-relative value (the
# default, proxied setup) or unset both reproduce the base policy unchanged.
python -c '
import os
from urllib.parse import urlsplit

def extra_origin(value):
    value = (value or "").strip()
    if not value:
        return None
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    if parsed.hostname in ("127.0.0.1", "localhost"):
        return None
    return f"{parsed.scheme}://{parsed.netloc}"

candidates = [
    os.environ.get("VITE_OSM_LIVE_SERVER_BASE_URL"),
    os.environ.get("VITE_OSM_LIVE_SERVER_STYLE_URL"),
    os.environ.get("VITE_GEOCODING_BASE_URL"),
    os.environ.get("VITE_GEOCODING_FORWARD_URL"),
    os.environ.get("VITE_GEOCODING_REVERSE_URL"),
]
extra_origins = sorted({o for o in (extra_origin(v) for v in candidates) if o})

connect_src = " ".join([
    "\x27self\x27", "https:", "data:", "blob:",
    "http://127.0.0.1:*", "http://localhost:*",
    "wss://collab.geolibre.app", "ws://127.0.0.1:*", "ws://localhost:*",
    *extra_origins,
])

def _origin(entry):
    # an address given with a path (e.g. the SNSF page) is reduced to its origin: that is all a CSP source can name
    from urllib.parse import urlsplit
    u = urlsplit(entry)
    return f"{u.scheme}://{u.netloc}" if u.scheme in ("http", "https") and u.netloc else entry.rstrip("/")

_embed = [_origin(o) for o in os.environ.get("GEOINT_EMBED_ORIGINS", "").replace(",", " ").split() if o]
frame_ancestors = "*" if "*" in _embed else " ".join(["\x27self\x27", *[o for o in _embed if o.startswith(("http://", "https://"))]])

# The inline script in index.html (the early sign-in inside SNSF) is allowed by its own hash, worked out here from the file being served, so it
# stays right after any rebuild. Nothing else inline may run.
import base64, hashlib, re
_html = open("/usr/share/nginx/html/index.html", encoding="utf-8").read()
inline_hashes = " ".join(
    "\x27sha256-" + base64.b64encode(hashlib.sha256(m.group(1).encode("utf-8")).digest()).decode() + "\x27"
    for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", _html, re.S) if m.group(1).strip()
)

csp = (
    f"default-src \x27self\x27; connect-src {connect_src}; "
    "img-src \x27self\x27 data: blob: https:; "
    "media-src \x27self\x27 blob: https:; "
    "font-src \x27self\x27 data:; "
    "style-src \x27self\x27 \x27unsafe-inline\x27; "
    f"script-src \x27self\x27 {inline_hashes} blob: \x27unsafe-eval\x27 \x27wasm-unsafe-eval\x27 "
    "https://cdn.jsdelivr.net/npm/ https://cdn.jsdelivr.net/pyodide/ https://accounts.google.com; "
    "child-src \x27self\x27 https://accounts.google.com https://www.google.com; "
    "frame-src \x27self\x27 https://accounts.google.com https://www.google.com; "
    "worker-src blob: \x27self\x27; "
    # who may put this app in a frame: itself, plus the origins listed in GEOINT_EMBED_ORIGINS (none by default: no clickjacking)
    f"frame-ancestors {frame_ancestors}"
)

with open("/etc/nginx/geoint-csp.conf", "w") as f:
    f.write(f"add_header Content-Security-Policy \"{csp}\" always;\n")
    f.write("add_header Permissions-Policy \"geolocation=(self), microphone=(), camera=()\" always;\n")

if extra_origins:
    print("CSP connect-src widened for: " + ", ".join(extra_origins))
'

# Runtime config the app reads at load (index.html pulls it in before the
# bundle). Written on every boot, after the optional blocks above have exported
# their values, so toggling any of these env vars across restarts takes effect.
# Python JSON-encodes the values, so nothing an operator passes can break out of
# the generated script.
python -c '
import json
import os
from urllib.parse import urlsplit

deployment = {}
deployment["VITE_ASSISTANT_RAG_API_URL"] = os.environ.get("VITE_ASSISTANT_RAG_API_URL", "/rag")
for name in (
    "VITE_OSM_LIVE_SERVER_BASE_URL",
    "VITE_OSM_LIVE_SERVER_STYLE_URL",
    "VITE_GEOCODING_BASE_URL",
    "VITE_GEOCODING_FORWARD_URL",
    "VITE_GEOCODING_REVERSE_URL",
):
    value = os.environ.get(name, "").strip()
    if value:
        deployment[name] = value
if os.environ.get("GEOINT_AI_URL"):
    deployment["VITE_GEOINT_AI_URL"] = os.environ["GEOINT_AI_URL"]
    deployment["VITE_GEOINT_AI_MODEL"] = os.environ["GEOINT_AI_MODEL"]

# Origins allowed to drive a framed app over the embed postMessage API. Unset
# means the API stays off, so a public deployment can never be driven by the
# page that frames it. "*" allows any origin: private networks only.
origins = []
for entry in os.environ.get("GEOINT_EMBED_ORIGINS", "").replace(",", " ").split():
    if entry == "*":
        origins.append(entry)
        continue
    parsed = urlsplit(entry)
    # postMessage can only be scoped to an origin, so a path/query/fragment on an
    # otherwise valid URL is dropped rather than rejected (matching how the app
    # parses the same value). Credentials and other schemes are a mistake worth
    # failing the boot for, since they can never match a real host.
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.netloc
        or parsed.username
        or parsed.password
    ):
        raise SystemExit(
            f"ERROR: GEOINT_EMBED_ORIGINS entry {entry!r} must be an http(s) "
            "origin such as https://portal.example.com."
        )
    origins.append(f"{parsed.scheme}://{parsed.netloc}")
if origins:
    deployment["VITE_GEOINT_EMBED_ORIGINS"] = ",".join(origins)

# Which optional modules run (GEOINT_MODULES, e.g. "mrs,osm"): the browser hides the workspace of a module that is off (night light = nl).
modules = os.environ.get("GEOINT_MODULES", "").strip()
if modules:
    deployment["VITE_GEOINT_MODULES"] = modules

with open("/usr/share/nginx/html/geoint-runtime-config.js", "w") as output:
    output.write("window.__GEOINT_DEPLOYMENT_ENV__ = ")
    json.dump(deployment, output, separators=(",", ":"))
    output.write(";\n")
'

if [ -n "${GEOINT_EMBED_ORIGINS:-}" ]; then
  echo "Embed postMessage API enabled for: $GEOINT_EMBED_ORIGINS"
fi

# ---- Optional TLS (HTTPS) alongside plain HTTP --------------------------------------------------------------------
# Port 80 keeps working exactly as before (SNSF and existing http:// links reach this container over it). HTTPS is
# ADDED on 443: it uses /etc/nginx/tls/fullchain.pem + privkey.pem when present (mount your real certificate there),
# otherwise a self-signed one is created once and kept (browsers warn about it until a real certificate is mounted).
# GEOINT_TLS=off disables it. GEOINT_FORCE_HTTPS=true additionally redirects http:// to https://${host}:GEOINT_TLS_PUBLIC_PORT
# (except /healthz) -- only turn that on once nothing else reaches this container over plain http.
TLS_CONF=/etc/nginx/geoint-tls.conf
TLS_DIR=/etc/nginx/tls
printf '# TLS disabled (GEOINT_TLS=off or no certificate).\n' > "$TLS_CONF"
if [ "$(printf '%s' "${GEOINT_TLS:-on}" | tr 'A-Z' 'a-z')" != "off" ]; then
  mkdir -p "$TLS_DIR"
  if [ ! -s "$TLS_DIR/fullchain.pem" ] || [ ! -s "$TLS_DIR/privkey.pem" ]; then
    SANS="DNS:localhost,IP:127.0.0.1"
    for h in $(printf '%s' "${GEOINT_TLS_HOSTS:-}" | tr ',' ' '); do
      case "$h" in *[!0-9.]*) SANS="$SANS,DNS:$h" ;; *) SANS="$SANS,IP:$h" ;; esac
    done
    if openssl req -x509 -newkey rsa:2048 -nodes -days 825 -sha256 -subj "/CN=geoint" -addext "subjectAltName=$SANS" \
         -keyout "$TLS_DIR/privkey.pem" -out "$TLS_DIR/fullchain.pem" >/dev/null 2>&1; then
      chmod 600 "$TLS_DIR/privkey.pem"
      echo "TLS: created a self-signed certificate (SAN $SANS); mount a real one at $TLS_DIR to replace it"
    else
      echo "TLS: could not create a certificate; HTTPS stays off" >&2
      rm -f "$TLS_DIR/fullchain.pem" "$TLS_DIR/privkey.pem"
    fi
  fi
  if [ -s "$TLS_DIR/fullchain.pem" ] && [ -s "$TLS_DIR/privkey.pem" ]; then
    cat > "$TLS_CONF" <<TLSEOF
listen 443 ssl;
ssl_certificate $TLS_DIR/fullchain.pem;
ssl_certificate_key $TLS_DIR/privkey.pem;
ssl_protocols TLSv1.2 TLSv1.3;
ssl_prefer_server_ciphers off;
ssl_session_cache shared:geoint_ssl:10m;
ssl_session_timeout 1h;
TLSEOF
    echo "TLS: HTTPS enabled on 443 (HTTP on 80 unchanged)"
  fi
fi
REDIRECT_CONF=/etc/nginx/geoint-https-redirect.conf
printf '# No forced HTTPS redirect (GEOINT_FORCE_HTTPS not true).\n' > "$REDIRECT_CONF"
if [ "$(printf '%s' "${GEOINT_FORCE_HTTPS:-false}" | tr 'A-Z' 'a-z')" = "true" ] && grep -q 'listen 443' "$TLS_CONF"; then
  PORT_PART=""; [ "${GEOINT_TLS_PUBLIC_PORT:-443}" != "443" ] && PORT_PART=":${GEOINT_TLS_PUBLIC_PORT}"
  printf 'if ($request_uri !~ "^/healthz") { return 301 https://$host%s$request_uri; }\n' "$PORT_PART" > "$REDIRECT_CONF"
fi

AUTH_CONF=/etc/nginx/geoint-auth.conf
HTPASSWD=/etc/nginx/.htpasswd

# Optional HTTP Basic Auth: when both GEOINT_AUTH_USER and
# GEOINT_AUTH_PASSWORD are set, protect the whole server (app + /sidecar
# proxy) behind a single credential. The snippet and htpasswd are rewritten on
# every start so toggling the env vars across restarts behaves as expected.
# /healthz is exempted in nginx.conf so the container HEALTHCHECK keeps
# passing. Basic Auth is cleartext without TLS; front the container with an
# HTTPS proxy on untrusted networks.
if [ -n "${GEOINT_AUTH_USER:-}" ] || [ -n "${GEOINT_AUTH_PASSWORD:-}" ]; then
  if [ -z "${GEOINT_AUTH_USER:-}" ] || [ -z "${GEOINT_AUTH_PASSWORD:-}" ]; then
    echo "ERROR: GEOINT_AUTH_USER and GEOINT_AUTH_PASSWORD must be set together." >&2
    exit 1
  fi
  case "$GEOINT_AUTH_USER" in
    *:*)
      echo "ERROR: GEOINT_AUTH_USER must not contain ':' (htpasswd field separator)." >&2
      exit 1
      ;;
    '#'*)
      echo "ERROR: GEOINT_AUTH_USER must not start with '#' (htpasswd treats such lines as comments)." >&2
      exit 1
      ;;
  esac
  # An embedded newline would make `openssl passwd -stdin` hash each line
  # separately and corrupt the single-entry htpasswd; a CR (e.g. from a
  # CRLF-terminated --env-file) would silently become part of the stored
  # credential. Fail loudly instead.
  NL='
'
  CR=$(printf '\r')
  case "${GEOINT_AUTH_USER}${GEOINT_AUTH_PASSWORD}" in
    *"$NL"*|*"$CR"*)
      echo "ERROR: GEOINT_AUTH_USER and GEOINT_AUTH_PASSWORD must not contain newlines or carriage returns." >&2
      exit 1
      ;;
  esac
  # -6 = SHA-512 crypt (supported by nginx via glibc crypt(), stronger than
  # the MD5-based apr1); -stdin keeps the password out of openssl's argv.
  HASH=$(printf '%s\n' "$GEOINT_AUTH_PASSWORD" | openssl passwd -6 -stdin)
  printf '%s:%s\n' "$GEOINT_AUTH_USER" "$HASH" > "$HTPASSWD"
  # nginx workers (www-data) open the htpasswd at request time.
  chown root:www-data "$HTPASSWD"
  chmod 640 "$HTPASSWD"
  cat > "$AUTH_CONF" <<'EOF'
auth_basic "GeoInt";
auth_basic_user_file /etc/nginx/.htpasswd;
EOF
  echo "HTTP Basic Auth enabled for user '$GEOINT_AUTH_USER'."
else
  printf '# Basic Auth disabled (GEOINT_AUTH_USER/GEOINT_AUTH_PASSWORD not set).\n' > "$AUTH_CONF"
  rm -f "$HTPASSWD"
fi

# Customer UI profile (GEOINT_UI_PROFILE):
# - locked (default when the build ships one) publishes the customer's admin profile
#   (frontend/<customer>/admin-profile.json). The frontend applies it on boot and locks the
#   profile controls for every browser user.
# - open removes it, so local users get the full UI and can choose their own persisted interface profile.
# GEOINT_DEPLOY_MODE=prod|dev is still honoured when GEOINT_UI_PROFILE is unset (prod = locked, dev = open).
ADMIN_PROFILE_SRC=/etc/geoint/admin-profile.json
UI_PROFILE="${GEOINT_UI_PROFILE:-}"
if [ -z "$UI_PROFILE" ]; then
  case "${GEOINT_DEPLOY_MODE:-}" in
    dev) UI_PROFILE=open ;;
    prod) UI_PROFILE=locked ;;
    "") if [ -f "$ADMIN_PROFILE_SRC" ]; then UI_PROFILE=locked; else UI_PROFILE=open; fi ;;
    *) echo "ERROR: GEOINT_DEPLOY_MODE must be 'dev' or 'prod' (got '${GEOINT_DEPLOY_MODE}'); prefer GEOINT_UI_PROFILE=locked|open." >&2; exit 1 ;;
  esac
fi
case "$UI_PROFILE" in
  open)
    rm -f /usr/share/nginx/html/admin-profile.json
    ;;
  locked)
    if [ ! -f "$ADMIN_PROFILE_SRC" ]; then
      echo "ERROR: GEOINT_UI_PROFILE=locked but this build ships no customer profile ($ADMIN_PROFILE_SRC is missing)." >&2
      exit 1
    fi
    python -c "import json,sys; json.load(open(sys.argv[1]))" "$ADMIN_PROFILE_SRC" || {
      echo "ERROR: $ADMIN_PROFILE_SRC is not valid JSON." >&2
      exit 1
    }
    cp "$ADMIN_PROFILE_SRC" /usr/share/nginx/html/admin-profile.json
    ;;
  *)
    echo "ERROR: GEOINT_UI_PROFILE must be 'locked' or 'open' (got '$UI_PROFILE')." >&2
    exit 1
    ;;
esac

# nginx's own logs are bind-mounted files, so Docker's json-file cap does not apply to them. Rotate by size: past 20 MB a log is kept as
# <name>.1 (one older copy) and nginx reopens a fresh file. Checked every 10 minutes.
(
  while sleep 600; do
    for f in /var/log/nginx/access.log /var/log/nginx/error.log; do
      if [ -f "$f" ] && [ "$(stat -c %s "$f" 2>/dev/null || echo 0)" -gt 20971520 ]; then
        mv -f "$f" "$f.1" && nginx -s reopen 2>/dev/null || true
      fi
    done
  done
) &

exec nginx -g 'daemon off;'
