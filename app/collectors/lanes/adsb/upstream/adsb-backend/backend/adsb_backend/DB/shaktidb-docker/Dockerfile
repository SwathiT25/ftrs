# syntax=docker/dockerfile:1
#
# ShaktiDB 18.4.1.0 — production container image
#
# Base MUST be Ubuntu 22.04 (jammy). The shipped binaries link against:
#   libicuuc.so.70 / libicui18n.so.70  -> ICU 70   (jammy; noble ships ICU 74)
#   libldap-2.5.so.0                   -> OpenLDAP 2.5 (noble ships 2.6)
#   libpython3.10.so.1.0               -> Python 3.10 (noble ships 3.12)
# Building on 24.04 produces an image that fails at runtime with
# "libicuuc.so.70: cannot open shared object file".

FROM ubuntu:22.04

ARG SHAKTIDB_VERSION=18.4.1.0
ARG SHAKTIDB_DEB=shaktidb_18.4.1.0_amd64.deb
# Fixed ids keep bind-mounted data readable across hosts.
ARG POSTGRES_UID=999
ARG POSTGRES_GID=999

LABEL org.opencontainers.image.title="ShaktiDB" \
      org.opencontainers.image.version="${SHAKTIDB_VERSION}" \
      org.opencontainers.image.description="ShaktiDB ${SHAKTIDB_VERSION} (PostgreSQL 18) with pgvector 0.8.2" \
      org.opencontainers.image.documentation="https://shaktidb.iitmpravartak.net/documentation"

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    SHAKTIDB_VERSION=${SHAKTIDB_VERSION} \
    PGDATA=/var/lib/shaktidb/data

# Version bin dir goes first so we call real binaries, not the /usr/bin wrappers.
ENV PATH=/usr/lib/postgresql/${SHAKTIDB_VERSION}/bin:$PATH

# Runtime libraries, derived from `objdump -p` on the shipped binaries.
#   core server : curl json-c zstd lz4 xml2 pam ssl3 krb5 z ldap-2.5 icu70 audit lzma
#   plpython3u  : libpython3.10
#   pltcl       : libtcl8.6
# libpam-modules provides /usr/lib/x86_64-linux-gnu/security, which postinst
# writes pam_oauth2.so into.
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        libaudit1 \
        libcurl4 \
        libgssapi-krb5-2 \
        libicu70 \
        libjson-c5 \
        libldap-2.5-0 \
        liblz4-1 \
        liblzma5 \
        libpam-modules \
        libpam0g \
        libpython3.10 \
        libssl3 \
        libtcl8.6 \
        libxml2 \
        libzstd1 \
        locales \
        tzdata \
        util-linux \
        zlib1g; \
    rm -rf /var/lib/apt/lists/*

# Stable uid/gid before the package creates its own.
RUN set -eux; \
    groupadd --system --gid ${POSTGRES_GID} postgres; \
    useradd --system --uid ${POSTGRES_UID} --gid postgres \
            --home /var/lib/postgresql --no-create-home --shell /bin/bash postgres

COPY packages/${SHAKTIDB_DEB} /tmp/${SHAKTIDB_DEB}

# postinst runs `install -m 644 ... /usr/lib/systemd/system/shaktidb.service`
# under `set -e`. systemd is absent here, so the directory must exist or the
# package install aborts. systemctl calls in postinst are already `|| true`.
RUN set -eux; \
    mkdir -p /usr/lib/systemd/system /usr/lib/x86_64-linux-gnu/security; \
    dpkg -i /tmp/${SHAKTIDB_DEB}; \
    rm -f /tmp/${SHAKTIDB_DEB}; \
    ldconfig; \
    test -f /usr/lib/postgresql/${SHAKTIDB_VERSION}/lib/vector.so; \
    postgres --version

# Runtime dirs. PGDATA is deliberately not the package default
# (/var/lib/postgresql/<ver>/main) so the volume mount point is unambiguous.
RUN set -eux; \
    mkdir -p "$PGDATA" /var/run/postgresql /docker-entrypoint-initdb.d /etc/shaktidb/conf; \
    chown -R postgres:postgres "$PGDATA" /var/run/postgresql /etc/shaktidb; \
    chmod 1777 /var/run/postgresql; \
    chmod 700 "$PGDATA"

COPY --chown=postgres:postgres conf/postgresql.conf conf/pg_hba.conf /etc/shaktidb/conf/
COPY --chown=postgres:postgres initdb.d/ /docker-entrypoint-initdb.d/
COPY scripts/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

VOLUME ["/var/lib/shaktidb/data"]
EXPOSE 5432

# SIGINT = "fast shutdown": roll back open transactions, checkpoint, exit.
# Docker's default SIGTERM is PostgreSQL's "smart shutdown", which waits for
# every client to disconnect and usually ends in a SIGKILL at timeout.
STOPSIGNAL SIGINT

HEALTHCHECK --interval=10s --timeout=5s --start-period=60s --retries=5 \
    CMD pg_isready -U "${POSTGRES_USER:-shakti}" -d "${POSTGRES_DB:-shaktidb}" -h 127.0.0.1 || exit 1

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["postgres"]
