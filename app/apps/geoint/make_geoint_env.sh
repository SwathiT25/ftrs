#!/bin/sh
# Writes the settings file of OUR GeoInt (V.2) at geoint-local/geoint.env (mode 600), once. Prints no secret.
# The GeoInt code itself is Kavin's repo copied unchanged to ~/fortress-v2/geoint (see apps/geoint/README.md).
#   usage: sh make_geoint_env.sh <geoint-local dir> <this host's LAN IP> [<extra Fortress origin> ...]
set -eu
DIR=$1; HOST=$2; shift 2
ENVF=$DIR/geoint.env
[ -f "$ENVF" ] && { echo "$ENVF exists: left as it is"; exit 0; }
hex() { head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
UIPORT=8396
SNSF="http://$HOST:8301"; for o in "$@"; do SNSF="$SNSF $o"; done
umask 077
cat > "$ENVF" <<EOF
# OUR GeoInt (V.2) on $HOST. Written by make_geoint_env.sh. Never production values.
COMPOSE_PROJECT_NAME=fc-geoint
GEOINT_IMAGE_TAG=v2
GEOINT_HOST=$HOST
GEOINT_UI_PORT=$UIPORT
GEOINT_TLS_PORT=8743
GEOINT_TLS=off
GEOINT_BIND_HOST=0.0.0.0
GEOINT_NETWORK_NAME=fc-geoint-net
GEOINT_SUBNET=172.16.254.0/24
GEOINT_INGEST_LINK_NETWORK_NAME=fc-geoint-ingest-link
GEOINT_INGEST_LINK_SUBNET=172.16.247.0/24
GEOINT_INGEST_EGRESS_NETWORK_NAME=fc-geoint-ingest-egress
GEOINT_INGEST_EGRESS_SUBNET=172.16.246.0/24
UID=$(id -u)
GID=$(id -g)
GEOINT_RUNTIME_UID=$(id -u)
GEOINT_RUNTIME_GID=$(id -g)
# data on this host (geoint-local/data); the NAS comes in read-only through the overlay (fc-v2.yml), not these paths
GEOINT_DB_HOST_PATH=$DIR/data/db
GEOINT_LOG_HOST_PATH=$DIR/data/logs
GEOINT_BACKUP_HOST_PATH=$DIR/data/backups
GEOINT_WEIGHTS_HOST_PATH=$DIR/data/weights
FORTRESS_LIVE_IMAGE_ROOT_HOST_PATH=$DIR/data/live-images
FORTRESS_CHANGE_OUTPUT_ROOT_HOST_PATH=$DIR/data/change-outputs
FORTRESS_BORDER_IMAGE_ROOT_HOST_PATH=$DIR/data/border-images
GEOINT_CONVERSION_ROOT_HOST_PATH=$DIR/data/workspace
GEOINT_MOSAIC_CACHE_HOST_PATH=$DIR/data/cache/mosaics
GEOINT_CD_OUTPUT_DIR_HOST_PATH=$DIR/data/tmp/cd-outputs
GEOINT_NIGHTLIGHT_HOST_PATH=$DIR/data/nightlight
GEOINT_NIGHTLIGHT_LINK_HOST_PATH=$DIR/data/nightlight-links
GEOINT_TLS_HOST_PATH=$DIR/data/tls
GEOINT_MOSAIC_MOUNT_HOST_PATH=$DIR/data/empty
GEOINT_ANNOTATIONS_MOUNT_HOST_PATH=$DIR/data/empty
# the stored path string of each picture (reads always go through the mount)
GEOINT_MOSAIC_SMB_SERVER=10.10.180.51
GEOINT_MOSAIC_SMB_SHARE=Nets
GEOINT_MOSAIC_UNC_PREFIX=Medium_Satellite_Image/Common_Team/Tiles
# Yukta: our own copy (Kavin's private repo is not visible to us); used by the assistant only
YUKTA_SRC_DIR=$DIR/yukta
# no GPU and no model weights on this host: change detection is off, the rest runs
GEOINT_CD_DEVICE=cpu
GEOINT_PREFLIGHT=warn
GEOINT_VERIFY=warn
GEOINT_BACKUP=off
FORTRESS_AUTO_INGEST_ON_STARTUP=false
GEOINT_MODULES=mrs,osm,nl
# sign-in through OUR Fortress (V.2); only these Fortress pages may show GeoInt in a frame
APP_ENV=production
GEOINT_ACCESS_MODE=enforce
ACCESS_PEPPER=$(hex)
GEOINT_SSO_MODE=production
GEOINT_SSO_SNSF_URLS=$SNSF
GEOINT_SSO_SNSF_URL=http://fc-shadow-backend-1:8300
GEOINT_SSO_SNSF_PUBLIC_URL=http://$HOST:8301
GEOINT_SSO_PUBLIC_URL=http://$HOST:$UIPORT
GEOINT_SSO_CLIENT_SECRET=$(hex)
GEOINT_COOKIE_CROSS_SITE=false
GEOINT_INGEST_TOKEN=$(hex)
GEOINT_INGEST_CONTROL_TOKEN=$(hex)
# the assistant's model, through links (no route out of the app zone)
LLM_BASE_URL=http://links:30004
EOF
chmod 600 "$ENVF"
echo "$ENVF written ($(grep -c = "$ENVF") settings, values not shown)"
