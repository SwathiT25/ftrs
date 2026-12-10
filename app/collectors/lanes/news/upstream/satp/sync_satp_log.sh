#!/bin/bash

set -eu

REMOTE_HOST="10.10.180.68"
REMOTE_USER="sherya"
REMOTE_DIR="/home/sherya/anjali/news_media/satp_data_new"
LOCAL_LOG="/home/pazil/satp_data_new/satp_live.log"

SSH_OPTIONS=(-o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new)

ssh "${SSH_OPTIONS[@]}" "${REMOTE_USER}@${REMOTE_HOST}" \
    "mkdir -p '$REMOTE_DIR' && test -w '$REMOTE_DIR'"

rsync -av --partial --append \
    -e "ssh ${SSH_OPTIONS[*]}" \
    "$LOCAL_LOG" \
    "${REMOTE_USER}@${REMOTE_HOST}:${REMOTE_DIR}/satp_live.log"
