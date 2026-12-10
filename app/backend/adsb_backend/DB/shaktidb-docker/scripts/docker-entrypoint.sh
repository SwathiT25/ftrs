#!/usr/bin/env bash
# ShaktiDB container entrypoint.
#
# Responsibilities, in order:
#   1. drop from root to postgres
#   2. initdb on an empty PGDATA (first boot only)
#   3. install managed configuration
#   4. run /docker-entrypoint-initdb.d/* against a localhost-only server
#   5. exec the real server as PID 1
set -Eeuo pipefail

log()  { printf '%s [shaktidb-entrypoint] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*" >&2; }
fail() { log "ERROR: $*"; exit 1; }

: "${SHAKTIDB_VERSION:=18.4.1.0}"
: "${PGDATA:=/var/lib/shaktidb/data}"
: "${POSTGRES_USER:=shakti}"
: "${POSTGRES_DB:=shaktidb}"
: "${POSTGRES_INITDB_ENCODING:=UTF8}"
: "${POSTGRES_HOST_AUTH_METHOD:=scram-sha-256}"
: "${SHAKTIDB_EXTENSIONS:=vector}"
BINDIR="/usr/lib/postgresql/${SHAKTIDB_VERSION}/bin"
CONFSRC="/etc/shaktidb/conf"

# Docker-secret convention: FOO_FILE=/run/secrets/x populates FOO.
# Reads the file whole, then strips a single trailing newline only — passwords
# may legitimately contain spaces, quotes, or '#'.
file_env() {
    local var="$1" fvar="${1}_FILE" val
    local cur="${!var:-}" cf="${!fvar:-}"
    if [ -n "$cur" ] && [ -n "$cf" ]; then
        fail "both $var and $fvar are set; use exactly one"
    fi
    if [ -n "$cf" ]; then
        [ -r "$cf" ] || fail "$fvar=$cf is not readable"
        val="$(< "$cf")"
        export "$var"="${val%$'\n'}"
    fi
    unset "$fvar"
}

file_env POSTGRES_PASSWORD
file_env POSTGRES_USER
file_env POSTGRES_DB

# ---------------------------------------------------------------- privileges
# Re-exec as postgres. setpriv comes from util-linux, so no gosu download.
if [ "$(id -u)" = '0' ]; then
    mkdir -p "$PGDATA" /var/run/postgresql
    chown postgres:postgres "$PGDATA" /var/run/postgresql
    chmod 700 "$PGDATA"
    log "running as root; dropping to postgres"
    exec setpriv --reuid=postgres --regid=postgres --init-groups \
        "${BASH_SOURCE[0]}" "$@"
fi

[ "$(id -un)" = 'postgres' ] || fail "must run as root or postgres, got $(id -un)"

# Anything that is not the server itself (psql, pg_dump, bash, ...) runs as-is.
if [ "${1:-}" != 'postgres' ]; then
    exec "$@"
fi

# ------------------------------------------------------------- config helper
# Managed drop-in is rewritten every boot so image upgrades actually land.
# Team-local overrides belong in conf.d/99-local.conf, which is never touched.
install_config() {
    mkdir -p "$PGDATA/conf.d"
    install -m 600 "$CONFSRC/postgresql.conf" "$PGDATA/conf.d/00-managed.conf"
    if ! grep -qs "^include_dir = 'conf.d'" "$PGDATA/postgresql.conf"; then
        printf "\n# added by docker-entrypoint.sh\ninclude_dir = 'conf.d'\n" \
            >> "$PGDATA/postgresql.conf"
    fi
    [ -f "$PGDATA/conf.d/99-local.conf" ] || {
        printf '# Local overrides. Never modified by the image. Wins over 00-managed.conf.\n' \
            > "$PGDATA/conf.d/99-local.conf"
        chmod 600 "$PGDATA/conf.d/99-local.conf"
    }
}

# ------------------------------------------------------------ initialisation
if [ -s "$PGDATA/PG_VERSION" ]; then
    log "existing cluster found (PG_VERSION=$(< "$PGDATA/PG_VERSION")); skipping initdb"
    install_config
else
    # Refuse to create a passwordless, network-reachable superuser by accident.
    if [ -z "${POSTGRES_PASSWORD:-}" ] && [ "$POSTGRES_HOST_AUTH_METHOD" != 'trust' ]; then
        fail "POSTGRES_PASSWORD (or POSTGRES_PASSWORD_FILE) is required.
       Set one, or explicitly set POSTGRES_HOST_AUTH_METHOD=trust to allow
       unauthenticated connections. Never use trust outside a throwaway box."
    fi
    [ "$POSTGRES_HOST_AUTH_METHOD" = 'trust' ] && \
        log "WARNING: POSTGRES_HOST_AUTH_METHOD=trust — any client may connect without a password"

    log "initialising cluster at $PGDATA (ShaktiDB ${SHAKTIDB_VERSION})"

    # ShaktiDB's initdb accepts: auth auth-host auth-local encoding
    # locale-provider no-ssl pgdata pwfile ssl-cert-path ssl-key-path username.
    # There is no --locale / --data-checksums; do not add them.
    initdb_args=(
        --pgdata="$PGDATA"
        --username="$POSTGRES_USER"
        --encoding="$POSTGRES_INITDB_ENCODING"
        --auth-local=trust
        --auth-host="$POSTGRES_HOST_AUTH_METHOD"
    )

    pwfile=''
    if [ -n "${POSTGRES_PASSWORD:-}" ]; then
        pwfile="$(mktemp)"; chmod 600 "$pwfile"
        printf '%s' "$POSTGRES_PASSWORD" > "$pwfile"
        initdb_args+=( --pwfile="$pwfile" )
    fi

    if [ -n "${SHAKTIDB_SSL_CERT:-}" ] && [ -n "${SHAKTIDB_SSL_KEY:-}" ]; then
        log "enabling SSL (cert=$SHAKTIDB_SSL_CERT)"
        initdb_args+=( --ssl-cert-path="$SHAKTIDB_SSL_CERT" --ssl-key-path="$SHAKTIDB_SSL_KEY" )
    else
        initdb_args+=( --no-ssl )
    fi

    "$BINDIR/initdb" "${initdb_args[@]}"
    [ -n "$pwfile" ] && rm -f "$pwfile"

    install -m 600 "$CONFSRC/pg_hba.conf" "$PGDATA/pg_hba.conf"
    sed -i "s/@@AUTH_METHOD@@/${POSTGRES_HOST_AUTH_METHOD}/g" "$PGDATA/pg_hba.conf"
    install_config

    # Bring the server up on the unix socket only: nothing outside the
    # container can reach it while we are still creating roles and databases.
    log "starting temporary server for bootstrap"
    "$BINDIR/pg_ctl" -D "$PGDATA" -o "-c listen_addresses='' -c logging_collector=off" \
        -w -t 120 start >/dev/null

    psql_bootstrap() {
        "$BINDIR/psql" -v ON_ERROR_STOP=1 --username="$POSTGRES_USER" \
            --dbname postgres --no-password --set AUTOCOMMIT=on "$@"
    }

    if [ "$POSTGRES_DB" != 'postgres' ]; then
        log "creating database $POSTGRES_DB"
        psql_bootstrap -c "CREATE DATABASE \"$POSTGRES_DB\" OWNER \"$POSTGRES_USER\";"
    fi

    # pgvector 0.8.2 ships inside the .deb; no build step is involved.
    for ext in $SHAKTIDB_EXTENSIONS; do
        log "creating extension $ext in $POSTGRES_DB"
        "$BINDIR/psql" -v ON_ERROR_STOP=1 --username="$POSTGRES_USER" \
            --dbname "$POSTGRES_DB" --no-password \
            -c "CREATE EXTENSION IF NOT EXISTS \"$ext\" CASCADE;"
    done

    shopt -s nullglob
    for f in /docker-entrypoint-initdb.d/*; do
        case "$f" in
            *.sh)      log "running $f";        bash "$f" ;;
            *.sql)     log "applying $f";       "$BINDIR/psql" -v ON_ERROR_STOP=1 \
                           --username="$POSTGRES_USER" --dbname "$POSTGRES_DB" \
                           --no-password -f "$f" ;;
            *.sql.gz)  log "applying $f";       gunzip -c "$f" | "$BINDIR/psql" -v ON_ERROR_STOP=1 \
                           --username="$POSTGRES_USER" --dbname "$POSTGRES_DB" --no-password ;;
            *.md)      ;;   # documentation, not a script
            *)         log "ignoring $f" ;;
        esac
    done
    shopt -u nullglob

    log "stopping temporary server"
    "$BINDIR/pg_ctl" -D "$PGDATA" -m fast -w -t 120 stop >/dev/null

    log "initialisation complete"
fi

log "starting ShaktiDB ${SHAKTIDB_VERSION} on port ${PGPORT:-5432}"
# exec => postgres becomes PID 1 and receives STOPSIGNAL (SIGINT) directly.
exec "$BINDIR/postgres" -D "$PGDATA" "${@:2}"
