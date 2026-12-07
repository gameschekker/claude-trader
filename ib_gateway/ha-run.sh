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
setpriv --reuid=1000 --regid=1000 --init-groups /home/ibgateway/scripts/run.sh &
GW=$!
trap 'kill -TERM "$GW" 2>/dev/null; wait "$GW"; exit 0' TERM INT

# Wächter: Ist der API-Port zu lange nicht erreichbar (fehlgeschlagener Login, z. B.
# während der IBKR-Wartung am Wochenende), beendet sich das Add-on mit Fehler und der
# Home-Assistant-Watchdog startet es neu – inklusive neuem Login-Versuch.
if [ "$TRADING_MODE" = "live" ]; then PORT=4001; else PORT=4002; fi
LIMIT_MIN="$(jq -r '.login_watchdog_min // 15' "$O")"
down=0
while kill -0 "$GW" 2>/dev/null; do
  sleep 60 & wait $!
  if (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; then
    down=0
  else
    down=$((down + 1))
    if [ "$LIMIT_MIN" -gt 0 ] && [ "$down" -ge "$LIMIT_MIN" ]; then
      echo "Wächter: API-Port $PORT seit $down Minuten nicht erreichbar – Login offenbar fehlgeschlagen, starte neu"
      kill -TERM "$GW" 2>/dev/null; sleep 10; kill -KILL "$GW" 2>/dev/null
      exit 1
    fi
  fi
done
wait "$GW"
