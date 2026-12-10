#!/bin/bash

set -eu

REMOTE_HOST="10.10.180.68"
REMOTE_USER="sherya"
REMOTE_LOG="/home/sherya/anjali/news_media/satp_data_new/satp_live.log"
LOCAL_LOG="/home/pazil/satp_data_new/satp_live.log"
SSH_OPTIONS="-o BatchMode=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -o StrictHostKeyChecking=accept-new"

ssh ${SSH_OPTIONS} "${REMOTE_USER}@${REMOTE_HOST}" \
    "mkdir -p \"$(dirname "$REMOTE_LOG")\""

exec tail -n 0 -F "$LOCAL_LOG" | \
    ssh ${SSH_OPTIONS} "${REMOTE_USER}@${REMOTE_HOST}" \
    "cat >> '$REMOTE_LOG'"
