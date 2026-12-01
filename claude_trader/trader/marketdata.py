"""Kursdaten aus Yahoo Finance (kostenlos, Tageskurse).

IBKR liefert historische Kurse für Xetra & Co. nur mit kostenpflichtigem
Marktdaten-Abo (Fehler 162). Der Bot holt Tageskurse und Kurse deshalb hier
und nutzt IBKR nur noch zum Handeln. Yahoo ist keine offizielle Schnittstelle:
Fällt sie aus, liefert diese Klasse None, und der Bot lässt den Wert aus.
"""
from __future__ import annotations

import logging
import time as _time
from datetime import date, timedelta

import pandas as pd

log = logging.getLogger(__name__)

# IBKR-Börse -> Yahoo-Endung
YAHOO_SUFFIX = {
    "IBIS": ".DE",       # Xetra
    "BVME.ETF": ".MI",   # Borsa Italiana
    "BVME": ".MI",
    "SBF": ".PA",        # Euronext Paris
    "AEB": ".AS",        # Euronext Amsterdam
    "GETTEX": ".MU",     # gettex (München)
}


def duration_to_start(duration: str, today: date | None = None) -> date:
    """IB-Zeitraum wie "9 M" oder "15 Y" in ein Startdatum umrechnen."""
    today = today or date.today()
    n, unit = duration.split()
    n = int(n)
    days = {"D": 1, "W": 7, "M": 31, "Y": 366}[unit.upper()] * n
    return today - timedelta(days=days)


def normalize(raw: pd.DataFrame | None) -> pd.DataFrame | None:
    """Yahoo-Tabelle ins Format der IB-Balken bringen (date, open, high, low, close, volume)."""
    if raw is None or raw.empty:
        return None
    df = raw.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df.columns = [str(c).lower() for c in df.columns]
    if not {"open", "high", "low", "close"} <= set(df.columns):
        return None
    if "volume" not in df.columns:
        df["volume"] = 0
    df = df.dropna(subset=["close"])
    df = df[df["close"] > 0]
    if df.empty:
        return None
    idx = pd.to_datetime(df.index)
    df["date"] = [d.date() for d in idx]
    df = df.reset_index(drop=True)
    return df[["date", "open", "high", "low", "close", "volume"]]


class YahooData:
    def __init__(self, currency: str = "EUR", overrides: dict[str, str] | None = None,
                 yf=None, pause: float = 0.3):
        self.currency = currency
        self.pause = pause
        self.overrides = overrides or {}
        self._yf = yf
        self._symbols: dict[str, str | None] = {}

    @property
    def yf(self):
        if self._yf is None:
            import yfinance
            self._yf = yfinance
        return self._yf

    def candidates(self, symbol: str, contract=None, isin: str | None = None) -> list[str]:
        out = []
        if symbol in self.overrides:
            out.append(self.overrides[symbol])
        if contract is not None:
            local = getattr(contract, "localSymbol", "") or getattr(contract, "symbol", "")
            for exch in (getattr(contract, "exchange", ""), getattr(contract, "primaryExchange", "")):
                if local and exch in YAHOO_SUFFIX:
                    out.append(local + YAHOO_SUFFIX[exch])
            if local:
                out.append(local + ".DE")   # viele ETCs notieren auch an Xetra
        if isin:
            out.append(isin)
        if not out:
            out.append(symbol + ".DE")
        return list(dict.fromkeys(out))

    def _fetch(self, ysym: str, start: date) -> tuple[pd.DataFrame | None, str | None]:
        _time.sleep(self.pause)  # Yahoo drosselt bei zu vielen Abrufen
        t = self.yf.Ticker(ysym)
        raw = t.history(start=start.isoformat(), interval="1d", auto_adjust=False)
        meta = getattr(t, "history_metadata", None) or {}
        return normalize(raw), meta.get("currency")

    def bars(self, symbol: str, duration: str, contract=None, isin: str | None = None) -> pd.DataFrame | None:
        start = duration_to_start(duration)
        known = self._symbols.get(symbol)
        tries = [known] if known else self.candidates(symbol, contract, isin)
        for ysym in tries:
            try:
                df, cur = self._fetch(ysym, start)
            except Exception as e:  # Netzwerk, Yahoo-Änderungen …
                log.warning("Yahoo %s (%s): %s", symbol, ysym, e)
                continue
            if df is None:
                continue
            if cur and cur.upper() != self.currency:
                log.info("Yahoo %s: %s notiert in %s, übersprungen", symbol, ysym, cur)
                continue
            if symbol not in self._symbols:
                log.info("Kursdaten %s -> Yahoo %s", symbol, ysym)
                self._symbols[symbol] = ysym
            return df
        if not known:
            log.warning("Keine Yahoo-Kurse für %s (versucht: %s)", symbol, tries)
        return None

    def last_price(self, symbol: str) -> float | None:
        ysym = self._symbols.get(symbol)
        if not ysym:
            return None
        try:
            p = self.yf.Ticker(ysym).fast_info.last_price
            return float(p) if p and p == p and p > 0 else None
        except Exception as e:
            log.warning("Yahoo-Kurs %s: %s", symbol, e)
            return None
