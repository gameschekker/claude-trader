"""Einstellungen des Bots.

Quelle in Home Assistant: /data/options.json (vom Add-on-Konfig-Tab).
Lokal/Tests: Defaults oder ein dict.

Die harten Risiko-Grenzen stehen hier – nicht im Prompt. Claude kann sie
weder sehen noch ändern, nur Vorschläge machen, die dagegen geprüft werden.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path

# DAX-40-Werte auf Xetra (IB-Börsenkürzel "IBIS"). Ungültige Symbole werden
# beim Start per Contract-Lookup erkannt und übersprungen.
DEFAULT_UNIVERSE = [
    "ADS", "AIR", "ALV", "BAS", "BAYN", "BEI", "BMW", "BNR", "CBK", "CON",
    "DB1", "DBK", "DHL", "DTE", "DTG", "ENR", "EOAN", "FME", "FRE", "HEI",
    "HEN3", "HNR1", "IFX", "MBG", "MRK", "MTX", "MUV2", "P911", "PAH3", "QIA",
    "RHM", "RWE", "SAP", "SHL", "SIE", "SRT3", "SY1", "VNA", "VOW3", "ZAL",
]

# Rohstoffe über ETCs, gefunden per ISIN (zuerst Xetra, sonst andere Euro-Börse). Nur ungehebelte Long-Produkte.
# Edelmetalle physisch hinterlegt; Brent ist swap-basiert, voll besichert,
# auf Futures (Rolleffekte) und in USD notiert (Währungseinfluss).
DEFAULT_COMMODITIES = {
    "GOLD": "DE000A0S9GB0",     # Xetra-Gold (physisch)
    "SILBER": "IE00B4NCWG09",   # iShares Physical Silver
    "PLATIN": "IE00B4LHWP62",   # iShares Physical Platinum
    "BRENT": "JE00B78CGV99",    # WisdomTree Brent Crude Oil
}

# Viele ETCs führt IBKR nicht an Xetra. Dann wird die ISIN der Reihe nach an
# diesen Euro-Börsen gesucht (Borsa Italiana, Euronext Paris/Amsterdam, gettex).
COMMODITY_FALLBACK_EXCHANGES = ("BVME.ETF", "SBF", "AEB", "GETTEX")

# Diese Begriffe im Produktnamen führen zur Sperre (Hebel/Short-Produkte)
BLOCKED_NAME_WORDS = ("LEVERAGED", "LEV ", "SHORT", "2X", "3X", "-1X", "INVERSE", "BEAR", "BULL")


@dataclass
class Settings:
    # --- Betrieb -----------------------------------------------------------
    mode: str = "paper"                 # "paper" oder "live"
    trading_enabled: bool = True        # Not-Aus (auch per HA-Schalter)
    timezone: str = "Europe/Berlin"
    ib_host: str = "local-ib-gateway"
    ib_port_paper: int = 4004
    ib_port_live: int = 4003
    ib_client_id: int = 7
    market_data_type: int = 3           # 1=realtime, 3=delayed (kostenlos)
    # Tageskurse: "yahoo" (kostenlos) oder "ibkr" (braucht Marktdaten-Abo)
    data_source: str = "yahoo"
    yahoo_symbols: dict[str, str] = field(default_factory=dict)  # z. B. {"SILBER": "SSLN.MI"}
    exchange: str = "IBIS"              # Xetra
    currency: str = "EUR"
    universe: list[str] = field(default_factory=lambda: list(DEFAULT_UNIVERSE))
    commodities_enabled: bool = True
    commodities: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_COMMODITIES))
    max_commodity_positions: int = 1    # Klumpenrisiko begrenzen

    # --- Kapital -----------------------------------------------------------
    # None/0 = gesamtes Depotvermögen inkl. thesaurierter Gewinne nutzen.
    capital_limit_eur: float = 0.0
    cash_reserve_eur: float = 20.0      # Puffer für Gebühren / Rundung

    # --- Harte Risiko-Grenzen ---------------------------------------------
    max_positions: int = 3
    max_position_pct: float = 0.35      # max. Anteil am Kapital je Position
    min_order_eur: float = 250.0        # darunter fressen Mindestgebühren alles
    risk_per_trade_pct: float = 0.02    # max. Verlust bis Stop je Trade
    max_stop_distance_pct: float = 0.08
    min_stop_distance_pct: float = 0.01
    daily_loss_limit_pct: float = 0.03  # danach Handelsstopp für den Tag
    max_drawdown_pct: float = 0.15      # vom Höchststand -> Bot stoppt komplett
    max_trades_per_day: int = 4
    max_holding_days: int = 10          # Swing-Zeitstopp
    min_edge_multiple: float = 3.0      # erwarteter Gewinn >= 3x Kosten
    min_reward_risk: float = 1.5
    min_price_eur: float = 5.0
    min_avg_turnover_eur: float = 5_000_000.0  # Liquidität (Ø Tagesumsatz)
    no_new_entries_after: str = "17:00"
    min_conviction: float = 0.6

    # --- Gebühren (IBKR Pro Tiered, Xetra) ---------------------------------
    commission_pct: float = 0.0005
    commission_min_eur: float = 1.25
    commission_max_eur: float = 29.0
    third_party_pct: float = 0.0001     # Börse/Clearing, konservativ geschätzt
    third_party_min_eur: float = 0.20
    slippage_pct: float = 0.0010        # halber Spread + Ausführung, je Seite

    # --- Claude -------------------------------------------------------------
    anthropic_api_key: str = ""
    model: str = "claude-sonnet-5-5"
    review_model: str = "claude-haiku-5-5"
    web_search_max_uses: int = 5
    api_budget_usd_per_day: float = 0.80
    # Preise je 1 Mio. Tokens (bitte mit der aktuellen Preisliste abgleichen)
    price_in_per_mtok: float = 2.0      # Sonnet 5.5
    price_out_per_mtok: float = 10.0
    review_price_in_per_mtok: float = 0.10   # Haiku 5.5 (Prompts bis 100k Tokens)
    review_price_out_per_mtok: float = 0.50
    price_web_search_per_1k: float = 10.0
    cycle_times: list[str] = field(
        default_factory=lambda: ["09:20", "12:30", "16:45"]
    )

    # --- Lernen & Ereignis-Analogien -----------------------------------------
    learning_min_samples: int = 8       # ab so vielen ausgewerteten Ideen greift die Anpassung
    event_scan_enabled: bool = True     # einmal täglich im ersten Zyklus
    event_search_max_uses: int = 4       # Ereignis-Scan läuft mit dem günstigen review_model
    analog_years: int = 15              # Kurshistorie für Analogien
    analog_min_n: int = 3               # so viele historische Fälle braucht eine Aussage

    # --- Home Assistant ----------------------------------------------------
    mqtt_enabled: bool = True
    mqtt_host: str = ""
    mqtt_port: int = 1883
    mqtt_user: str = ""
    mqtt_password: str = ""
    db_path: str = "/data/trader.sqlite"

    @property
    def tradable(self) -> list[str]:
        """Alles, was der Bot handeln darf: Aktien + (optional) Rohstoff-ETCs."""
        extra = list(self.commodities) if self.commodities_enabled else []
        return list(dict.fromkeys(self.universe + extra))

    def asset_class(self, symbol: str) -> str:
        return "rohstoff" if symbol in self.commodities else "aktie"

    @property
    def ib_port(self) -> int:
        return self.ib_port_live if self.mode == "live" else self.ib_port_paper

    @classmethod
    def from_dict(cls, data: dict) -> "Settings":
        known = {f.name for f in fields(cls)}
        clean = {k: v for k, v in data.items() if k in known and v is not None}
        if not clean.get("commodities"):
            clean.pop("commodities", None)
        if not clean.get("universe"):
            clean.pop("universe", None)  # leere Liste -> DAX-40-Standard
        s = cls(**clean)
        s.validate()
        return s

    @classmethod
    def load(cls, path: str | None = None) -> "Settings":
        path = path or os.environ.get("TRADER_OPTIONS", "/data/options.json")
        data = json.loads(Path(path).read_text()) if Path(path).exists() else {}
        if not data.get("anthropic_api_key"):
            data["anthropic_api_key"] = os.environ.get("ANTHROPIC_API_KEY", "")
        return cls.from_dict(data)

    def validate(self) -> None:
        # HA liefert Auswahlfelder als Text ("3") – in Zahlen umwandeln
        self.market_data_type = int(self.market_data_type)
        if self.data_source not in ("yahoo", "ibkr"):
            raise ValueError("data_source muss 'yahoo' oder 'ibkr' sein")
        if self.mode not in ("paper", "live"):
            raise ValueError("mode muss 'paper' oder 'live' sein")
        if not 0 < self.max_position_pct <= 1:
            raise ValueError("max_position_pct muss zwischen 0 und 1 liegen")
        if self.max_positions < 1:
            raise ValueError("max_positions muss >= 1 sein")
        if not 0 < self.risk_per_trade_pct <= 0.1:
            raise ValueError("risk_per_trade_pct ist auf max. 10 % begrenzt")
        if not 0 < self.max_drawdown_pct <= 1:
            raise ValueError("max_drawdown_pct muss zwischen 0 und 1 liegen")
