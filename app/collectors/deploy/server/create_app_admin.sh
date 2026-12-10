#!/usr/bin/env bash
# App host, once, on a NEW (empty) database: create the app's first admin.
# Why: in the app at 60e8a84 the start-up seed (auth.user_store.seed_bootstrap_admin) creates the admin WITHOUT an
# email, while account creation requires one, so on an empty database no admin is created ("email is required to
# create an account" in the backend log) and nobody can sign in. Production never hit it (its admin already existed).
# This runs the app's own UserStore.create with the bootstrap values from backend/.env plus an email. Idempotent.
# usage: bash collectors/deploy/server/create_app_admin.sh [backend container]   (AUTH_BOOTSTRAP_ADMIN_EMAIL optional)
set -euo pipefail
B=${1:-$(docker ps --format '{{.Names}}' | grep -E '(fc-shadow|fortress-app)-backend-1' | head -1)}
[ -n "$B" ] || { echo "no backend container running (docker compose --profile app up -d)"; exit 2; }
EMAIL=${AUTH_BOOTSTRAP_ADMIN_EMAIL:-admin@fortress.local}
docker exec -i -e ADMIN_EMAIL="$EMAIL" "$B" python - <<'PY'
import os
from auth.user_store import user_store
u, p, e = os.environ["AUTH_BOOTSTRAP_ADMIN_USERNAME"], os.environ["AUTH_BOOTSTRAP_ADMIN_PASSWORD"], os.environ["ADMIN_EMAIL"]
if user_store.get_by_username(u):
    print(f"admin {u!r} already exists")
else:
    user_store.create(username=u, password=p, role="admin", full_name="Bootstrap Admin", email=e)
    print(f"admin {u!r} created")
PY
docker restart "$B" >/dev/null && echo "backend restarted (login and user management now start normally)"
