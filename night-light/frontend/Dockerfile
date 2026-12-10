# NightLight frontend: static web UI behind nginx (no Node at runtime; every library is vendored in vendor/).
# Unprivileged nginx (uid 101): nothing here needs root, and port 8099 is above 1024.
FROM nginxinc/nginx-unprivileged:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY . /usr/share/nginx/html/

EXPOSE 8099
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1:8099/frontend-health || exit 1
