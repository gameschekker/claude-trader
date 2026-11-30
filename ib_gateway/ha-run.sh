#!/bin/bash
# Übersetzt die Home-Assistant-Optionen in die Umgebungsvariablen des Images
set -euo pipefail
O=/data/options.json
export TWS_USERID="$(jq -r .username "$O")"
export TWS_PASSWORD="$(jq -r .password "$O")"
export TRADING_MODE="$(jq -r .trading_mode "$O")"
export READ_ONLY_API=no
export TWS_ACCEPT_INCOMING=accept
export TWOFA_TIMEOUT_ACTION=restart
export RELOGIN_AFTER_TWOFA_TIMEOUT=yes
export AUTO_RESTART_TIME="$(jq -r .auto_restart_time "$O")"
export TIME_ZONE=Europe/Berlin TZ=Europe/Berlin
export JAVA_HEAP_SIZE="$(jq -r .java_heap_mb "$O")"
VNC="$(jq -r '.vnc_password // empty' "$O")"
if [ -n "$VNC" ]; then export VNC_SERVER_PASSWORD="$VNC"; fi
# Einstellungen überleben Neustarts
mkdir -p /data/tws_settings && chown -R 1000:1000 /data/tws_settings
export TWS_SETTINGS_PATH=/data/tws_settings
export HOME=/home/ibgateway
echo "Starte IB Gateway (${TRADING_MODE}) – bitte 2FA in der IBKR-Mobile-App bestätigen"
exec setpriv --reuid=1000 --regid=1000 --init-groups /home/ibgateway/scripts/run.sh
