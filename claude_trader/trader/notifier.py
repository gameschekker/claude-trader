"""Anbindung an Home Assistant über MQTT (Mosquitto-Add-on). Legt per
MQTT-Discovery automatisch ein Gerät "Claude Trader" mit Sensoren, einem
Handels-Schalter (Not-Aus) und einem "Alles verkaufen"-Knopf an."""
from __future__ import annotations

import json
import logging
import os
import urllib.request

log = logging.getLogger("mqtt")
BASE = "claude_trader"
DEVICE = {"identifiers": [BASE], "name": "Claude Trader", "manufacturer": "DIY",
          "model": "Swing-Trading-Bot"}

SENSORS = {
    "equity": ("Depotwert", "EUR", "monetary", "mdi:chart-line"),
    "cash": ("Cash", "EUR", "monetary", "mdi:cash"),
    "day_pnl": ("Ergebnis heute", "EUR", "monetary", "mdi:calendar-today"),
    "total_pnl": ("Ergebnis gesamt", "EUR", "monetary", "mdi:finance"),
    "fees_total": ("Gebühren gesamt", "EUR", "monetary", "mdi:receipt-text"),
    "api_cost_today": ("Claude-Kosten heute", "USD", "monetary", "mdi:robot"),
    "positions": ("Offene Positionen", None, None, "mdi:briefcase"),
    "status": ("Status", None, None, "mdi:information"),
    "market_view": ("Marktsicht", None, None, "mdi:newspaper"),
}


def supervisor_mqtt() -> dict:
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return {}
    req = urllib.request.Request("http://supervisor/services/mqtt",
                                 headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read()).get("data", {})
    except Exception as e:
        log.warning("MQTT-Zugangsdaten vom Supervisor nicht abrufbar: %s", e)
        return {}


class Notifier:
    def __init__(self, settings, on_trading_switch=None, on_flatten=None):
        self.s = settings
        self.on_trading_switch = on_trading_switch
        self.on_flatten = on_flatten
        self.client = None

    def start(self) -> None:
        if not self.s.mqtt_enabled:
            return
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            log.warning("paho-mqtt fehlt – keine HA-Anbindung")
            return
        cfg = {"host": self.s.mqtt_host, "port": self.s.mqtt_port,
               "username": self.s.mqtt_user, "password": self.s.mqtt_password}
        if not cfg["host"]:
            cfg.update({k: v for k, v in supervisor_mqtt().items() if v})
        if not cfg["host"]:
            log.warning("Kein MQTT-Broker gefunden")
            return
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=BASE)
        if cfg.get("username"):
            c.username_pw_set(cfg["username"], cfg.get("password"))
        c.will_set(f"{BASE}/availability", "offline", retain=True)
        c.on_connect = self._on_connect
        c.on_message = self._on_message
        c.connect(cfg["host"], int(cfg.get("port") or 1883))
        c.loop_start()
        self.client = c

    def _on_connect(self, c, *_):
        c.publish(f"{BASE}/availability", "online", retain=True)
        avail = {"availability_topic": f"{BASE}/availability", "device": DEVICE}
        for key, (name, unit, dclass, icon) in SENSORS.items():
            cfg = {"name": name, "unique_id": f"{BASE}_{key}", "icon": icon,
                   "state_topic": f"{BASE}/state", "json_attributes_topic": f"{BASE}/attr/{key}",
                   "value_template": f"{{{{ value_json.{key} }}}}", **avail}
            if unit:
                cfg["unit_of_measurement"] = unit
            if dclass:
                cfg["device_class"] = dclass
            c.publish(f"homeassistant/sensor/{BASE}/{key}/config", json.dumps(cfg), retain=True)
        c.publish(f"homeassistant/switch/{BASE}/trading/config", json.dumps({
            "name": "Handel aktiv", "unique_id": f"{BASE}_trading", "icon": "mdi:power",
            "command_topic": f"{BASE}/trading/set", "state_topic": f"{BASE}/trading",
            **avail}), retain=True)
        c.publish(f"homeassistant/button/{BASE}/flatten/config", json.dumps({
            "name": "Alles verkaufen", "unique_id": f"{BASE}_flatten", "icon": "mdi:cash-remove",
            "command_topic": f"{BASE}/flatten", **avail}), retain=True)
        c.subscribe([(f"{BASE}/trading/set", 1), (f"{BASE}/flatten", 1)])

    def _on_message(self, c, userdata, msg):
        payload = msg.payload.decode().strip().upper()
        if msg.topic.endswith("trading/set") and self.on_trading_switch:
            self.on_trading_switch(payload == "ON")
        elif msg.topic.endswith("flatten") and payload == "PRESS" and self.on_flatten:
            self.on_flatten()

    def publish_state(self, state: dict, attrs: dict | None = None, trading: bool = True) -> None:
        if not self.client:
            return
        self.client.publish(f"{BASE}/state", json.dumps(state, default=str), retain=True)
        self.client.publish(f"{BASE}/trading", "ON" if trading else "OFF", retain=True)
        for k, v in (attrs or {}).items():
            self.client.publish(f"{BASE}/attr/{k}", json.dumps(v, default=str), retain=True)

    def event(self, title: str, message: str) -> None:
        """Wird von einer HA-Automation als Push aufs iPhone weitergereicht."""
        log.info("%s: %s", title, message)
        if self.client:
            self.client.publish(f"{BASE}/event", json.dumps({"title": title, "message": message}))
