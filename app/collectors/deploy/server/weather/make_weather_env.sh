#!/bin/sh
# Writes weather.env (600) next to this script with generated values. Idempotent: keeps an existing file. Prints nothing secret.
set -eu
F=$(cd "$(dirname "$0")" && pwd)/weather.env
[ -s "$F" ] && { echo "weather.env exists ($(stat -c %a "$F"))"; exit 0; }
gen() { head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32; }
PW=$(gen); TK=$(gen); umask 077
printf 'POSTGRES_PASSWORD=%s\nWEATHER_DB_PASSWORD=%s\nWEATHER_ADMIN_TOKEN=%s\n' "$PW" "$PW" "$TK" > "$F"
echo "weather.env written ($(stat -c %a "$F"))"
