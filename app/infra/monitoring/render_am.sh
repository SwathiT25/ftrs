#!/bin/sh
# Render alertmanager.yml (a template with ${OPS_ALERT_EMAIL}, ${MAIL_DOMAIN}, ${SMARTHOST}) and start Alertmanager.
set -eu
: "${OPS_ALERT_EMAIL:?set in monitoring/.env}" "${MAIL_DOMAIN:?set in monitoring/.env}"
SMARTHOST="${SMARTHOST:-relay:25}"
sed -e "s|\${OPS_ALERT_EMAIL}|${OPS_ALERT_EMAIL}|g" \
    -e "s|\${MAIL_DOMAIN}|${MAIL_DOMAIN}|g" \
    -e "s|\${SMARTHOST}|${SMARTHOST}|g" /etc/alertmanager/alertmanager.tmpl.yml > /tmp/alertmanager.yml
exec /bin/alertmanager --config.file=/tmp/alertmanager.yml --storage.path=/alertmanager
